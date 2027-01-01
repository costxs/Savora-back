import json
import logging
from datetime import timedelta

from fastapi import APIRouter
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import selectinload

from ..db import DB
from ..events import notify_order, notify_print
from ..models import Cashier, Order, OrderItem, PrintRequest, Product, Table, User, utcnow
from ..security import AuthDep
from ..serialize import iso, order_with_items, row
from ..validation import ApiError, int_id, money, text
from . import Payload

router = APIRouter()
log = logging.getLogger("pdv.orders")

PAID_FIELDS = ("paidCash", "paidPix", "paidCard")
PAYMENT_FIELDS = (*PAID_FIELDS, "change", "tip")


def _payment(payload: dict) -> dict[str, float]:
    return {field: money(payload.get(field), field, 0) for field in PAYMENT_FIELDS}


def _net_paid(order: Order) -> dict[str, float]:
    """O que já foi pago dos produtos, sem a gorjeta, que é como as telas calculam o que falta.
    Na conta dividida a gorjeta de cada parte entra junto no dinheiro, Pix ou cartão, para o caixa bater.
    Enquanto a mesa está aberta, `change` negativo guarda quanto desses valores é gorjeta."""
    tip = max(0.0, -order.change)
    net = {}
    for field in PAID_FIELDS:
        value = getattr(order, field)
        taken = min(value, tip)
        tip -= taken
        net[field] = round((value - taken) * 100) / 100
    return net


def _open_cashier(db: DB, restaurant_id: int) -> Cashier | None:
    return db.scalar(
        select(Cashier).where(Cashier.status == "Aberto", Cashier.restaurantId == restaurant_id).order_by(Cashier.id)
    )


def _opened_at(db: DB, restaurant_id: int, table: int, fallback: Order) -> str | None:
    """Hora em que a mesa foi aberta: o primeiro pedido ainda em aberto. Sai na comanda da cozinha."""
    first = db.scalar(select(func.min(Order.createdAt))
                      .where(Order.tableNum == table, Order.status == "PENDENTE", Order.restaurantId == restaurant_id))
    return iso(first or fallback.createdAt)


def _pending_for_table(db: DB, restaurant_id: int, table: int, lock: bool = False) -> list[Order]:
    query = (
        select(Order)
        .where(Order.tableNum == table, Order.status == "PENDENTE", Order.restaurantId == restaurant_id)
        .order_by(Order.id)
    )
    return list(db.scalars(query.with_for_update() if lock else query))


# Da menos para a mais adiantada na cozinha.
KITCHEN_ORDER = ("PENDING", "PREPARING", "READY", "DELIVERED")


def _merge(db: DB, target: Order, others: list[Order]) -> None:
    """Passa itens, pagamentos parciais e desconto dos outros pedidos para `target` e apaga os outros."""
    ids = [o.id for o in others]
    if not ids:
        return
    for other in others:
        for field in ("total", "discount", *PAYMENT_FIELDS):
            setattr(target, field, round((getattr(target, field) + getattr(other, field)) * 100) / 100)
        target.cashierId = target.cashierId or other.cashierId
        target.discountBy = target.discountBy or other.discountBy
        target.discountReason = target.discountReason or other.discountReason
        if other.note and other.note != target.note:
            target.note = f"{target.note}; {other.note}"[:140] if target.note else other.note
        target.createdAt = min(target.createdAt, other.createdAt)
        if other.kitchenStatus in KITCHEN_ORDER and target.kitchenStatus in KITCHEN_ORDER:
            target.kitchenStatus = min(target.kitchenStatus, other.kitchenStatus, key=KITCHEN_ORDER.index)
    db.execute(update(OrderItem).where(OrderItem.orderId.in_(ids)).values(orderId=target.id))
    db.execute(update(PrintRequest).where(PrintRequest.orderId.in_(ids)).values(orderId=target.id))
    db.flush()
    db.execute(delete(Order).where(Order.id.in_(ids)).execution_options(synchronize_session=False))
    for other in others:
        db.expunge(other)


PENDING_LIFE = timedelta(hours=2)  # depois disso o computador não imprime mais o que ficou parado


