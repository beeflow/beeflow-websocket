"""FastAPI adapter namespace for Beeflow WebSocket communication."""

from beeflow_websocket.fastapi.config import configure_beeflow_websocket
from beeflow_websocket.fastapi.emitters import (
    EventEmitterProtocol,
    FastAPIWebSocketEventEmitter,
    TransportEventEmitter,
    WebSocketTransportProtocol,
)
from beeflow_websocket.fastapi.endpoint import BeeflowWebSocketEndpoint, EmitterFactory, handle_beeflow_websocket
from beeflow_websocket.fastapi.transport import InMemoryWebSocketTransport

__all__ = [
    "BeeflowWebSocketEndpoint",
    "EmitterFactory",
    "EventEmitterProtocol",
    "FastAPIWebSocketEventEmitter",
    "InMemoryWebSocketTransport",
    "TransportEventEmitter",
    "WebSocketTransportProtocol",
    "configure_beeflow_websocket",
    "handle_beeflow_websocket",
]
