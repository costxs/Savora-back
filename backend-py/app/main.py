"""API do PDV. Rode com um único processo: o canal de eventos e o limite de tentativas ficam em memória."""

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import settings
from .events import bus
from .events import router as events_router
from .routes import auth, cashier, catalog, orders, password, reports, staff
from .security import guard

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("pdv")

MAX_BODY_BYTES = 200 * 1024
SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "cross-origin-opener-policy": "same-origin",
}
# Só traduz as mensagens padrão do framework. Mensagens das rotas passam como estão.
MESSAGES = {"Not Found": "Rota não encontrada.", "Method Not Allowed": "Método não permitido."}


class HardeningMiddleware:
    """Limita o tamanho do corpo, adiciona cabeçalhos de segurança e registra cada requisição."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        headers = dict(scope["headers"])
        length = headers.get(b"content-length")
        too_big = length is not None and (not length.isdigit() or int(length) > MAX_BODY_BYTES)
        chunked = b"chunked" in headers.get(b"transfer-encoding", b"")
        if too_big or chunked:
            response = JSONResponse({"error": "Requisição grande demais."}, status_code=413)
            return await response(scope, receive, send)

        started = time.perf_counter()

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                elapsed = (time.perf_counter() - started) * 1000
                log.info("%s %s %s %.0fms", scope["method"], scope["path"], message["status"], elapsed)
                response_headers = MutableHeaders(scope=message)
                # Tempo gasto no servidor, visível na aba Rede do navegador para medir a latência.
                response_headers["server-timing"] = f"app;dur={elapsed:.1f}"
                response_headers["timing-allow-origin"] = "*"
                for key, value in SECURITY_HEADERS.items():
                    response_headers.setdefault(key, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


@asynccontextmanager
async def lifespan(_: FastAPI):
    bus.bind(asyncio.get_running_loop())
    yield


app = FastAPI(
    title="PDV Savora",
    lifespan=lifespan,
    dependencies=[Depends(guard)],
    docs_url="/docs" if settings.enable_docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.enable_docs else None,
)

for module in (auth, cashier, orders, catalog, password, reports, staff):
    app.include_router(module.router)
app.include_router(events_router)

app.add_middleware(HardeningMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_origin_regex=settings.cors_origin_regex,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.exception_handler(StarletteHTTPException)
async def http_error(_: Request, exc: StarletteHTTPException):
    detail = exc.detail if isinstance(exc.detail, str) else "Erro."
    return JSONResponse(
        {"error": MESSAGES.get(detail, detail)},
        status_code=exc.status_code,
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, __: RequestValidationError):
    return JSONResponse({"error": "Requisição inválida."}, status_code=400)


@app.exception_handler(Exception)
async def unexpected_error(_: Request, exc: Exception):
    log.exception("Erro não tratado", exc_info=exc)
    return JSONResponse({"error": "Erro interno do servidor."}, status_code=500)
