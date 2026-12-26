from typing import Annotated, Any

from fastapi import Body
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import User

Payload = Annotated[dict[str, Any], Body()]

EMAIL_TAKEN = "Este email já está cadastrado em outra conta."


def email_taken(db: Session, email: str, except_id: int | None = None) -> bool:
    """O email serve de login sem o @ do restaurante, então vale para o sistema todo."""
    query = select(User.id).where(func.lower(User.email) == email)
    if except_id is not None:
        query = query.where(User.id != except_id)
    return db.scalar(query) is not None
