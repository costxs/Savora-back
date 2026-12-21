"""Canal de eventos em tempo real (Server-Sent Events), separado por restaurante.

Substitui o Realtime do Supabase, que entregava eventos de todos os restaurantes
para qualquer um com a chave pública.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from .security import AuthDep
from .validation import ApiError

MAX_SUBSCRIBERS_PER_RESTAURANT = 50
HEARTBEAT_SECONDS = 20
# Força o cliente a reconectar e reautenticar. Abaixo de 15 minutos de propósito:
# a reconexão conta como requisição e impede que o plano gratuito do Render adormeça.
MAX_STREAM_SECONDS = 10 * 60


class EventBus:
    def __init__(self) -> None:
        self._subscribers: dict[int, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self, restaurant_id: int) -> asyncio.Queue[dict[str, Any]]:
        if len(self._subscribers[restaurant_id]) >= MAX_SUBSCRIBERS_PER_RESTAURANT:
            raise ApiError(429, "Conexões demais para este restaurante.")
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers[restaurant_id].add(queue)
        return queue

    def unsubscribe(self, restaurant_id: int, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers[restaurant_id].discard(queue)
        if not self._subscribers[restaurant_id]:
            self._subscribers.pop(restaurant_id, None)

    def publish(self, restaurant_id: int, event: dict[str, Any]) -> None:
        """Pode ser chamado das rotas síncronas, que rodam em outras threads."""
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._fanout, restaurant_id, event)

    def _fanout(self, restaurant_id: int, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(restaurant_id, ())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass  # Cliente lento: o polling da tela cobre a perda.


bus = EventBus()
router = APIRouter()


def notify_order(restaurant_id: int, order_id: int | None = None) -> None:
    bus.publish(restaurant_id, {"type": "order", "orderId": order_id})


def notify_print(
    restaurant_id: int, request_id: int, order_id: int, status: str, ticket: dict[str, Any] | None = None
) -> None:
    """`ticket` leva mesa, garçom e itens para o computador imprimir sem nova chamada à API."""
    bus.publish(
        restaurant_id, {"type": "print", "id": request_id, "orderId": order_id, "status": status, **(ticket or {})}
    )


@router.get("/events")
async def events(request: Request, auth: AuthDep) -> StreamingResponse:
    queue = bus.subscribe(auth.restaurantId)

    async def stream():
        deadline = time.monotonic() + MAX_STREAM_SECONDS
        try:
            yield "retry: 3000\n\n"
            while time.monotonic() < deadline:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                    yield f"data: {json.dumps(event)}\n\n"
                except TimeoutError:
                    yield ": ping\n\n"
                if await request.is_disconnected():
                    break
        finally:
            bus.unsubscribe(auth.restaurantId, queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
