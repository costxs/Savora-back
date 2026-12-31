"""Assinatura do restaurante: 30 dias de acesso, 5 de carência e depois bloqueio.

O dinheiro entra pelo Asaas. A cobrança abre numa página deles, onde o cliente escolhe Pix, débito
ou crédito: nenhum dado de cartão passa por este servidor. Variáveis de ambiente:
- ASAAS_API_KEY: chave da conta. O começo dela diz se é de teste ou de produção.
- ASAAS_WEBHOOK_TOKEN: o mesmo token cadastrado no webhook do Asaas (32 caracteres ou mais).
- SUBSCRIPTION_PRICE: valor em reais (padrão 60).
Sem ASAAS_API_KEY o aviso de vencimento aparece, mas ninguém é bloqueado: não haveria como pagar.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .config import settings
from .models import Restaurant, Subscription, SubscriptionPayment, utcnow
from .validation import ApiError

log = logging.getLogger("pdv.billing")

PERIOD_DAYS = 30
GRACE_DAYS = 5
WARN_DAYS = 5
# O dia vira às 6h: nenhum restaurante é bloqueado no meio da noite de trabalho.
DAY_STARTS_AT = timedelta(hours=6)
# Uma cobrança aberta é reaproveitada por este tempo, para não gerar duas para o mesmo mês.
REUSE_DAYS = 25

State = Literal["active", "grace", "blocked"]
PAID = {"RECEIVED", "CONFIRMED", "RECEIVED_IN_CASH"}
REVERSED = {"REFUNDED", "CHARGEBACK_REQUESTED", "CHARGEBACK_DISPUTE", "AWAITING_CHARGEBACK_REVERSAL"}


def price() -> float:
    return float(os.environ.get("SUBSCRIPTION_PRICE", "60").replace(",", "."))


def configured() -> bool:
    return bool(os.environ.get("ASAAS_API_KEY"))


def today() -> date:
    return (datetime.now(settings.timezone) - DAY_STARTS_AT).date()


def state_of(valid_until: date) -> State:
    now = today()
    if now <= valid_until:
        return "active"
    return "grace" if now <= valid_until + timedelta(days=GRACE_DAYS) else "blocked"


def ensure(db: Session, restaurant_id: int, lock: bool = False) -> Subscription:
    """Assinatura do restaurante. Se ainda não existe, começa agora com os 30 dias grátis."""
    query = select(Subscription).where(Subscription.restaurantId == restaurant_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    subscription = db.scalar(query)
    if subscription is None:
        db.execute(insert(Subscription)
                   .values(restaurantId=restaurant_id, validUntil=today() + timedelta(days=PERIOD_DAYS),
                           createdAt=utcnow())
                   .on_conflict_do_nothing())
        subscription = db.scalar(query)
    return subscription


# ---------------------------------------------------------------- bloqueio

# Consultado em toda requisição, então fica em memória por pouco tempo (o banco fica longe).
CACHE_SECONDS = 60.0
_cache: dict[int, tuple[float, date]] = {}


def forget(restaurant_id: int) -> None:
    _cache.pop(restaurant_id, None)


def is_blocked(db: Session, restaurant_id: int) -> bool:
    if not configured():
        return False
    now = time.monotonic()
    cached = _cache.get(restaurant_id)
    if cached is None or cached[0] <= now:
        valid_until = ensure(db, restaurant_id).validUntil
        db.commit()
        if len(_cache) > 5_000:
            _cache.clear()
        cached = _cache[restaurant_id] = (now + CACHE_SECONDS, valid_until)
    return state_of(cached[1]) == "blocked"


# ---------------------------------------------------------------- Asaas

def _asaas(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    key = os.environ["ASAAS_API_KEY"]
    sandbox = key.startswith("$aact_hmlg_")
    base = os.environ.get("ASAAS_URL") or (
        "https://api-sandbox.asaas.com/v3" if sandbox else "https://api.asaas.com/v3")
    request = urllib.request.Request(
        base + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"access_token": key, "Content-Type": "application/json", "User-Agent": "salvia-pdv"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        # O corpo diz o motivo (chave inválida, CNPJ recusado...). Não contém a chave.
        detail = error.read()[:300].decode("utf-8", "replace")
        log.error("Asaas %s %s: HTTP %s %s", method, path.split("?")[0], error.code, detail)
    except (OSError, ValueError) as error:
        log.error("Asaas %s %s: %s", method, path.split("?")[0], error)
    raise ApiError(502, "O serviço de pagamento não respondeu. Tente de novo em alguns minutos.")


def open_payment(db: Session, restaurant_id: int) -> SubscriptionPayment | None:
    since = utcnow() - timedelta(days=REUSE_DAYS)
    return db.scalar(
        select(SubscriptionPayment)
        .where(SubscriptionPayment.restaurantId == restaurant_id, SubscriptionPayment.status == "PENDING",
               SubscriptionPayment.createdAt >= since, SubscriptionPayment.value == price())
        .order_by(SubscriptionPayment.id.desc())
        .limit(1)
    )


def create_payment(db: Session, restaurant_id: int, document: str | None) -> SubscriptionPayment:
    """Devolve a cobrança em aberto ou cria outra. A trava evita duas cobranças com dois cliques."""
    subscription = ensure(db, restaurant_id, lock=True)
    current = open_payment(db, restaurant_id)
    if current is not None:
        db.rollback()
        return current

    if subscription.customerId is None:
        if document is None:
            raise ApiError(400, "Informe o CPF ou CNPJ de quem paga.", "DOCUMENT_REQUIRED")
        restaurant = db.get(Restaurant, restaurant_id)
        customer = _asaas("POST", "/customers", {
            "name": restaurant.name, "cpfCnpj": document, "externalReference": f"salvia-{restaurant_id}",
            # Quem avisa do vencimento é o próprio PDV; os avisos do Asaas por SMS e email são cobrados.
            "notificationDisabled": True,
        })
        subscription.customerId = customer["id"]

    charge = _asaas("POST", "/payments", {
        "customer": subscription.customerId,
        "billingType": "UNDEFINED",  # o cliente escolhe a forma na página
        "value": price(),
        "dueDate": (datetime.now(settings.timezone).date() + timedelta(days=3)).isoformat(),
        "description": f"Sálvia PDV - {PERIOD_DAYS} dias de acesso",
        # O número do restaurante vai junto: se esta gravação falhar, o webhook ainda sabe de quem é.
        "externalReference": f"salvia-{restaurant_id}-{uuid4().hex[:12]}",
    })
    payment = SubscriptionPayment(restaurantId=restaurant_id, externalId=charge["id"], value=price(),
                                  status="PENDING", url=charge["invoiceUrl"], createdAt=utcnow())
    db.add(payment)
    db.commit()
    log.info("Cobrança %s criada para o restaurante %s", charge["id"], restaurant_id)
    return payment


def _restaurant_of(charge: dict[str, Any]) -> int | None:
    parts = str(charge.get("externalReference") or "").split("-")
    return int(parts[1]) if len(parts) == 3 and parts[0] == "salvia" and parts[1].isdigit() else None


def apply_charge(db: Session, charge: dict[str, Any]) -> int | None:
    """Atualiza a assinatura conforme a situação da cobrança no Asaas. Repetir o mesmo aviso não soma dias."""
    restaurant_id = _restaurant_of(charge)
    external_id = charge.get("id")
    if restaurant_id is None or not external_id or db.get(Restaurant, restaurant_id) is None:
        return None

    subscription = ensure(db, restaurant_id, lock=True)
    payment = db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.externalId == external_id))
    if payment is None:
        payment = SubscriptionPayment(restaurantId=restaurant_id, externalId=external_id, status="PENDING",
                                      value=float(charge.get("value") or 0), url=charge.get("invoiceUrl"),
                                      createdAt=utcnow())
        db.add(payment)

    status = charge.get("status")
    if status in PAID and payment.status in ("PENDING", "CANCELED"):
        # Pagou na carência: conta do vencimento. Já estava bloqueado: conta de hoje.
        start = today() if state_of(subscription.validUntil) == "blocked" else subscription.validUntil
        subscription.validUntil = start + timedelta(days=PERIOD_DAYS)
        payment.status, payment.paidAt = "PAID", utcnow()
        payment.method, payment.validUntil = charge.get("billingType"), subscription.validUntil
        log.info("Assinatura do restaurante %s paga até %s", restaurant_id, subscription.validUntil)
    elif status in REVERSED and payment.status == "PAID":
        subscription.validUntil -= timedelta(days=PERIOD_DAYS)
        payment.status = "REVERSED"
        log.warning("Pagamento %s do restaurante %s foi estornado", external_id, restaurant_id)
    elif charge.get("deleted") and payment.status == "PENDING":
        payment.status = "CANCELED"
    db.commit()
    forget(restaurant_id)
    return restaurant_id


def check_payment(db: Session, restaurant_id: int) -> None:
    """Pergunta ao Asaas se a cobrança aberta foi paga, para não depender só do webhook."""
    payment = open_payment(db, restaurant_id)
    external_id = payment.externalId if payment else None
    db.rollback()  # não segura a conexão enquanto espera a resposta
    if external_id:
        apply_charge(db, _asaas("GET", f"/payments/{external_id}"))
