"""Cozinha (KDS) e financeiro."""

from datetime import UTC, datetime

from fastapi import APIRouter
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from ..config import settings
from ..db import DB
from ..events import notify_order
from ..models import Expense, Order
from ..security import AuthDep
from ..serialize import order_with_items, row
from ..validation import ApiError, money, text
from . import Payload

router = APIRouter()

KITCHEN_STATUS = ("PENDING", "PREPARING", "READY", "DELIVERED")
MONTHS = ("Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez")


# ---------------------------------------------------------------- cozinha

@router.get("/kitchen/orders")
def kitchen_orders(auth: AuthDep, db: DB):
    orders = db.scalars(
        select(Order)
        .where(Order.kitchenStatus != "DELIVERED", Order.status != "Cancelado",
               Order.restaurantId == auth.restaurantId)
        .options(selectinload(Order.items))
        .order_by(Order.createdAt)
    )
    return [order_with_items(o) for o in orders]


@router.patch("/kitchen/orders/{order_id}/status")
def kitchen_status(order_id: int, payload: Payload, auth: AuthDep, db: DB):
    status = payload.get("status")
    if status not in KITCHEN_STATUS:
        raise ApiError(400, "Status inválido.")
    order = db.get(Order, order_id)
    order.kitchenStatus = status
    db.commit()
    notify_order(auth.restaurantId, order.id)
    return row(order)


# ---------------------------------------------------------------- financeiro

def _local(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC).astimezone(settings.timezone)


@router.get("/financial/kpi")
def kpi(auth: AuthDep, db: DB):
    rid = auth.restaurantId
    revenue = db.scalar(select(func.sum(Order.total)).where(Order.status == "CONCLUIDO",
                                                            Order.restaurantId == rid)) or 0
    expenses = db.scalar(select(func.sum(Expense.amount)).where(Expense.restaurantId == rid)) or 0
    profit = revenue - expenses
    margin = f"{profit / revenue * 100:.2f}" if revenue > 0 else 0
    return {"revenue": revenue, "expenses": expenses, "profit": profit, "margin": margin}


@router.get("/financial/evolution")
def evolution(auth: AuthDep, db: DB):
    now = datetime.now(settings.timezone)
    months: list[tuple[int, int]] = []
    for back in range(5, -1, -1):
        index = now.year * 12 + now.month - 1 - back
        months.append((index // 12, index % 12 + 1))

    first = datetime(months[0][0], months[0][1], 1, tzinfo=settings.timezone)
    since = first.astimezone(UTC).replace(tzinfo=None)
    rid = auth.restaurantId

    revenue: dict[tuple[int, int], float] = {}
    for created, total in db.execute(select(Order.createdAt, Order.total).where(
            Order.status == "CONCLUIDO", Order.createdAt >= since, Order.restaurantId == rid)):
        key = (_local(created).year, _local(created).month)
        revenue[key] = revenue.get(key, 0) + total

    spent: dict[tuple[int, int], float] = {}
    for created, amount in db.execute(select(Expense.createdAt, Expense.amount).where(
            Expense.createdAt >= since, Expense.restaurantId == rid)):
        key = (_local(created).year, _local(created).month)
        spent[key] = spent.get(key, 0) + amount

    return [
        {
            "name": MONTHS[month - 1],
            "receita": revenue.get((year, month), 0),
            "despesas": spent.get((year, month), 0),
            "lucro": revenue.get((year, month), 0) - spent.get((year, month), 0),
        }
        for year, month in months
    ]


@router.get("/financial/dre")
def dre(auth: AuthDep, db: DB):
    rid = auth.restaurantId
    orders = list(db.scalars(
        select(Order).where(Order.status == "CONCLUIDO", Order.restaurantId == rid).options(selectinload(Order.items))
    ))
    expenses = list(db.scalars(select(Expense).where(Expense.restaurantId == rid)))

    discounts = sum(o.discount for o in orders)
    billed = sum(o.total for o in orders)
    gross = billed + discounts
    deductions = billed * 0.06  # Estimativa de 6% de impostos
    net = billed - deductions
    # Sem custo cadastrado, estima 30% do preço.
    cmv = sum(
        (item.product.cost if item.product.cost > 0 else item.price * 0.3) * item.quantity
        for order in orders for item in order.items
    )
    gross_profit = net - cmv
    operational = sum(e.amount for e in expenses if e.category == "OPERATIONAL")
    financial = sum(e.amount for e in expenses if e.category == "FINANCIAL")
    other = sum(e.amount for e in expenses if e.category not in ("OPERATIONAL", "FINANCIAL"))
    profit = gross_profit - (operational + financial + other)

    return [
        {"label": "Receita Bruta", "value": gross, "type": "positive", "bold": True},
        {"label": "(-) Descontos nas mesas", "value": -discounts, "type": "negative"},
        {"label": "(-) Deduções / Impostos (Est. 6%)", "value": -deductions, "type": "negative"},
        {"label": "= Receita Líquida", "value": net, "type": "result", "bold": True},
        {"label": "(-) CMV (Custo Mercadoria)", "value": -cmv, "type": "negative"},
        {"label": "= Lucro Bruto", "value": gross_profit, "type": "result", "bold": True},
        {"label": "(-) Despesas Operacionais", "value": -operational, "type": "negative"},
        {"label": "(-) Despesas Financeiras", "value": -financial, "type": "negative"},
        {"label": "= Lucro Líquido", "value": profit, "type": "final", "bold": True},
    ]


@router.get("/financial/payables")
def payables(auth: AuthDep, db: DB):
    expenses = db.scalars(select(Expense).where(Expense.restaurantId == auth.restaurantId).order_by(Expense.dueDate))
    return [row(e) for e in expenses]


@router.post("/financial/payables")
def create_payable(payload: Payload, auth: AuthDep, db: DB):
    raw_due = payload.get("dueDate")
    try:
        due = datetime.fromisoformat(str(raw_due).replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(400, "Data inválida.") from None
    if due.tzinfo is not None:
        due = due.astimezone(UTC).replace(tzinfo=None)

    category = payload.get("category")
    expense = Expense(
        description=text(payload.get("description"), "description", 200),
        amount=money(payload.get("amount"), "amount"),
        dueDate=due,
        category=text(category, "category", 40) if category else "OPERATIONAL",
        status="PENDING",
        createdAt=datetime.now(UTC).replace(tzinfo=None),
        restaurantId=auth.restaurantId,
    )
    db.add(expense)
    db.commit()
    return row(expense)
