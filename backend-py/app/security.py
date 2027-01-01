"""Senhas, tokens, limite de tentativas e a política central de acesso."""

from __future__ import annotations

import hashlib
import hmac
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import bcrypt
import jwt
from fastapi import Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import billing
from .config import settings
from .db import get_db
from .models import Cashier, Category, Order, OrderItem, PaymentMethod, PrintRequest, Product, Shift, User
from .validation import ApiError, int_id

Role = Literal["ADMIN", "MANAGER", "CASHIER", "WAITER", "KITCHEN"]
ROLES: tuple[Role, ...] = ("ADMIN", "MANAGER", "CASHIER", "WAITER", "KITCHEN")

# ---------------------------------------------------------------- senhas

_ROUNDS = 12
_DUMMY_HASH = bcrypt.hashpw(b"senha-inexistente-para-tempo-constante", bcrypt.gensalt(_ROUNDS))
_HASH_RE = re.compile(r"^\$2[aby]\$\d{2}\$")


def is_hashed(stored: str) -> bool:
    return bool(_HASH_RE.match(stored))


def _bcrypt_bytes(password: str) -> bytes:
    # O bcrypt só considera 72 bytes. O bcryptjs do backend antigo truncava do mesmo jeito.
    return password.encode()[:72]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_bcrypt_bytes(password), bcrypt.gensalt(_ROUNDS)).decode()


def verify_password(password: str, stored: str | None) -> bool:
    """Aceita senhas antigas em texto puro para que possam ser convertidas no próximo login."""
    if not stored:
        bcrypt.checkpw(_bcrypt_bytes(password), _DUMMY_HASH)
        return False
    if is_hashed(stored):
        return bcrypt.checkpw(_bcrypt_bytes(password), stored.encode())
    return hmac.compare_digest(
        hashlib.sha256(password.encode()).digest(), hashlib.sha256(stored.encode()).digest()
    )


# ---------------------------------------------------------------- tokens


@dataclass(frozen=True)
class Auth:
    userId: int
    role: Role
    restaurantId: int
    name: str = ""


