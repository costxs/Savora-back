from datetime import UTC, datetime, timedelta

from fastapi import APIRouter
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from ..config import settings
from ..db import DB
from ..models import CashMovement, Cashier, Order, User, utcnow
from ..security import AuthDep
from ..serialize import order_with_items, row
from ..validation import ApiError, hhmm, int_id, money, text
from . import Payload

router = APIRouter(prefix="/cashier")


def _minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _in_shift(created: datetime, start: str, end: str) -> bool:
    """Filtro por jornada no fuso do restaurante. Aceita turnos que passam da meia-noite."""
    local = created.replace(tzinfo=UTC).astimezone(settings.timezone)
    now, first, last = local.hour * 60 + local.minute, _minutes(start), _minutes(end)
    return first <= now <= last if first <= last else now >= first or now <= last


def _shift_filter(orders: list[Order], start: str | None, end: str | None) -> list[Order]:
    if not start or not end:
        return orders
    first, last = hhmm(start, "start"), hhmm(end, "end")
    return [o for o in orders if _in_shift(o.createdAt, first, last)]


def _open_cashier(db: DB, restaurant_id: int) -> Cashier | None:
    return db.scalar(
        select(Cashier).where(Cashier.status == "Aberto", Cashier.restaurantId == restaurant_id).order_by(Cashier.id)
    )


def _movements(db: DB, cashier_id: int) -> list[CashMovement]:
    return list(db.scalars(
        select(CashMovement).where(CashMovement.cashierId == cashier_id).order_by(CashMovement.id)
    ))


def _moved(movements: list[CashMovement], kind: str) -> float:
    return round(sum(m.amount for m in movements if m.type == kind) * 100) / 100


def _drawer(cashier: Cashier, orders: list[Order], movements: list[CashMovement]) -> float:
    """Dinheiro que deve estar na gaveta: fundo + recebido em dinheiro - troco + suprimentos - sangrias."""
    cash = cashier.initialVal + sum(o.paidCash - max(0.0, o.change) for o in orders)  # negativo só em mesa aberta, ver _net_paid
    return round((cash + _moved(movements, "SUPRIMENTO") - _moved(movements, "SANGRIA")) * 100) / 100


@router.get("/status")
def status(auth: AuthDep, db: DB, start: str | None = None, end: str | None = None):
    cashier = _open_cashier(db, auth.restaurantId)
    if cashier is None:
        return None
    orders = list(db.scalars(select(Order).where(Order.cashierId == cashier.id).order_by(Order.id)))
    total = sum(o.total for o in _shift_filter(orders, start, end))
    movements = _movements(db, cashier.id)
    return {
        **row(cashier),
        "orders": [row(o) for o in orders],
        "totalSales": total,
        "totalDiscounts": sum(o.discount for o in orders),
        "withdrawals": _moved(movements, "SANGRIA"),
        "deposits": _moved(movements, "SUPRIMENTO"),
        "drawer": _drawer(cashier, orders, movements),
        "movements": [row(m) for m in movements],
    }


@router.get("/history")
def history(auth: AuthDep, db: DB):
    cashiers = db.scalars(
        select(Cashier)
        .where(Cashier.status == "Fechado", Cashier.restaurantId == auth.restaurantId)
        .order_by(Cashier.openedAt.desc())
        .limit(10)
    )
    return [row(c) for c in cashiers]


@router.post("/open")
def open_cashier(payload: Payload, auth: AuthDep, db: DB):
    initial = money(payload.get("initialVal"), "initialVal")
    operator = payload.get("operator")
    operator = text(operator, "operator", 80) if operator else "Caixa 01"

    if _open_cashier(db, auth.restaurantId):
        raise ApiError(400, "Já existe um caixa aberto.")

    cashier = Cashier(initialVal=initial, operator=operator, status="Aberto", restaurantId=auth.restaurantId,
                      openedAt=utcnow())
    db.add(cashier)
    db.commit()
    return row(cashier)


@router.post("/close")
def close_cashier(payload: Payload, auth: AuthDep, db: DB):
    cashier_id = int_id(payload.get("cashierId"), "cashierId")
    cashier = db.scalar(
        select(Cashier).where(
            Cashier.id == cashier_id, Cashier.status == "Aberto", Cashier.restaurantId == auth.restaurantId
        )
    )
    if cashier is None:
        raise ApiError(404, "Caixa aberto não encontrado.")

    cashier.finalVal = money(payload.get("finalVal"), "finalVal")
    cashier.finalCash = money(payload.get("finalCash"), "finalCash", 0)
    cashier.finalPix = money(payload.get("finalPix"), "finalPix", 0)
    cashier.finalCard = money(payload.get("finalCard"), "finalCard", 0)
    cashier.status = "Fechado"
    cashier.closedAt = utcnow()
    db.commit()
    return row(cashier)


