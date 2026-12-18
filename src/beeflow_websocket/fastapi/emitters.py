"""FastAPI WebSocket event emitters for Beeflow WebSocket communication."""

from collections.abc import Callable
from typing import Protocol
from uuid import UUID

from anyio import create_task_group
from fastapi import WebSocket

from beeflow_websocket.core.event_registry import EventPluginProtocol
from beeflow_websocket.core.payloads import WebSocketEventPayload
from beeflow_websocket.core.recipient_registry import RecipientMapDoesNotExist, RecipientRegistryMeta
from beeflow_websocket.fastapi.transport import Delivery

MessageIdFactory = Callable[[], UUID]
SequenceProvider = Callable[[], int]


class EventEmitterProtocol(Protocol):
    async def emit(self, event: EventPluginProtocol) -> None: ...


class WebSocketTransportProtocol(Protocol):
    """Deliver an event to its destination, assigning metadata at the destination."""

    async def send(self, websocket_id: str, payload: WebSocketEventPayload) -> None: ...


async def resolve_recipients(payload: WebSocketEventPayload) -> tuple[str, ...]:
    recipient_class = RecipientRegistryMeta.REGISTRY.get(payload.recipient)
    if recipient_class is None:
        raise RecipientMapDoesNotExist

    return await recipient_class().resolve(payload.recipient_id)


class TransportEventEmitter:
    """Resolve an event once and route it to each distinct connection."""

    def __init__(self, transport: WebSocketTransportProtocol) -> None:
        self.transport = transport

    async def emit(self, event: EventPluginProtocol) -> None:
        payload = await event.emit()
        targets = dict.fromkeys(await resolve_recipients(payload))
        if not targets:
            return

        if len(targets) == 1:
            await self.transport.send(next(iter(targets)), payload)
            return

        async with create_task_group() as tasks:
            for websocket_id in targets:
                tasks.start_soon(self.transport.send, websocket_id, payload)


class FastAPIWebSocketEventEmitter:
    """Emit registered events through the current FastAPI WebSocket connection."""

    def __init__(
        self,
        websocket: WebSocket,
        websocket_id: str,
        message_id_factory: MessageIdFactory,
        sequence_provider: SequenceProvider,
        *,
        deliver: Delivery | None = None,
    ) -> None:
        """Store the WebSocket connection used to publish event payloads."""
        self.websocket = websocket
        self.websocket_id = websocket_id
        self.message_id_factory = message_id_factory
        self.sequence_provider = sequence_provider
        self._deliver = deliver if deliver is not None else self._send_direct

    async def emit(self, event: EventPluginProtocol) -> None:
        """Serialise and send an event payload when it targets the current WebSocket."""
        payload = await event.emit()
        if self.websocket_id in await resolve_recipients(payload):
            await self._deliver(payload)

    async def _send_direct(self, payload: WebSocketEventPayload) -> None:
        """Support standalone emitters without an endpoint."""
        message = payload.with_dispatch_metadata(msg_id=self.message_id_factory(), seq=self.sequence_provider())
        await self.websocket.send_json(message.to_dict())
