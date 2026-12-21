from fastapi import APIRouter, Request
from sqlalchemy import select

from ..db import DB
from ..models import User
from ..security import ROLES, AuthDep, SlidingWindow, client_ip, hash_password, verify_password
from ..validation import ApiError, text, valid_password
from . import Payload

router = APIRouter()
password_limiter = SlidingWindow(limit=5, seconds=15 * 60)


@router.get("/users/{restaurant_id}")
def list_users(restaurant_id: int, auth: AuthDep, db: DB):
    can_manage = auth.role in ("ADMIN", "MANAGER")
    users = db.scalars(select(User).where(User.restaurantId == auth.restaurantId).order_by(User.id))
    return [
        {"id": u.id, "name": u.name, **({"username": u.username, "role": u.role} if can_manage else {})}
        for u in users
    ]


@router.post("/users")
def create_user(payload: Payload, auth: AuthDep, db: DB):
    name = text(payload.get("name"), "name")
    username = text(payload.get("username"), "username", 40)
    password = valid_password(payload.get("password"))
    role = payload.get("role")
    if role not in ROLES or (role == "ADMIN" and auth.role != "ADMIN"):
        raise ApiError(403, "Cargo não permitido.")

    if db.scalar(select(User.id).where(User.username == username, User.restaurantId == auth.restaurantId)):
        raise ApiError(400, "Nome de usuário já existe neste restaurante.")

    user = User(name=name, username=username, password=hash_password(password), role=role,
                restaurantId=auth.restaurantId)
    db.add(user)
    db.commit()
    return {"success": True, "user": {"id": user.id, "name": user.name, "username": user.username, "role": user.role}}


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
