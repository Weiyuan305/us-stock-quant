from __future__ import annotations

import hmac
import json
from collections.abc import Awaitable, Callable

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
                await self._reject_http(send)
                return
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

    @staticmethod
    async def _reject_http(send: AsgiSend) -> None:
        body = json.dumps(
            {"error": {"code": "invalid_desktop_session", "retryable": False}},
            separators=(",", ":"),
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