@router.get("/movements")
def movements(auth: AuthDep, db: DB):
    cashier = _open_cashier(db, auth.restaurantId)
    return [row(m) for m in _movements(db, cashier.id)] if cashier else []


@router.post("/movements")
def create_movement(payload: Payload, auth: AuthDep, db: DB):
    """Sangria (tira dinheiro da gaveta) ou suprimento (coloca). Não se apaga: um erro se corrige com o contrário."""
    kind = payload.get("type")
    if kind not in ("SANGRIA", "SUPRIMENTO"):
        raise ApiError(400, "Tipo inválido.")
    amount = money(payload.get("amount"), "amount")
    if amount <= 0:
        raise ApiError(400, "Informe um valor maior que zero.")
    reason = payload.get("reason")
    reason = text(reason, "motivo", 140) if reason else None

    cashier = _open_cashier(db, auth.restaurantId)
    if cashier is None:
        raise ApiError(400, "Abra o caixa antes de registrar sangria ou suprimento.")
    # Trava o caixa: duas sangrias ao mesmo tempo não podem tirar o mesmo dinheiro, nem entrar num caixa já fechado.
    db.refresh(cashier, with_for_update=True)
    if cashier.status != "Aberto":
        raise ApiError(400, "O caixa acabou de ser fechado.")

    if kind == "SANGRIA":
        orders = list(db.scalars(select(Order).where(Order.cashierId == cashier.id)))
        available = _drawer(cashier, orders, _movements(db, cashier.id))
        if round(amount * 100) > round(available * 100):
            value = f"{max(available, 0):.2f}".replace(".", ",")
            raise ApiError(400, f"Pelo sistema há R$ {value} em dinheiro na gaveta. A sangria não pode ser maior.")

    movement = CashMovement(cashierId=cashier.id, restaurantId=auth.restaurantId, type=kind, amount=amount,
                            reason=reason, userId=auth.userId, userName=(auth.name or "Não informado")[:120],
                            createdAt=utcnow())
    db.add(movement)
    db.commit()
    return row(movement)


@router.get("/{cashier_id}/report")
def report(cashier_id: int, db: DB):
    cashier = db.get(Cashier, cashier_id)
    orders = list(db.scalars(select(Order).where(Order.cashierId == cashier_id).order_by(Order.id)))
    movements = _movements(db, cashier_id)
    system = {
        "totalSales": sum(o.total for o in orders),
        "totalTips": sum(o.tip for o in orders),
        "totalDiscounts": sum(o.discount for o in orders),
        "withdrawals": _moved(movements, "SANGRIA"),
        "deposits": _moved(movements, "SUPRIMENTO"),
        "expectedCash": _drawer(cashier, orders, movements),
        "expectedPix": sum(o.paidPix for o in orders),
        "expectedCard": sum(o.paidCard for o in orders),
    }
    return {
        "cashier": {**row(cashier), "orders": [row(o) for o in orders]},
        "system": system,
        "movements": [row(m) for m in movements],
    }


@router.get("/tips")
def tips(auth: AuthDep, db: DB, start: str | None = None, end: str | None = None):
    cashier = _open_cashier(db, auth.restaurantId)
    if cashier is None:
        return {"total": 0, "byWaiter": []}

    orders = list(db.scalars(
        select(Order).where(Order.cashierId == cashier.id, Order.status == "CONCLUIDO", Order.tip > 0)
    ))
    orders = _shift_filter(orders, start, end)

    by_waiter: dict[str, float] = {}
    for order in orders:
        key = order.waiterId or "sem_garcom"
        by_waiter[key] = by_waiter.get(key, 0) + order.tip

    ids = [int(k) for k in by_waiter if k.isdigit()]
    names = dict(db.execute(
        select(User.id, User.name).where(User.id.in_(ids), User.restaurantId == auth.restaurantId)
    ).all()) if ids else {}

    result = [
        {
            "waiterId": key,
            "name": "Sem garçom" if key == "sem_garcom" else names.get(int(key) if key.isdigit() else -1,
                                                                       "Não identificado"),
            "amount": amount,
        }
        for key, amount in by_waiter.items()
    ]
    result.sort(key=lambda item: item["amount"], reverse=True)
    return {"total": sum(o.tip for o in orders), "byWaiter": result}


@router.get("/active-sales")
def active_sales(auth: AuthDep, db: DB):
    cashier = _open_cashier(db, auth.restaurantId)
    recent = (
        Order.cashierId == cashier.id
        if cashier
        else Order.createdAt >= datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    )
    sales = db.scalars(
        select(Order)
        .where(Order.restaurantId == auth.restaurantId, or_(Order.status == "PENDENTE", recent))
        .options(selectinload(Order.items))
        .order_by(Order.createdAt.desc())
    )
    return [order_with_items(o) for o in sales]
