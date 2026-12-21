"""Produtos, categorias, formas de pagamento e jornadas."""

from fastapi import APIRouter
from sqlalchemy import func, select

from ..db import DB
from ..models import Category, PaymentMethod, Product, Shift
from ..security import AuthDep
from ..serialize import row
from ..validation import ApiError, hhmm, int_id, money, text
from . import Payload

router = APIRouter()

PAYMENT_TYPES = ("CASH", "PIX", "CARD", "OTHER")


# ---------------------------------------------------------------- produtos

def _product_fields(payload: dict, db: DB, rid: int) -> dict:
    category_id = int_id(payload.get("categoryId"), "categoryId")
    if not db.scalar(select(func.count()).where(Category.id == category_id, Category.restaurantId == rid)):
        raise ApiError(400, "Categoria inválida.")
    code = payload.get("code")
    return {
        "name": text(payload.get("name"), "name"),
        "price": money(payload.get("price"), "price"),
        "cost": money(payload.get("cost"), "cost", 0),
        "code": code.strip()[:40] if isinstance(code, str) else "",
        "categoryId": category_id,
    }


@router.get("/products")
def list_products(auth: AuthDep, db: DB):
    products = db.scalars(select(Product).where(Product.restaurantId == auth.restaurantId).order_by(Product.id))
    return [{**row(p), "category": row(p.category)} for p in products]


@router.post("/products")
def create_product(payload: Payload, auth: AuthDep, db: DB):
    product = Product(**_product_fields(payload, db, auth.restaurantId), restaurantId=auth.restaurantId)
    db.add(product)
    db.commit()
    return row(product)


@router.put("/products/{product_id}")
def update_product(product_id: int, payload: Payload, auth: AuthDep, db: DB):
    fields = _product_fields(payload, db, auth.restaurantId)
    product = db.get(Product, product_id)
    for key, value in fields.items():
        setattr(product, key, value)
    db.commit()
    return row(product)


@router.delete("/products/{product_id}")
def delete_product(product_id: int, db: DB):
    db.delete(db.get(Product, product_id))
    db.commit()
    return {"success": True}


# ---------------------------------------------------------------- categorias

@router.get("/categories")
def list_categories(auth: AuthDep, db: DB):
    counts = dict(db.execute(
        select(Product.categoryId, func.count()).where(Product.categoryId.is_not(None)).group_by(Product.categoryId)
    ).all())
    categories = db.scalars(select(Category).where(Category.restaurantId == auth.restaurantId).order_by(Category.id))
    return [{**row(c), "_count": {"products": counts.get(c.id, 0)}} for c in categories]


@router.post("/categories")
def create_category(payload: Payload, auth: AuthDep, db: DB):
    kitchen = payload.get("kitchen")
    category = Category(
        name=text(payload.get("name"), "name"),
        kitchen=text(kitchen, "kitchen", 60) if kitchen else None,
        restaurantId=auth.restaurantId,
    )
    db.add(category)
    db.commit()
    return row(category)


@router.delete("/categories/{category_id}")
def delete_category(category_id: int, db: DB):
    db.delete(db.get(Category, category_id))
    db.commit()
    return {"success": True}


# ---------------------------------------------------------------- formas de pagamento

@router.get("/payments")
def list_payments(auth: AuthDep, db: DB):
    methods = db.scalars(
        select(PaymentMethod).where(PaymentMethod.restaurantId == auth.restaurantId).order_by(PaymentMethod.id)
    )
    return [row(m) for m in methods]


@router.post("/payments")
def create_payment(payload: Payload, auth: AuthDep, db: DB):
    kind = payload.get("type")
    method = PaymentMethod(
        name=text(payload.get("name"), "name", 60),
        type=kind if kind in PAYMENT_TYPES else "OTHER",
        active=payload.get("active") is not False,
        restaurantId=auth.restaurantId,
    )
    db.add(method)
    db.commit()
    return row(method)


@router.put("/payments/{method_id}")
def update_payment(method_id: int, payload: Payload, db: DB):
    method = db.get(PaymentMethod, method_id)
    method.active = payload.get("active") is True
    db.commit()
    return row(method)


@router.delete("/payments/{method_id}")
def delete_payment(method_id: int, db: DB):
    db.delete(db.get(PaymentMethod, method_id))
    db.commit()
    return {"success": True}


# ---------------------------------------------------------------- jornadas

def _shift_fields(payload: dict) -> dict:
    return {
        "name": text(payload.get("name"), "name", 60),
        "startTime": hhmm(payload.get("startTime"), "startTime"),
        "endTime": hhmm(payload.get("endTime"), "endTime"),
    }


@router.get("/shifts")
def list_shifts(auth: AuthDep, db: DB):
    shifts = db.scalars(select(Shift).where(Shift.restaurantId == auth.restaurantId).order_by(Shift.id))
    return [row(s) for s in shifts]


@router.post("/shifts")
def create_shift(payload: Payload, auth: AuthDep, db: DB):
    shift = Shift(**_shift_fields(payload), restaurantId=auth.restaurantId)
    db.add(shift)
    db.commit()
    return row(shift)


@router.put("/shifts/{shift_id}")
def update_shift(shift_id: int, payload: Payload, db: DB):
    fields = _shift_fields(payload)
    shift = db.get(Shift, shift_id)
    for key, value in fields.items():
        setattr(shift, key, value)
    db.commit()
    return row(shift)


@router.delete("/shifts/{shift_id}")
def delete_shift(shift_id: int, db: DB):
    db.delete(db.get(Shift, shift_id))
    db.commit()
    return {"success": True}
