"""Configuração lida do ambiente (ou de backend-py/.env em desenvolvimento)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _database() -> tuple[str, str]:
    """Converte a URL no formato do Prisma (?schema=pdv&pgbouncer=true) para o SQLAlchemy."""
    raw = os.environ.get("DATABASE_URL", "").strip()
    if not raw:
        raise RuntimeError("DATABASE_URL não definido.")
    parts = urlsplit(raw)
    query = dict(parse_qsl(parts.query))
    schema = query.pop("schema", "public")
    for prisma_only in ("pgbouncer", "connection_limit", "pool_timeout"):
        query.pop(prisma_only, None)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
        raise RuntimeError("Nome de schema inválido em DATABASE_URL.")
    url = urlunsplit(("postgresql+psycopg", parts.netloc, parts.path, urlencode(query), ""))
    return url, schema


@dataclass(frozen=True)
class Settings:
    database_url: str
    db_schema: str
    jwt_secret: str
    cors_origins: tuple[str, ...]
    cors_origin_regex: str | None
    trust_proxy: int
    timezone: ZoneInfo
    enable_docs: bool


def _load() -> Settings:
    url, schema = _database()
    secret = os.environ.get("JWT_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("JWT_SECRET ausente ou curto. Defina um valor aleatório com pelo menos 32 caracteres.")
    origins = os.environ.get("CORS_ORIGINS", "app://.,http://localhost:5199")
    return Settings(
        database_url=url,
        db_schema=schema,
        jwt_secret=secret,
        cors_origins=tuple(o.strip() for o in origins.split(",") if o.strip()),
        # Padrão opcional, comparado com a origem inteira. Ex.: links de preview do Vercel.
        cors_origin_regex=os.environ.get("CORS_ORIGIN_REGEX", "").strip() or None,
        trust_proxy=int(os.environ.get("TRUST_PROXY", "0")),
        timezone=ZoneInfo(os.environ.get("APP_TIMEZONE", "America/Sao_Paulo")),
        enable_docs=os.environ.get("ENABLE_DOCS", "").lower() in ("1", "true", "yes"),
    )


settings = _load()
