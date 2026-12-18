from collections.abc import AsyncIterator
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import anyio
import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient

from beeflow_websocket.core.action_registry import ActionContext, ActionRegistryMeta
from beeflow_websocket.core.events.health import HealthEvent
from beeflow_websocket.core.payloads import WebSocketActionPayload, WebSocketEventPayload
from beeflow_websocket.core.recipient_registry import RecipientRegistryMeta
from beeflow_websocket.fastapi import (
    BeeflowWebSocketEndpoint,
    InMemoryWebSocketTransport,
    TransportEventEmitter,
    handle_beeflow_websocket,
)


class Pair(metaclass=RecipientRegistryMeta, name="test_pair"):
    async def resolve(self, recipient_id: str) -> tuple[str, ...]:
        return ("a", "b", "a")


class NotifyPair(metaclass=ActionRegistryMeta, name="notify_pair"):
    async def execute(self, message: WebSocketActionPayload, context: ActionContext) -> AsyncIterator[HealthEvent]:
        assert isinstance(context.user_id, UUID)
        yield HealthEvent(recipient="test_pair", recipient_id="pair", req_id=message.req_id)


def message(action: str) -> dict[str, object]:
    return {"msg_id": str(uuid4()), "req_id": str(uuid4()), "action": action, "payload": {}}


def test_broadcast_numbers_events_at_each_destination() -> None:
    app = FastAPI()
    transport = InMemoryWebSocketTransport()

    @app.websocket("/ws/{key}")
    async def connect(websocket: WebSocket, key: str) -> None:
        await websocket.accept()
        context = ActionContext(websocket_id=key, user_id=uuid4())
        endpoint = BeeflowWebSocketEndpoint(websocket, context=context, transport=transport)
        await endpoint.run()

    with TestClient(app) as client, client.websocket_connect("/ws/a") as a, client.websocket_connect("/ws/b") as b:
        a.send_json(message("health"))
        assert a.receive_json()["seq"] == 1

        request = message("notify_pair")
        a.send_json(request)
        first, second = a.receive_json(), b.receive_json()
        assert first["seq"] == 2
        assert second["seq"] == 1
        assert first["msg_id"] != second["msg_id"]
        assert first["req_id"] == second["req_id"] == request["req_id"]

        b.send_json(message("notify_pair"))
        assert a.receive_json()["seq"] == 3
        assert b.receive_json()["seq"] == 2

        b.send_json(message("missing"))
        assert "seq" not in b.receive_json()
        b.send_json(message("health"))
        assert b.receive_json()["seq"] == 3

    with TestClient(app) as client, client.websocket_connect("/ws/a") as a:
        a.send_json(message("notify_pair"))
        assert a.receive_json()["seq"] == 1


def test_transport_emits_without_inbound_action() -> None:
    deliveries: list[tuple[str, WebSocketEventPayload]] = []

    class Recorder:
        async def send(self, websocket_id: str, payload: WebSocketEventPayload) -> None:
            deliveries.append((websocket_id, payload))

    event = HealthEvent(recipient="test_pair", recipient_id="pair", req_id=uuid4())
    anyio.run(TransportEventEmitter(Recorder()).emit, event)
    assert sorted(key for key, _ in deliveries) == ["a", "b"]
    assert all(payload.seq is None and payload.msg_id is None for _, payload in deliveries)


def test_emitter_factory_can_handle_first_frame_authentication() -> None:
    app = FastAPI()
    user_id = uuid4()
    seen: list[ActionContext] = []

    def factory(endpoint: BeeflowWebSocketEndpoint) -> TransportEventEmitter:
        seen.append(endpoint.context)

        class Direct:
            async def send(self, websocket_id: str, payload: WebSocketEventPayload) -> None:
                await endpoint.send_event(payload)

        return TransportEventEmitter(Direct())

    @app.websocket("/ws")
    async def connect(websocket: WebSocket) -> None:
        await websocket.accept()
        assert await websocket.receive_text() == "auth"
        await handle_beeflow_websocket(websocket, user_id=user_id, websocket_id="a", emitter_factory=factory)

    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_text("auth")
        ws.send_json(message("health"))
        assert ws.receive_json()["seq"] == 1
    assert seen == [ActionContext(websocket_id="a", user_id=user_id)]