def _bill_prints(db: DB, order_ids: list[int]) -> dict[tuple[int, int], PrintRequest]:
    """Último controle de mesa (conta) que saiu, ou está para sair, por pedido e mesa. O que falhou não conta.
    A mesa entra na chave porque, ao transferir ou juntar, o papel antigo deixa de valer."""
    if not order_ids:
        return {}
    requests = db.scalars(
        select(PrintRequest)
        .where(PrintRequest.orderId.in_(order_ids),
               PrintRequest.status.in_(("printed", "pending_bill")),
               PrintRequest.ticket.contains('"kind": "bill"', autoescape=True))
        .order_by(PrintRequest.id)
    )
    since = utcnow() - PENDING_LIFE
    return {(r.orderId, r.tableNum): r for r in requests if r.status == "printed" or r.createdAt >= since}


def _bill_content(items: list[tuple], discount: float) -> tuple:
    return sorted((name, quantity, round(price, 2)) for name, quantity, price in items), round(discount or 0, 2)


def _bill_print(request: PrintRequest | None, data: dict) -> dict | None:
    """O que as telas mostram sobre o controle já impresso, e se a mesa mudou depois dele."""
    if request is None:
        return None
    ticket = json.loads(request.ticket)
    printed = _bill_content([(i["name"], i["quantity"], i["price"]) for i in ticket["items"]], ticket["discount"])
    current = _bill_content([(i["product"]["name"], i["quantity"], i["price"]) for i in data["items"]], data["discount"])
    return {"status": "printed" if request.status == "printed" else "pending", "at": iso(request.createdAt),
            "changed": printed != current}


@router.get("/orders/open")
def open_orders(auth: AuthDep, db: DB):
    orders = list(db.scalars(
        select(Order)
        .where(Order.status == "PENDENTE", Order.restaurantId == auth.restaurantId)
        .options(selectinload(Order.items))
        .order_by(Order.id)
    ))
    # Junta pedidos pendentes duplicados da mesma mesa.
    merged: dict[int, dict] = {}
    for order in orders:
        if not order.tableNum:
            continue
        data = {**order_with_items(order), **_net_paid(order), "change": 0.0}
        current = merged.get(order.tableNum)
        if current is None:
            merged[order.tableNum] = data
            continue
        for field in ("total", "discount", "paidCash", "paidPix", "paidCard", "change", "tip"):
            current[field] += data[field]
        current["items"].extend(data["items"])
        if order.id > current["id"]:
            current["id"] = order.id
            current["createdAt"] = data["createdAt"]
            current["clientName"] = order.clientName or current["clientName"]
            current["waiterId"] = order.waiterId or current["waiterId"]
            current["kitchenStatus"] = order.kitchenStatus
    prints = _bill_prints(db, [o.id for o in orders])
    bills = {}
    for order in orders:
        if (order.id, order.tableNum) in prints:
            bills[order.tableNum] = prints[order.id, order.tableNum]
    for table, data in merged.items():
        data["billPrint"] = _bill_print(bills.get(table), data)
    return [merged[table] for table in sorted(merged)]


