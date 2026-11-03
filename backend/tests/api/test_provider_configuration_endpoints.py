import json
from datetime import UTC, datetime

from fastapi.testclient import TestClient

NOW = datetime(2026, 8, 31, 12, tzinfo=UTC)


def test_provider_configuration_never_returns_secret_values(client: TestClient) -> None:
    response = client.get("/api/v1/provider-configurations")

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["items"]) == 16
    ffiec = next(item for item in body["items"] if item["provider_id"] == "ffiec_pws")
    assert ffiec["credential_fields"] == [
        {"field": "username", "label": "PWS 用户名", "secret": False, "required": True},
        {"field": "token", "label": "REST 安全令牌", "secret": True, "required": True},
    ]
    assert body["items"][0]["registration_url"].startswith("https://")
    assert "api_key_value" not in json.dumps(body).lower()
    assert "password_value" not in json.dumps(body).lower()


def test_configuration_update_and_capability_test_use_strict_safe_contract(
    client: TestClient,
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    service = client.app.state.container.provider_configuration
    monkeypatch.setattr(
        service,
        "test",
        lambda provider_id: {
            "provider_id": provider_id,
            "state": "degraded",
            "capabilities": {
                "quotes": "available",
                "bars": "unavailable",
                "corporate_actions": "unknown",
                "company_news": "available",
            },
            "quota": None,
            "checked_at": NOW,
            "error": {
                "code": "entitlement_missing",
                "retryable": False,
                "retry_at": None,
            },
        },
    )

    updated = client.put(
        "/api/v1/provider-configurations/openai_compatible",
        json={
            "enabled": True,
            "non_secret": {
                "base_url": "https://api.openai.com/v1",
                "model": "gpt-5-mini",
            },
            "secret_suffix": {},
        },
    )
    tested = client.post("/api/v1/provider-configurations/alpaca/test")

    assert updated.status_code == 200, updated.text
    assert updated.json()["non_secret"]["model"] == "gpt-5-mini"
    assert tested.status_code == 200, tested.text
    assert tested.json()["capabilities"]["bars"] == "unavailable"
    assert tested.json()["capabilities"]["quotes"] == "available"


def test_provider_configuration_rejects_unknown_provider_and_secret_fields(
    client: TestClient,
) -> None:
    unknown = client.post("/api/v1/provider-configurations/not-real/test")
    secret = client.put(
        "/api/v1/provider-configurations/twelve_data",
        json={
            "enabled": True,
            "non_secret": {"api_key": "must-not-land"},
            "secret_suffix": {},
        },
    )

    assert unknown.status_code == 404
    assert secret.status_code == 422
    assert "must-not-land" not in secret.text
