import hmac
import json
import logging
import os
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select

from .. import billing
from ..db import DB, SessionLocal
from ..events import notify_order
from ..models import SubscriptionPayment
from ..security import MANAGERS, AuthDep, SlidingWindow
from ..serialize import iso
from ..validation import ApiError, cpf_cnpj
from . import Payload

router = APIRouter()
log = logging.getLogger("pdv.billing")

pay_limiter = SlidingWindow(limit=20, seconds=60 * 60)
check_limiter = SlidingWindow(limit=15, seconds=60)


def _summary(db: DB, auth: AuthDep) -> dict:
    subscription = billing.ensure(db, auth.restaurantId)
    db.commit()
    valid_until = subscription.validUntil
    state = billing.state_of(valid_until)
    if state == "blocked" and not billing.configured():
        state = "grace"  # sem como pagar, só avisa
    blocks_on = valid_until + timedelta(days=billing.GRACE_DAYS + 1)
    days_left = (valid_until - billing.today()).days
    result = {
        "state": state,
        "validUntil": valid_until.isoformat(),
        "blocksOn": blocks_on.isoformat(),
        "daysLeft": days_left,
        "warn": state != "active" or days_left <= billing.WARN_DAYS,
        "price": billing.price(),
        "canPay": auth.role in MANAGERS and billing.configured(),
    }
    if auth.role in MANAGERS:
        payments = list(db.scalars(
            select(SubscriptionPayment).where(SubscriptionPayment.restaurantId == auth.restaurantId)
            .order_by(SubscriptionPayment.id.desc()).limit(12)
        ))
        pending = billing.open_payment(db, auth.restaurantId)
        result |= {
            "needsDocument": subscription.customerId is None,
            "paymentUrl": pending.url if pending else None,
            "trial": not any(p.status == "PAID" for p in payments),
            "payments": [{"id": p.id, "value": p.value, "method": p.method, "paidAt": iso(p.paidAt),
                          "validUntil": p.validUntil.isoformat() if p.validUntil else None}
                         for p in payments if p.status == "PAID"],
        }
    return result


@router.get("/subscription")
def get_subscription(auth: AuthDep, db: DB):
    return _summary(db, auth)


@router.post("/subscription/pay")
def pay(payload: Payload, auth: AuthDep, db: DB):
    if not billing.configured():
        raise ApiError(503, "O pagamento pelo sistema ainda não foi ligado.")
    key = str(auth.restaurantId)
    if pay_limiter.blocked(key):
        raise ApiError(429, "Muitas tentativas. Aguarde um pouco.")
    pay_limiter.hit(key)
    document = payload.get("document")
    payment = billing.create_payment(db, auth.restaurantId, cpf_cnpj(document) if document else None)
    return {"url": payment.url, "value": payment.value}


@router.post("/subscription/check")
def check(auth: AuthDep, db: DB):
    key = str(auth.restaurantId)
    if billing.configured() and not check_limiter.blocked(key):
        check_limiter.hit(key)
        try:
            billing.check_payment(db, auth.restaurantId)
        except ApiError:
            pass  # a tela pergunta de novo sozinha; o motivo já ficou no log
    return _summary(db, auth)


def _process(event: dict) -> None:
    charge = event.get("payment")
    if not str(event.get("event", "")).startswith("PAYMENT_") or not isinstance(charge, dict):
        return
    with SessionLocal() as db:
        restaurant_id = billing.apply_charge(db, charge)
    if restaurant_id is not None:
        notify_order(restaurant_id)


@router.post("/webhooks/asaas")
async def asaas_webhook(request: Request):
    """Aviso de pagamento. Pública, mas só aceita quem manda o token combinado com o Asaas."""
    expected = os.environ.get("ASAAS_WEBHOOK_TOKEN", "")
    received = request.headers.get("asaas-access-token", "")
    if len(expected) < 32 or not hmac.compare_digest(received.encode(), expected.encode()):
        raise ApiError(401, "Token inválido.")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > 200 * 1024:
            raise ApiError(413, "Requisição grande demais.")
    try:
        event = json.loads(body)
    except ValueError:
        raise ApiError(400, "Requisição inválida.") from None
    # Aviso desconhecido também recebe 200: um erro aqui pararia a fila de avisos no Asaas.
    if isinstance(event, dict):
        await run_in_threadpool(_process, event)
    return {"received": True}
