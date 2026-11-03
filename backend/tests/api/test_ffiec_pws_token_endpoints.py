import httpx
from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
from us_stock_quant.infrastructure.settings import ProviderSettings


class MemoryTokens:
    def __init__(self) -> None:
        self.value: str | None = None

    def get(self) -> str | None:
        return self.value

    def put(self, token: str) -> None:
        self.value = token

    def delete(self) -> None:
        self.value = None


def test_local_ffiec_token_save_masks_value_and_can_be_removed(client: TestClient) -> None:
    store = MemoryTokens()
    service = client.app.state.container.provider_configuration
    service.ffiec_tokens = store

    saved = client.put("/api/v1/ffiec-pws/token", json={"token": "private-token-1234"})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"present": True, "suffix": "1234", "core_restarted": False}
    assert store.get() == "private-token-1234"
    assert "private-token-1234" not in saved.text
    provider = client.get("/api/v1/provider-configurations/ffiec_pws").json()
    assert provider["secret_present"] == {"token": True}
    assert "private-token-1234" not in str(provider)

    deleted = client.delete("/api/v1/ffiec-pws/token")
    assert deleted.status_code == 200
    assert store.get() is None
    assert client.get("/api/v1/provider-configurations/ffiec_pws").json()["secret_present"] == {
        "token": False
    }


def test_ffiec_token_endpoint_rejects_remote_origin_and_invalid_value(client: TestClient) -> None:
    service = client.app.state.container.provider_configuration
    service.ffiec_tokens = MemoryTokens()

    remote = client.put(
        "/api/v1/ffiec-pws/token",
        headers={"Origin": "https://untrusted.example"},
        json={"token": "private-token-1234"},
    )
    invalid = client.put("/api/v1/ffiec-pws/token", json={"token": "bad"})

    assert remote.status_code == 403
    assert invalid.status_code == 422
    assert "private-token-1234" not in remote.text


def test_saved_ffiec_token_flows_through_configuration_and_capability_probe(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = MemoryTokens()
    app = create_app(
        runtime_path=tmp_path / "runtime",
        provider_settings=ProviderSettings(),
        ffiec_token_store=store,
    )

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("RetrieveReportingPeriods"):
            return httpx.Response(200, json=["06/30/2025"])
        return httpx.Response(200, json=[{"ID_RSSD": 723158, "DateTime": "7/1/2025"}])

    app.state.container.provider_configuration.tester.transport = httpx.MockTransport(respond)
    client = TestClient(app)
    saved = client.put("/api/v1/ffiec-pws/token", json={"token": "private-token-1234"})
    assert saved.status_code == 200
    updated = client.put(
        "/api/v1/provider-configurations/ffiec_pws",
        json={
            "enabled": True,
            "non_secret": {"username": "private-user"},
            "secret_suffix": {"token": "1234"},
        },
    )
    tested = client.post("/api/v1/provider-configurations/ffiec_pws/test")

    assert updated.status_code == 200, updated.text
    assert updated.json()["secret_present"] == {"token": True}
    assert tested.status_code == 200, tested.text
    assert tested.json()["state"] == "healthy"
    assert tested.json()["capabilities"] == {
        "reporting_periods": "available",
        "submission_times": "available",
    }
    assert "private-token-1234" not in tested.text
