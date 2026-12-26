"""Validação dos campos recebidos. Aceita os mesmos formatos que o frontend já envia."""

import math
import re
from typing import Any

from fastapi import HTTPException

EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_INT = 2_147_483_647


class ApiError(HTTPException):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(status_code=status, detail=message)


def _number(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return float(value.strip().replace(",", ".", 1))
    raise ValueError


def money(value: Any, field: str, fallback: float | None = None) -> float:
    if (value is None or value == "") and fallback is not None:
        return fallback
    try:
        number = _number(value)
    except ValueError:
        raise ApiError(400, f"Valor inválido em {field}.") from None
    if not math.isfinite(number) or number < 0 or number > 10_000_000:
        raise ApiError(400, f"Valor inválido em {field}.")
    return math.floor(number * 100 + 0.5) / 100


def int_id(value: Any, field: str) -> int:
    try:
        number = _number(value)
    except ValueError:
        raise ApiError(400, f"Campo inválido: {field}.") from None
    if not math.isfinite(number) or not number.is_integer() or number < 1 or number > MAX_INT:
        raise ApiError(400, f"Campo inválido: {field}.")
    return int(number)


def text(value: Any, field: str, max_len: int = 120) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > max_len:
        raise ApiError(400, f"Campo inválido: {field}.")
    return value.strip()


def valid_password(value: Any) -> str:
    if not isinstance(value, str) or not 8 <= len(value) <= 72 or len(value.encode()) > 72:
        raise ApiError(400, "A senha deve ter entre 8 e 72 caracteres.")
    return value


def valid_email(value: Any) -> str:
    """Email guardado em minúsculas: o índice único do banco também ignora maiúsculas."""
    email = value.strip().lower() if isinstance(value, str) else ""
    if len(email) > 254 or not EMAIL.match(email):
        raise ApiError(400, "Informe um email válido.")
    return email


def hhmm(value: Any, field: str) -> str:
    if not isinstance(value, str) or not HHMM.match(value):
        raise ApiError(400, f"Horário inválido em {field}.")
    return value
