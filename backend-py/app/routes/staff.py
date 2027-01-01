import logging

from fastapi import APIRouter, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db import DB
from ..models import User
from ..security import ROLES, AuthDep, SlidingWindow, client_ip, forget_user, hash_password, verify_password
from ..validation import ApiError, text, valid_email, valid_password
from . import EMAIL_TAKEN, Payload, email_taken

router = APIRouter()
log = logging.getLogger("pdv.staff")
password_limiter = SlidingWindow(limit=5, seconds=15 * 60)


@router.get("/users/{restaurant_id}")
def list_users(restaurant_id: int, auth: AuthDep, db: DB):
    can_manage = auth.role in ("ADMIN", "MANAGER")
    users = db.scalars(select(User).where(User.restaurantId == auth.restaurantId).order_by(User.id))
    return [
        {"id": u.id, "name": u.name,
         **({"username": u.username, "email": u.email, "role": u.role} if can_manage else {})}
        for u in users
    ]


def _public(user: User) -> dict:
    return {"id": user.id, "name": user.name, "username": user.username, "email": user.email, "role": user.role}


def _save(db: DB) -> None:
    try:
        db.commit()
    except IntegrityError:
        # Dois cadastros com o mesmo email ao mesmo tempo: o índice único do banco barra o segundo.
        db.rollback()
        raise ApiError(400, EMAIL_TAKEN) from None


@router.post("/users")
def create_user(payload: Payload, auth: AuthDep, db: DB):
    name = text(payload.get("name"), "name")
    username = text(payload.get("username"), "username", 40)
    email = valid_email(payload.get("email"))
    password = valid_password(payload.get("password"))
    role = payload.get("role")
    if role not in ROLES or (role == "ADMIN" and auth.role != "ADMIN"):
        raise ApiError(403, "Cargo não permitido.")

    if db.scalar(select(User.id).where(User.username == username, User.restaurantId == auth.restaurantId)):
        raise ApiError(400, "Nome de usuário já existe neste restaurante.")
    if email_taken(db, email):
        raise ApiError(400, EMAIL_TAKEN)

    user = User(name=name, username=username, email=email, password=hash_password(password), role=role,
                restaurantId=auth.restaurantId)
    db.add(user)
    _save(db)
    return {"success": True, "user": _public(user)}


@router.put("/users/{user_id}")
def update_user(user_id: int, payload: Payload, auth: AuthDep, db: DB):
    """Admin e gerente trocam o email e o cargo da equipe. Só muda o que vier no corpo."""
    user = db.get(User, user_id)
    if user.role == "ADMIN" and auth.role != "ADMIN" and user.id != auth.userId:
        raise ApiError(403, "Só o administrador altera os dados de outro administrador.")

    if "email" not in payload and "role" not in payload:
        raise ApiError(400, "Nada para alterar.")
    if "email" in payload:
        email = valid_email(payload.get("email"))
        if email_taken(db, email, except_id=user.id):
            raise ApiError(400, EMAIL_TAKEN)
        user.email = email

    old_role, role = user.role, payload.get("role", user.role)
    if role != old_role:
        # Ninguém muda o próprio cargo: assim o restaurante nunca fica sem administrador.
        if user.id == auth.userId:
            raise ApiError(403, "Você não pode mudar o próprio cargo. Peça a outro administrador.")
        if role not in ROLES or (role == "ADMIN" and auth.role != "ADMIN"):
            raise ApiError(403, "Cargo não permitido.")
        user.role = role
    _save(db)
    if role != old_role:
        forget_user(user.id)
        log.info("Cargo do usuário %s: %s para %s, por %s", user.id, old_role, role, auth.userId)
    return {"success": True, "user": _public(user)}


@router.post("/users/change-password")
def change_password(request: Request, payload: Payload, auth: AuthDep, db: DB):
    """O usuário troca a própria senha. O id vem do token, nunca do corpo."""
    key = f"{client_ip(request)}|{auth.userId}"
    if password_limiter.blocked(key):
        raise ApiError(429, "Muitas tentativas. Aguarde 15 minutos.")

    current, new = payload.get("currentPassword"), payload.get("newPassword")
    user = db.get(User, auth.userId)
    if not isinstance(current, str) or len(current) > 200 or not verify_password(current, user.password):
        password_limiter.hit(key)
        raise ApiError(400, "A senha atual está incorreta.")
    new = valid_password(new)
    if new == current:
        raise ApiError(400, "A nova senha deve ser diferente da atual.")

    user.password = hash_password(new)
    db.commit()
    return {"success": True}
