"""Esqueci minha senha: código de 6 dígitos enviado ao email cadastrado, válido por 15 minutos."""

import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from html import escape

from fastapi import APIRouter, BackgroundTasks, Request
from sqlalchemy import delete, func, select

from .. import mailer
from ..config import settings
from ..db import DB
from ..models import PasswordReset, Restaurant, User, utcnow
from ..security import SlidingWindow, client_ip, hash_password
from ..validation import ApiError, valid_password
from . import Payload

router = APIRouter()

CODE_TTL = timedelta(minutes=15)
MAX_ATTEMPTS = 5
CODE = re.compile(r"^\d{6}$")
forgot_ip_limiter = SlidingWindow(limit=5, seconds=15 * 60)
forgot_user_limiter = SlidingWindow(limit=3, seconds=15 * 60)
reset_limiter = SlidingWindow(limit=10, seconds=15 * 60)

SENT = ("Se a conta tiver email cadastrado, enviamos um código para ele. O código vale 15 minutos. "
        "Não chegou? Confira o spam ou peça ao administrador para cadastrar seu email.")
INVALID = "Código inválido ou expirado. Peça um novo código."


def _code_hash(user_id: int, code: str) -> str:
    return hmac.new(settings.jwt_secret.encode(), f"reset:{user_id}:{code}".encode(), hashlib.sha256).hexdigest()


def _find_user(db: DB, payload: dict) -> User | None:
    """Mesma identificação do login: email, ou @restaurante + usuário."""
    email = payload.get("email")
    if isinstance(email, str) and email.strip():
        email = email.strip().lower()
        return db.scalar(select(User).where(func.lower(User.email) == email)) if len(email) <= 254 else None
    slug, username = payload.get("restaurantSlug"), payload.get("username")
    if not isinstance(slug, str) or not isinstance(username, str) or len(slug) > 60 or len(username) > 60:
        return None
    return db.scalar(
        select(User).join(Restaurant, Restaurant.id == User.restaurantId)
        .where(Restaurant.slug == slug.strip().lstrip("@").lower(), User.username == username.strip())
    )


def _message(name: str, code: str) -> tuple[str, str, str]:
    subject = f"Savora: seu código para redefinir a senha é {code}"
    text = (f"Olá, {name}.\n\nSeu código para redefinir a senha do Savora é: {code}\n\n"
            "Ele vale por 15 minutos. Se você não pediu, ignore este email: sua senha continua a mesma.")
    html = (f"<div style=\"font-family:Arial,sans-serif;color:#333\"><p>Olá, {escape(name)}.</p>"
            "<p>Seu código para redefinir a senha do <b>Savora</b> é:</p>"
            f"<p style=\"font-size:32px;font-weight:bold;letter-spacing:6px;color:#6200EE\">{code}</p>"
            "<p>Ele vale por 15 minutos. Se você não pediu, ignore este email: sua senha continua a mesma.</p></div>")
    return subject, text, html


@router.post("/password/forgot")
def forgot(request: Request, payload: Payload, db: DB, background: BackgroundTasks):
    if not mailer.configured():
        raise ApiError(503, "O envio de email ainda não foi configurado. Peça ao administrador para trocar sua senha.")
    ip = client_ip(request)
    if forgot_ip_limiter.blocked(ip):
        raise ApiError(429, "Muitos pedidos. Aguarde 15 minutos.")
    forgot_ip_limiter.hit(ip)

    user = _find_user(db, payload)
    # A resposta é a mesma com ou sem conta, para não revelar quem está cadastrado.
    if user and user.email and not forgot_user_limiter.blocked(str(user.id)):
        forgot_user_limiter.hit(str(user.id))
        code = f"{secrets.randbelow(1_000_000):06d}"
        db.execute(delete(PasswordReset).where(PasswordReset.userId == user.id))
        db.add(PasswordReset(userId=user.id, codeHash=_code_hash(user.id, code), expiresAt=utcnow() + CODE_TTL))
        db.commit()
        background.add_task(mailer.send, user.email, *_message(user.name, code))
    return {"success": True, "message": SENT}


@router.post("/password/reset")
def reset(request: Request, payload: Payload, db: DB):
    ip = client_ip(request)
    if reset_limiter.blocked(ip):
        raise ApiError(429, "Muitas tentativas. Aguarde 15 minutos.")
    new = valid_password(payload.get("newPassword"))
    code = payload.get("code")
    code = code.strip() if isinstance(code, str) else ""

    def invalid() -> ApiError:
        reset_limiter.hit(ip)
        return ApiError(400, INVALID)

    user = _find_user(db, payload) if CODE.match(code) else None
    record = (
        db.scalar(select(PasswordReset).where(PasswordReset.userId == user.id).with_for_update())
        if user else None
    )
    if not record or record.expiresAt < utcnow() or record.attempts >= MAX_ATTEMPTS:
        raise invalid()
    if not hmac.compare_digest(record.codeHash, _code_hash(user.id, code)):
        record.attempts += 1
        db.commit()
        raise invalid()

    user.password = hash_password(new)
    db.delete(record)
    db.commit()
    return {"success": True}
