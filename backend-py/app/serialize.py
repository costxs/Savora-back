"""Converte linhas do banco no mesmo JSON que o Prisma devolvia ao frontend."""

from datetime import date, datetime
from typing import Any

from .models import Base, Order


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=None).isoformat(timespec="milliseconds") + "Z"


def row(obj: Base | None) -> dict[str, Any] | None:
    if obj is None:
        return None
    out: dict[str, Any] = {}
    for column in obj.__table__.columns:
        value = getattr(obj, column.key)
        out[column.key] = iso(value) if isinstance(value, datetime) else value.isoformat() if isinstance(value, date) else value
    return out


def order_with_items(order: Order) -> dict[str, Any]:
    data = row(order)
    data["items"] = [{**row(item), "product": row(item.product)} for item in order.items]
    return data
