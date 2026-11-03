from __future__ import annotations

import hmac
import json
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs

from pydantic import SecretStr

AsgiReceive = Callable[[], Awaitable[dict[str, object]]]
AsgiSend = Callable[[dict[str, object]], Awaitable[None]]
AsgiApp = Callable[[dict[str, object], AsgiReceive, AsgiSend], Awaitable[None]]


class DesktopSessionAuthMiddleware:
    """Authenticate every desktop HTTP and WebSocket request at the ASGI edge."""

    def __init__(self, app: AsgiApp, *, token: SecretStr) -> None:
        self._app = app
        self._token = token

    async def __call__(
        self,
        scope: dict[str, object],
        receive: AsgiReceive,
        send: AsgiSend,
    ) -> None:
        scope_type = scope.get("type")
        if scope_type == "http":
            if not self._valid_http(scope):
                await self._reject_http(send, status=401, code="invalid_desktop_session")
                return
            messages, body = await self._read_http_body(receive)
            if self._requests_demo(scope, body):
                await self._reject_http(send, status=403, code="desktop_live_only")
                return
            receive = self._replay_http_body(messages, receive)
        elif scope_type == "websocket":
            if not self._valid_websocket(scope):
                await send({"type": "websocket.close", "code": 4401, "reason": "unauthorized"})
                return
        await self._app(scope, receive, send)

    def _valid_http(self, scope: dict[str, object]) -> bool:
        received = self._header(scope, b"x-northstar-session")
        return received is not None and hmac.compare_digest(
            received,
            self._token.get_secret_value(),
        )

    def _valid_websocket(self, scope: dict[str, object]) -> bool:
        protocols = self._header(scope, b"sec-websocket-protocol")
        if protocols is None:
            return False
        items = {item.strip() for item in protocols.split(",")}
        expected = f"northstar.session.{self._token.get_secret_value()}"
        return "northstar.v1" in items and any(
            hmac.compare_digest(item, expected) for item in items
        )

    @staticmethod
    def _header(scope: dict[str, object], name: bytes) -> str | None:
        headers = scope.get("headers")
        if not isinstance(headers, list):
            return None
        for raw_name, raw_value in headers:
            if raw_name.lower() == name:
                return raw_value.decode("latin-1")
        return None

    @classmethod
    def _requests_demo(cls, scope: dict[str, object], body: bytes) -> bool:
        raw_query = scope.get("query_string", b"")
        if isinstance(raw_query, bytes):
            query = parse_qs(raw_query.decode("latin-1"), keep_blank_values=True)
            if any(value.casefold() == "demo" for value in query.get("mode", ())):
                return True
            if any(value.casefold() == "demo" for value in query.get("providers", ())):
                return True
        if not body:
            return False
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False
        return cls._contains_demo_selector(payload)

    @classmethod
    def _contains_demo_selector(cls, value: object) -> bool:
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "mode" and isinstance(item, str) and item.casefold() == "demo":
                    return True
                if key == "providers" and isinstance(item, list):
                    if any(
                        isinstance(provider, str) and provider.casefold() == "demo"
                        for provider in item
                    ):
                        return True
                if cls._contains_demo_selector(item):
                    return True
        elif isinstance(value, list):
            return any(cls._contains_demo_selector(item) for item in value)
        return False

    @staticmethod
    async def _read_http_body(receive: AsgiReceive) -> tuple[list[dict[str, object]], bytes]:
        messages: list[dict[str, object]] = []
        chunks: list[bytes] = []
        while True:
            message = await receive()
            messages.append(message)
            if message.get("type") != "http.request":
                break
            chunk = message.get("body", b"")
            if isinstance(chunk, bytes):
                chunks.append(chunk)
            if not message.get("more_body", False):
                break
        return messages, b"".join(chunks)

    @staticmethod
    def _replay_http_body(messages: list[dict[str, object]], receive: AsgiReceive) -> AsgiReceive:
        remaining = iter(messages)

        async def replay() -> dict[str, object]:
            try:
                return next(remaining)
            except StopIteration:
                return await receive()

        return replay

    @staticmethod
    async def _reject_http(send: AsgiSend, *, status: int, code: str) -> None:
        body = json.dumps(
            {"error": {"code": code, "retryable": False}},
            separators=(",", ":"),
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
