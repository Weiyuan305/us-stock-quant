from pathlib import Path

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app


def test_desktop_http_requires_the_current_session_token(tmp_path: Path) -> None:
    token = "A" * 48
    app = create_app(runtime_path=tmp_path, desktop_session_token=token)

    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 401
        accepted = client.get(
            "/api/v1/health",
            headers={"X-Northstar-Session": token},
        )

    assert accepted.status_code == 200
    assert token not in accepted.text


def test_desktop_websocket_requires_token_subprotocol(tmp_path: Path) -> None:
    token = "C" * 48
    app = create_app(runtime_path=tmp_path, desktop_session_token=token)

    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect("/api/v1/quotes/stream"):
                pass
        assert rejected.value.code == 4401

        with client.websocket_connect(
            "/api/v1/quotes/stream",
            subprotocols=["northstar.v1", f"northstar.session.{token}"],
        ) as socket:
            first = socket.receive_json()

    assert first["type"] in {"snapshot", "heartbeat"}


def test_normal_web_app_preserves_existing_unauthenticated_behavior(tmp_path: Path) -> None:
    with TestClient(create_app(runtime_path=tmp_path)) as client:
        assert client.get("/api/v1/health").status_code == 200


def test_desktop_session_rejects_demo_mode_in_query_and_json_body(tmp_path: Path) -> None:
    token = "D" * 48
    headers = {"X-Northstar-Session": token}
    app = create_app(runtime_path=tmp_path, desktop_session_token=token)

    with TestClient(app) as client:
        query = client.get("/api/v1/data/status?mode=%64emo", headers=headers)
        body = client.post(
            "/api/v1/data/refresh",
            headers=headers,
            json={"mode": "demo"},
        )

    for response in (query, body):
        assert response.status_code == 403
        assert response.json() == {"error": {"code": "desktop_live_only", "retryable": False}}
