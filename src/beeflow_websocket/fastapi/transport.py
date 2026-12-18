"""In-process transport for authenticated FastAPI connections on one event loop."""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager

from fastapi import WebSocketDisconnect

from beeflow_websocket.core.payloads import WebSocketEventPayload

Delivery = Callable[[WebSocketEventPayload], Awaitable[None]]


class InMemoryWebSocketTransport:
    """Keep live destinations scoped to one application instance."""

    def __init__(self) -> None:
        self._connections: dict[str, Delivery] = {}

    @contextmanager
    def register(self, websocket_id: str, deliver: Delivery) -> Iterator[None]:
        """Register a connection for the lifetime of its handler."""
        if websocket_id in self._connections:
            raise ValueError(f"Connection {websocket_id!r} is already registered.")

        self._connections[websocket_id] = deliver
        try:
            yield
        finally:
            del self._connections[websocket_id]

    async def send(self, websocket_id: str, payload: WebSocketEventPayload) -> None:
        """Ignore recipients that disappeared after resolution."""
        deliver = self._connections.get(websocket_id)
        if deliver is None:
            return

        try:
            await deliver(payload)
        except (WebSocketDisconnect, OSError):
            return