@router.post("/orders")
def create_order(payload: Payload, auth: AuthDep, db: DB):
    rid = auth.restaurantId
    table = int_id(payload.get("tableNum"), "tableNum")
    items = payload.get("items")
    if not isinstance(items, list) or not 0 < len(items) <= 200:
        raise ApiError(400, "Lista de itens inválida.")

    requested: list[tuple[int, int, str]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ApiError(400, "Lista de itens inválida.")
        quantity = item.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or quantity != int(quantity) \
                or not 1 <= quantity <= 999:
            raise ApiError(400, "Quantidade inválida.")
        note = item.get("observation") or ""
        if not isinstance(note, str) or len(note.strip()) > 140:
            raise ApiError(400, "Observação inválida (máximo de 140 caracteres).")
        requested.append((int_id(item.get("id"), "item.id"), int(quantity), note.strip()))

    # O preço vem sempre do cadastro, nunca do cliente.
    product_ids = {product_id for product_id, _, _ in requested}
    catalog = {pid: (price, name) for pid, price, name in db.execute(
        select(Product.id, Product.price, Product.name).where(Product.id.in_(product_ids), Product.restaurantId == rid)
    )}
    prices = {pid: price for pid, (price, _) in catalog.items()}
    if len(prices) != len(product_ids):
        raise ApiError(400, "Produto inválido.")
    total = round(sum(prices[pid] * qty for pid, qty, _ in requested) * 100) / 100

    order_id = payload.get("orderId")
    query = select(Order).where(Order.status == "PENDENTE", Order.restaurantId == rid)
    query = query.where(Order.id == int_id(order_id, "orderId")) if order_id else query.where(Order.tableNum == table)
    order = db.scalar(query.order_by(Order.id).limit(1).with_for_update())
    if order_id and order is None:
        raise ApiError(404, "Pedido aberto não encontrado.")

    if order is not None:
        order.total = Order.total + total
        order.kitchenStatus = "PENDING"
    else:
        client = payload.get("clientName")
        order = Order(
            tableNum=table,
            total=total,
            clientName=text(client, "clientName", 80) if client else f"Mesa {table}",
            status="PENDENTE",
            kitchenStatus="PENDING",
            waiterId=str(auth.userId),
            restaurantId=rid,
            createdAt=utcnow(),
        )
        db.add(order)
    if payload.get("note"):
        order.note = text(payload.get("note"), "comentário", 140)
    db.flush()

    db.add_all(OrderItem(productId=pid, quantity=qty, price=prices[pid], orderId=order.id, observation=note or None)
               for pid, qty, note in requested)
    print_request = None
    # Só os itens deste lançamento: a cozinha não recebe de novo o que já foi pedido.
    ticket = {
        "tableNum": table,
        "waiterName": auth.name or "Não informado",
        "createdAt": _opened_at(db, rid, table, order),
        "note": order.note or "",
        "items": [{"name": catalog[pid][1], "quantity": qty, "price": catalog[pid][0], "observation": note}
                  for pid, qty, note in requested],
    }
    if not payload.get("skipPrint"):
        print_request = PrintRequest(tableNum=table, orderId=order.id, status="pending", createdAt=utcnow(),
                                     ticket=json.dumps(ticket, ensure_ascii=False))
        db.add(print_request)
    db.commit()
    db.refresh(order)

    notify_order(rid, order.id)
    if print_request is not None:
        notify_print(rid, print_request.id, order.id, print_request.status, ticket)
    return row(order)


def _settle(db: DB, orders: list[Order], cashier: Cashier | None) -> None:
    for order in orders:
        order.change = max(0.0, order.change)  # mesa fechada: daqui em diante é só troco
    db.execute(
        update(Order)
        .where(Order.id.in_([o.id for o in orders]))
        .values(status="CONCLUIDO", cashierId=cashier.id if cashier else None, kitchenStatus="DELIVERED")
    )


NO_CASHIER = "Não há um caixa aberto para registrar o pagamento."


def _is_zeroed(orders: list[Order], paid: dict[str, float]) -> bool:
    """Mesa zerada: nada a cobrar (itens removidos ou cortesia de R$ 0) e nenhum valor recebido.
    Pode ser fechada sem caixa aberto, porque não entra dinheiro."""
    bill = sum(o.total or 0 for o in orders)
    received = sum(o.paidCash + o.paidPix + o.paidCard + o.tip for o in orders)
    sent = paid["paidCash"] + paid["paidPix"] + paid["paidCard"] + paid["tip"]
    return round(bill * 100) <= 0 and round(received * 100) == 0 and round(sent * 100) == 0


@router.post("/orders/close")
def close_table(payload: Payload, auth: AuthDep, db: DB):
    paid = _payment(payload)
    table = int_id(payload.get("tableNum"), "tableNum")
    rid = auth.restaurantId

    orders = _pending_for_table(db, rid, table, lock=True)
    if not orders:
        raise ApiError(400, "Nenhum pedido encontrado para esta mesa.")
    cashier = _open_cashier(db, rid)
    if cashier is None and not _is_zeroed(orders, paid):
        raise ApiError(400, NO_CASHIER)

    # O app até a 1.9 manda de novo o que já foi pago em partes. Quem fecha só com o que falta nunca passa disso.
    nets = [_net_paid(o) for o in orders]
    already = {f: sum(net[f] for net in nets) for f in PAID_FIELDS}
    received = sum(already.values())
    if received > 0 and payload.get("onlyRemaining") is not True:
        sent = sum(paid[f] for f in already) - paid["change"] - paid["tip"]
        if sent > sum(o.total for o in orders) - received + 0.05:
            for field, value in already.items():
                paid[field] = max(0.0, paid[field] - value)

    _settle(db, orders, cashier)
    last = orders[-1]
    # Soma ao que já foi pago em partes; substituir apagaria esses valores do caixa.
    for field, value in paid.items():
        setattr(last, field, round((getattr(last, field) + value) * 100) / 100)
    db.commit()
    db.refresh(last)
    notify_order(rid, last.id)
    log.info("Mesa %s fechada (pedido %s)", table, last.id)
    return row(last)


@router.post("/orders/pay")
def pay_table(payload: Payload, auth: AuthDep, db: DB):
    paid = _payment(payload)
    table = int_id(payload.get("tableNum"), "tableNum")
    rid = auth.restaurantId

    orders = _pending_for_table(db, rid, table, lock=True)
    if not orders:
        raise ApiError(400, "Nenhum pedido aberto encontrado para esta mesa.")
    cashier = _open_cashier(db, rid)
    if cashier is None and not _is_zeroed(orders, paid):
        raise ApiError(400, NO_CASHIER)

    last = orders[-1]
    # A gorjeta vem separada e foi paga na mesma forma da parte.
    method = max(PAID_FIELDS, key=lambda f: paid[f])
    for field in PAID_FIELDS:
        setattr(last, field, getattr(last, field) + paid[field] + (paid["tip"] if field == method else 0))
    last.tip += paid["tip"]
    last.change -= paid["tip"]

    bill = sum(o.total for o in orders)
    paid_so_far = sum(sum(_net_paid(o).values()) for o in orders)
    fully_paid = round((paid_so_far - bill) * 100) >= 0

    if fully_paid:
        db.flush()
        _settle(db, orders, cashier)
    elif cashier is not None:
        last.cashierId = cashier.id
    db.commit()
    db.refresh(last)
    notify_order(rid, last.id)
    return {"order": row(last), "isFullyPaid": fully_paid}


@router.post("/orders/transfer")
def transfer_table(payload: Payload, auth: AuthDep, db: DB):
    """Muda a mesa de lugar. Se o destino estiver ocupado, só junta as contas com `merge`."""
    rid = auth.restaurantId
    source, target = int_id(payload.get("fromTable"), "fromTable"), int_id(payload.get("toTable"), "toTable")
    if source == target:
        raise ApiError(400, "Escolha uma mesa diferente.")

    # Trava sempre na mesma ordem: duas transferências cruzadas não ficam esperando uma à outra.
    locked = {table: _pending_for_table(db, rid, table, lock=True) for table in sorted((source, target))}
    moving, staying = locked[source], locked[target]
    if not moving:
        raise ApiError(404, f"A mesa {source} não tem pedido aberto.")
    if staying and payload.get("merge") is not True:
        raise ApiError(409, f"A mesa {target} está ocupada. Para somar as duas contas, use Juntar.", "TABLE_BUSY")

    order = (staying or moving)[0]
    if not staying:
        if order.clientName == f"Mesa {source}":
            order.clientName = f"Mesa {target}"
        order.tableNum = target
        order.tableId = None
    _merge(db, order, [o for o in staying + moving if o is not order])
    db.commit()
    db.refresh(order)
    notify_order(rid, order.id)
    log.info("Mesa %s %s mesa %s por %s", source, "juntada à" if staying else "transferida para a", target, auth.userId)
    return row(order)


@router.post("/orders/note")
def note_table(payload: Payload, auth: AuthDep, db: DB):
    """Comentário da mesa. Vazio remove."""
    rid = auth.restaurantId
    table = int_id(payload.get("tableNum"), "tableNum")
    note = payload.get("note")
    note = text(note, "comentário", 140) if note else None

    orders = _pending_for_table(db, rid, table, lock=True)
    if not orders:
        raise ApiError(404, "Nenhum pedido aberto nesta mesa.")
    for order in orders:
        order.note = note
    db.commit()
    notify_order(rid, orders[0].id)
    return row(orders[0])


@router.post("/orders/discount")
def discount_table(payload: Payload, auth: AuthDep, db: DB):
    """Define o desconto da mesa em reais. Zero remove."""
    rid = auth.restaurantId
    table = int_id(payload.get("tableNum"), "tableNum")
    amount = money(payload.get("amount"), "amount")
    reason = payload.get("reason")
    reason = text(reason, "motivo", 140) if reason else None

    orders = _pending_for_table(db, rid, table, lock=True)
    if not orders:
        raise ApiError(404, "Nenhum pedido aberto nesta mesa.")
    order = orders[0]
    _merge(db, order, orders[1:])

    gross = order.total + order.discount
    paid = sum(_net_paid(order).values())
    if round(amount * 100) > round((gross - paid) * 100):
        raise ApiError(400, f"O desconto pode ser de até {_brl(gross - paid)} nesta mesa.")
    order.discount = amount
    order.total = round((gross - amount) * 100) / 100
    order.discountBy = (auth.name or "Não informado")[:120] if amount else None
    order.discountReason = reason if amount else None
    db.commit()
    db.refresh(order)
    notify_order(rid, order.id)
    log.info("Desconto de %.2f na mesa %s por %s", amount, table, auth.userId)
    return row(order)


def _brl(value: float) -> str:
    return "R$ " + f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


@router.post("/print-requests")
def create_print_request(payload: Payload, auth: AuthDep, db: DB):
    """type "bill" é o controle de mesa (a conta). Ele sai uma vez só por mesa: para sair de novo é preciso
    pedir com `reprint`. `printed` registra a via que o próprio computador já imprimiu."""
    rid = auth.restaurantId
    # A trava evita duas vias quando dois aparelhos pedem ao mesmo tempo.
    order = db.scalar(select(Order).where(Order.id == int_id(payload.get("orderId"), "orderId"),
                                          Order.restaurantId == rid).with_for_update())
    if order is None or not order.tableNum:
        raise ApiError(404, "Pedido não encontrado.")

    is_bill = payload.get("type") == "bill"
    already_printed = is_bill and payload.get("printed") is True
    # A conta leva todos os pedidos abertos da mesa, não só o informado.
    billed = [order]
    if is_bill:
        billed = _pending_for_table(db, rid, order.tableNum) or billed
    order_ids = [o.id for o in billed]

    if is_bill and not already_printed and payload.get("reprint") is not True:
        previous = [r for (_, table), r in _bill_prints(db, order_ids).items() if table == order.tableNum]
        if previous:
            return {**row(max(previous, key=lambda r: r.id)), "alreadyPrinted": True}

    items = db.scalars(select(OrderItem).where(OrderItem.orderId.in_(order_ids)).order_by(OrderItem.id))
    waiter = None
    if order.waiterId and order.waiterId.isdigit():
        waiter = db.scalar(select(User.name).where(User.id == int(order.waiterId), User.restaurantId == rid))
    ticket = {
        "tableNum": order.tableNum,
        "waiterName": waiter or "Não informado",
        "createdAt": _opened_at(db, rid, order.tableNum, order),
        "items": [{"name": i.product.name, "quantity": i.quantity, "price": i.price, "observation": i.observation or ""}
                  for i in items],
    }
    if not is_bill:
        ticket["note"] = order.note or ""
    else:
        ticket["kind"] = "bill"
        ticket["discount"] = sum(o.discount for o in billed)
        if order.status == "PENDENTE":
            db.execute(update(Table).where(Table.number == order.tableNum, Table.restaurantId == rid)
                       .values(status="billing"))
    status = "printed" if already_printed else "pending_bill" if is_bill else "pending"
    request = PrintRequest(tableNum=order.tableNum, orderId=order.id, status=status, createdAt=utcnow(),
                           ticket=json.dumps(ticket, ensure_ascii=False))
    db.add(request)
    db.commit()
    db.refresh(request)
    if already_printed:
        notify_order(rid, order.id)
    else:
        notify_print(rid, request.id, order.id, request.status, ticket)
    return row(request)


@router.get("/print-requests/pending")
def pending_print_requests(auth: AuthDep, db: DB):
    """Comandas que não saíram porque o computador estava desconectado. Ele busca ao (re)conectar."""
    since = utcnow() - PENDING_LIFE
    requests = db.scalars(
        select(PrintRequest)
        .join(Order, Order.id == PrintRequest.orderId)
        .where(Order.restaurantId == auth.restaurantId,
               PrintRequest.status.in_(("pending", "pending_bill")),
               PrintRequest.createdAt >= since,
               PrintRequest.ticket.is_not(None))
        .order_by(PrintRequest.id)
        .limit(50)
    )
    return [{"type": "print", "id": r.id, "orderId": r.orderId, "status": r.status, **json.loads(r.ticket)}
            for r in requests]


@router.patch("/print-requests/{request_id}")
def update_print_request(request_id: int, payload: Payload, auth: AuthDep, db: DB):
    status = payload.get("status")
    if status not in ("printed", "failed"):
        raise ApiError(400, "Status inválido.")
    request = db.get(PrintRequest, request_id)
    if request.status == "printed" and status == "failed":
        return row(request)  # Outro computador já imprimiu; este só não tem impressora.
    request.status = status
    db.commit()
    notify_print(auth.restaurantId, request.id, request.orderId, status)
    return row(request)


@router.get("/orders/{order_id}")
def get_order(order_id: int, auth: AuthDep, db: DB):
    order = db.scalar(select(Order).where(Order.id == order_id).options(selectinload(Order.items)))
    waiter = "Não informado"
    if order.waiterId and order.waiterId.isdigit():
        name = db.scalar(select(User.name).where(User.id == int(order.waiterId),
                                                 User.restaurantId == auth.restaurantId))
        waiter = name or waiter
    return {**order_with_items(order), "waiterName": waiter}


def _waiter_owns(auth, order: Order) -> None:
    if auth.role == "WAITER" and (order.status != "PENDENTE" or order.waiterId != str(auth.userId)):
        raise ApiError(403, "Você só pode cancelar pedidos abertos lançados por você.")


@router.delete("/orders/{order_id}")
def delete_order(order_id: int, auth: AuthDep, db: DB):
    order = db.get(Order, order_id)
    if order.status == "CONCLUIDO":
        raise ApiError(409, "Vendas concluídas não podem ser excluídas.")
    _waiter_owns(auth, order)
    db.execute(delete(OrderItem).where(OrderItem.orderId == order_id))
    db.execute(delete(PrintRequest).where(PrintRequest.orderId == order_id))
    db.delete(order)
    db.commit()
    notify_order(auth.restaurantId, order_id)
    return {"success": True, "message": "Pedido excluído com sucesso."}


@router.delete("/orders/items/{item_id}")
def delete_item(item_id: int, auth: AuthDep, db: DB):
    item = db.get(OrderItem, item_id)
    # Travado porque o desconto é recalculado a partir do total lido aqui.
    order = db.get(Order, item.orderId, with_for_update=True)
    if order.status != "PENDENTE":
        raise ApiError(409, "Só é possível remover itens de pedidos abertos.")
    _waiter_owns(auth, order)

    if item.quantity > 1:
        item.quantity -= 1
    else:
        db.delete(item)
    # Subtrai o valor de UMA unidade. O desconto nunca passa do que sobrou na mesa.
    gross = max(0, round((order.total + order.discount - item.price) * 100) / 100)
    order.discount = min(order.discount, gross)
    order.total = round((gross - order.discount) * 100) / 100
    db.commit()
    notify_order(auth.restaurantId, order.id)
    return {"success": True, "message": "Unidade do item removida e total atualizado."}