def test_duplicate_registration_never_replaces_the_original() -> None:
    transport = InMemoryWebSocketTransport()

    async def deliver(payload: WebSocketEventPayload) -> None:
        pytest.fail("unexpected delivery")

    with transport.register("a", deliver):
        with pytest.raises(ValueError, match="already registered"):
            with transport.register("a", deliver):
                pytest.fail("duplicate connection accepted")


def test_disconnected_recipient_does_not_cancel_delivery_to_others() -> None:
    transport = InMemoryWebSocketTransport()
    received = []

    async def closed(payload: WebSocketEventPayload) -> None:
        raise OSError("disconnected")

    async def record(payload: WebSocketEventPayload) -> None:
        await anyio.sleep(0)
        received.append(payload)

    event = HealthEvent(recipient="test_pair", recipient_id="pair", req_id=uuid4())
    with transport.register("a", closed), transport.register("b", record):
        anyio.run(TransportEventEmitter(transport).emit, event)

    anyio.run(TransportEventEmitter(transport).emit, event)
    assert len(received) == 1


def test_concurrent_senders_serialize_at_the_destination() -> None:
    app = FastAPI()
    transport = InMemoryWebSocketTransport()

    @app.websocket("/ws")
    async def connect(websocket: WebSocket) -> None:
        await handle_beeflow_websocket(websocket, user_id=1, websocket_id="a", transport=transport)

    async def broadcast() -> None:
        emitter = TransportEventEmitter(transport)
        async with anyio.create_task_group() as tasks:
            for _ in range(15):
                tasks.start_soon(emitter.emit, HealthEvent(recipient="websocket", recipient_id="a", req_id=uuid4()))

    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(message("health"))
        assert ws.receive_json()["seq"] == 1
        assert client.portal is not None
        client.portal.call(broadcast)
        responses = [ws.receive_json() for _ in range(15)]
        assert [data["seq"] for data in responses] == list(range(2, 17))
        assert len({data["msg_id"] for data in responses}) == 15


def test_default_endpoint_still_filters_other_connections() -> None:
    app = FastAPI()

    @app.websocket("/ws")
    async def connect(websocket: WebSocket) -> None:
        await handle_beeflow_websocket(websocket, user_id=uuid4(), websocket_id="outside")

    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(message("notify_pair"))
        ws.send_json(message("health"))
        reply = ws.receive_json()
        assert reply["recipient"] == "websocket"
        assert reply["seq"] == 1


def test_background_event_during_recipient_resolution_is_numbered_first(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()
    background = WebSocketEventPayload(event="notice", recipient="websocket", recipient_id="a", payload={})

    @app.websocket("/ws")
    async def connect(websocket: WebSocket) -> None:
        endpoint = BeeflowWebSocketEndpoint(websocket, user_id=uuid4(), websocket_id="a")

        async def resolve(self: Pair, recipient_id: str) -> tuple[str, ...]:
            with anyio.fail_after(2):
                await endpoint.send_event(background)
            return ("a",)

        monkeypatch.setattr(Pair, "resolve", resolve)
        await endpoint.run()

    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(message("notify_pair"))
        notice, reply = ws.receive_json(), ws.receive_json()
        assert (notice["event"], reply["event"]) == ("notice", "health")
        assert [notice["seq"], reply["seq"]] == [1, 2]


def test_default_reply_waits_for_in_flight_background_write() -> None:
    async def exercise() -> None:
        started = anyio.Event()
        release = anyio.Event()
        writes: list[str] = []

        async def send_json(data: dict[str, object]) -> None:
            writes.append(str(data["event"]))
            if data["event"] == "notice":
                started.set()
                await release.wait()

        websocket = WebSocket({"type": "websocket"}, AsyncMock(return_value={"type": "websocket.connect"}), AsyncMock())
        await websocket.accept()
        endpoint = BeeflowWebSocketEndpoint(websocket, user_id=1, websocket_id="a")
        background = WebSocketEventPayload(event="notice", recipient="websocket", recipient_id="a", payload={})

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(websocket, "send_json", send_json)
            with anyio.fail_after(2):
                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(endpoint.send_event, background)
                    await started.wait()
                    tasks.start_soon(endpoint.receive_json, message("health"))
                    await anyio.wait_all_tasks_blocked()
                    assert writes == ["notice"]
                    release.set()

        assert writes == ["notice", "health"]

    anyio.run(exercise)
