import re

from fastapi import APIRouter, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db import DB
from ..models import Restaurant, User
from ..security import Auth, SlidingWindow, client_ip, hash_password, is_hashed, sign_token, verify_password
from ..serialize import row
from ..validation import ApiError, text, valid_password
from . import Payload

router = APIRouter()

login_limiter = SlidingWindow(limit=10, seconds=15 * 60)
register_limiter = SlidingWindow(limit=5, seconds=60 * 60)
SLUG = re.compile(r"^[a-z0-9_.-]{3,40}$")


@router.get("/health")
def health():
    return {"status": "ok"}


@router.post("/login")
def login(request: Request, payload: Payload, db: DB):
    slug, username, password = payload.get("restaurantSlug"), payload.get("username"), payload.get("password")
    key = f"{client_ip(request)}|{str(slug).lower()}|{str(username).lower()}"
    if login_limiter.blocked(key):
        raise ApiError(429, "Muitas tentativas. Aguarde 15 minutos.")

    def invalid() -> ApiError:
        login_limiter.hit(key)
        return ApiError(401, "Restaurante, usuário ou senha incorretos.")

    if not all(isinstance(v, str) for v in (slug, username, password)) or len(password) > 200:
        raise invalid()

    restaurant = db.scalar(select(Restaurant).where(Restaurant.slug == slug.strip()))
    user = (
        db.scalar(select(User).where(User.restaurantId == restaurant.id, User.username == username))
        if restaurant
        else None
    )
    if not verify_password(password, user.password if user else None) or not user or not restaurant:
        raise invalid()

    # Converte senhas antigas em texto puro no primeiro login válido.
    if not is_hashed(user.password):
        user.password = hash_password(password)
        db.commit()

    token = sign_token(Auth(userId=user.id, role=user.role, restaurantId=restaurant.id, name=user.name))
    return {
        "token": token,
        "user": {
            "id": user.id,
            "name": user.name,
            "username": user.username,
            "role": user.role,
            "restaurantId": restaurant.id,
            "restaurantName": restaurant.name,
        },
    }


@router.post("/restaurants")
def register(request: Request, payload: Payload, db: DB):
    ip = client_ip(request)
    if register_limiter.blocked(ip):
        raise ApiError(429, "Muitos cadastros. Tente mais tarde.")
    register_limiter.hit(ip)

    name = text(payload.get("restaurantName"), "restaurantName")
    slug = text(payload.get("restaurantSlug"), "restaurantSlug", 40).lower()
    owner = text(payload.get("ownerName"), "ownerName")
    username = text(payload.get("username"), "username", 40)
    password = valid_password(payload.get("password"))
    if not SLUG.match(slug):
        raise ApiError(400, "O @ deve ter de 3 a 40 letras, números, ponto, hífen ou sublinhado.")

    if db.scalar(select(Restaurant.id).where(Restaurant.slug == slug)):
        raise ApiError(400, "Este @ já está em uso por outro restaurante.")

    restaurant = Restaurant(name=name, slug=slug)
    try:
        db.add(restaurant)
        db.flush()
        db.add(User(name=owner, username=username, password=hash_password(password), role="ADMIN",
                    restaurantId=restaurant.id))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(400, "Este @ já está em uso por outro restaurante.") from None

    return {"success": True, "message": "Restaurante criado com sucesso!", "data": {"restaurant": row(restaurant)}}