def sign_token(auth: Auth) -> str:
    now = datetime.now(UTC)
    payload = {
        "userId": auth.userId,
        "role": auth.role,
        "restaurantId": auth.restaurantId,
        "iat": now,
        "exp": now + timedelta(hours=12),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


# ---------------------------------------------------------------- limite de tentativas


class SlidingWindow:
    """Limite em memória. Vale para um único processo, que é como a API roda."""

    def __init__(self, limit: int, seconds: int) -> None:
        self.limit = limit
        self.seconds = seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self.seconds:
            hits.popleft()
        return hits

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.limit

    def hit(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._prune(key, now).append(now)
            if len(self._hits) > 10_000:
                for stale in [k for k in self._hits if not self._prune(k, now)]:
                    del self._hits[stale]


def client_ip(request: Request) -> str:
    hops = settings.trust_proxy
    if hops > 0:
        chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        if len(chain) >= hops:
            return chain[-hops]
    return request.client.host if request.client else "desconhecido"


# ---------------------------------------------------------------- política de acesso

ALL = ROLES
MANAGERS: tuple[Role, ...] = ("ADMIN", "MANAGER")
CASH: tuple[Role, ...] = ("ADMIN", "MANAGER", "CASHIER")
FLOOR: tuple[Role, ...] = ("ADMIN", "MANAGER", "CASHIER", "WAITER")
KITCHEN: tuple[Role, ...] = ("ADMIN", "MANAGER", "KITCHEN")

Resource = Literal[
    "order", "item", "cashier", "product", "category", "payment", "shift", "print", "restaurant", "user"
]


@dataclass(frozen=True)
class Rule:
    method: str
    path: re.Pattern[str]
    roles: tuple[Role, ...]
    owns: Resource | None = None


def rule(method: str, path: str, roles: tuple[Role, ...], owns: Resource | None = None) -> Rule:
    return Rule(method, re.compile("^" + path.replace(":id", r"(\d{1,10})") + "$"), roles, owns)


# Uma rota que não estiver aqui é negada.
POLICY: tuple[Rule, ...] = (
    rule("GET", "/events", ALL),
    rule("GET", "/cashier/status", ALL),
    rule("GET", "/cashier/history", CASH),
    rule("POST", "/cashier/open", CASH),
    rule("POST", "/cashier/close", CASH),
    rule("GET", "/cashier/tips", CASH),
    rule("GET", "/cashier/active-sales", CASH),
    rule("GET", "/cashier/movements", CASH),
    rule("POST", "/cashier/movements", CASH),
    rule("GET", "/cashier/:id/report", CASH, "cashier"),
    rule("GET", "/orders/open", FLOOR),
    rule("POST", "/orders", FLOOR),
    rule("POST", "/orders/close", FLOOR),
    rule("POST", "/orders/pay", FLOOR),
    rule("POST", "/orders/transfer", FLOOR),
    rule("POST", "/orders/note", FLOOR),
    # Garçom não dá desconto: passa por quem responde pelo caixa.
    rule("POST", "/orders/discount", CASH),
    rule("GET", "/orders/:id", ALL, "order"),
    # Garçom só remove o que lançou, em pedido aberto (checado na rota).
    rule("DELETE", "/orders/:id", MANAGERS + ("WAITER",), "order"),
    rule("DELETE", "/orders/items/:id", FLOOR, "item"),
    rule("POST", "/print-requests", FLOOR),
    rule("PATCH", "/print-requests/:id", ALL, "print"),
    rule("GET", "/print-requests/pending", ("ADMIN", "MANAGER", "CASHIER", "KITCHEN")),
    rule("GET", "/products", ALL),
    rule("POST", "/products", MANAGERS),
    rule("POST", "/products/import", MANAGERS),
    rule("PUT", "/products/:id", MANAGERS, "product"),
    rule("DELETE", "/products/:id", MANAGERS, "product"),
    rule("GET", "/categories", ALL),
    rule("POST", "/categories", MANAGERS),
    rule("DELETE", "/categories/:id", MANAGERS, "category"),
    rule("GET", "/payments", ALL),
    rule("POST", "/payments", MANAGERS),
    rule("PUT", "/payments/:id", MANAGERS, "payment"),
    rule("DELETE", "/payments/:id", MANAGERS, "payment"),
    rule("GET", "/shifts", ALL),
    rule("POST", "/shifts", MANAGERS),
    rule("PUT", "/shifts/:id", MANAGERS, "shift"),
    rule("DELETE", "/shifts/:id", MANAGERS, "shift"),
    rule("GET", "/kitchen/orders", KITCHEN),
    rule("PATCH", "/kitchen/orders/:id/status", KITCHEN, "order"),
    rule("GET", "/financial/kpi", MANAGERS),
    rule("GET", "/financial/evolution", MANAGERS),
    rule("GET", "/financial/dre", MANAGERS),
    rule("GET", "/financial/payables", MANAGERS),
    rule("POST", "/financial/payables", MANAGERS),
    rule("GET", "/users/:id", ALL, "restaurant"),
    rule("POST", "/users", MANAGERS),
    rule("PUT", "/users/:id", MANAGERS, "user"),
    rule("POST", "/users/change-password", ALL),
    rule("GET", "/subscription", ALL),
    rule("POST", "/subscription/check", ALL),
    rule("POST", "/subscription/pay", MANAGERS),
)

PUBLIC = {
    ("POST", "/login"), ("POST", "/restaurants"), ("GET", "/health"),
    ("POST", "/password/forgot"), ("POST", "/password/reset"),
    ("POST", "/webhooks/asaas"),  # confere o próprio token
}

# O que continua funcionando com a assinatura vencida: ver a situação e pagar.
WITHOUT_SUBSCRIPTION = {"/subscription", "/subscription/check", "/subscription/pay", "/users/change-password"}


def _belongs(db: Session, resource: Resource, id_: int, rid: int) -> bool:
    def exists(*where) -> bool:
        return bool(db.scalar(select(func.count()).where(*where)))

    match resource:
        case "restaurant":
            return id_ == rid
        case "order":
            return exists(Order.id == id_, Order.restaurantId == rid)
        case "item":
            return exists(OrderItem.id == id_, OrderItem.orderId == Order.id, Order.restaurantId == rid)
        case "cashier":
            return exists(Cashier.id == id_, Cashier.restaurantId == rid)
        case "product":
            return exists(Product.id == id_, Product.restaurantId == rid)
        case "category":
            return exists(Category.id == id_, Category.restaurantId == rid)
        case "payment":
            return exists(PaymentMethod.id == id_, PaymentMethod.restaurantId == rid)
        case "shift":
            return exists(Shift.id == id_, Shift.restaurantId == rid)
        case "print":
            return exists(PrintRequest.id == id_, PrintRequest.orderId == Order.id, Order.restaurantId == rid)
        case "user":
            return exists(User.id == id_, User.restaurantId == rid)


def guard(request: Request, db: Session = Depends(get_db)) -> None:
    method = request.method
    path = request.url.path.rstrip("/") or "/"
    if method == "OPTIONS" or (method, path.lower()) in PUBLIC:
        return

    header = request.headers.get("authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if not token:
        raise ApiError(401, "Faça login para continuar.")

    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], options={"require": ["exp"]})
        user_id = int_id(payload.get("userId"), "userId")
    except (jwt.PyJWTError, ApiError):
        raise ApiError(401, "Sessão expirada. Faça login novamente.") from None

    auth = _cached_user(db, user_id)
    # As telas abrem conforme o cargo do login: se ele mudou, a pessoa entra de novo.
    if payload.get("role") != auth.role:
        raise ApiError(401, "Seu cargo mudou. Entre de novo.")

    matched = next((r for r in POLICY if r.method == method and r.path.match(path)), None)
    if matched is None or auth.role not in ROLES or auth.role not in matched.roles:
        raise ApiError(403, "Você não tem permissão para esta ação.")

    if path not in WITHOUT_SUBSCRIPTION and billing.is_blocked(db, auth.restaurantId):
        raise ApiError(402, "Assinatura vencida. O administrador precisa fazer o pagamento para liberar o acesso.",
                       "SUBSCRIPTION_BLOCKED")

    if matched.owns:
        target = int(matched.path.match(path).group(1))
        if not _belongs(db, matched.owns, target, auth.restaurantId):
            raise ApiError(404, "Registro não encontrado.")

    request.state.auth = auth
    # Libera a conexão: o canal de eventos fica aberto por muito tempo.
    db.rollback()


# O banco fica longe do servidor (cada consulta custa ~100 ms), então o usuário do token
# fica em memória por pouco tempo. Remoção ou troca de cargo vale em até AUTH_CACHE_SECONDS.
AUTH_CACHE_SECONDS = 30.0
_auth_cache: dict[int, tuple[float, Auth]] = {}


def _cached_user(db: Session, user_id: int) -> Auth:
    now = time.monotonic()
    cached = _auth_cache.get(user_id)
    if cached and cached[0] > now:
        return cached[1]
    user = db.get(User, user_id)
    if user is None:
        _auth_cache.pop(user_id, None)
        raise ApiError(401, "Sessão inválida. Faça login novamente.")
    auth = Auth(userId=user.id, role=user.role, restaurantId=user.restaurantId, name=user.name)
    if len(_auth_cache) > 5_000:
        _auth_cache.clear()
    _auth_cache[user_id] = (now + AUTH_CACHE_SECONDS, auth)
    return auth


def forget_user(user_id: int) -> None:
    """Faz a troca de cargo valer já no próximo acesso."""
    _auth_cache.pop(user_id, None)


def current_auth(request: Request, _: None = Depends(guard)) -> Auth:
    return request.state.auth


AuthDep = Annotated[Auth, Depends(current_auth)]
