from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from .config import settings

# prepare_threshold=None: o pooler do Supabase (modo transação) não suporta prepared statements.
# Sem pool_pre_ping: ele gastaria uma ida e volta ao banco em toda requisição. As conexões são
# renovadas a cada 3 minutos e o keepalive do TCP detecta as que caíram.
engine = create_engine(
    settings.database_url,
    pool_pre_ping=False,
    pool_recycle=180,
    pool_size=5,
    max_overflow=5,
    connect_args={
        "prepare_threshold": None,
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 3,
    },
)
SessionLocal = sessionmaker(engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


DB = Annotated[Session, Depends(get_db)]
