from datetime import UTC, datetime

from fastapi.testclient import TestClient


def test_active_data_authority_endpoint_reads_only_persisted_status(
    client: TestClient,
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    payload = {
        "snapshot_id": "live-2026-08-26-0123456789",
        "authority_manifest_checksums": {
            "live_decision": "a" * 64,
            "historical_backtest": "b" * 64,
        },
        "formal_data_available": {
            "live_decision": True,
            "historical_backtest": True,
        },
        "as_of": datetime(2026, 8, 27, tzinfo=UTC),
        "sources": [
            "alpaca_sip/us_equity_daily_bars",
            "massive_bars/us_equity_daily_bars",
            "sec_edgar/company_facts",
            "sp500_reference/historical_membership",
        ],
        "exclusions": [{"ticker": "XYZ", "code": "secondary_close_missing"}],
    }
    container = client.app.state.container
    monkeypatch.setattr(container.data_authorities, "active_status", lambda: payload)

    response = client.get("/api/v1/providers/data-authority/active")

    assert response.status_code == 200
    assert (
        response.json()["authority_manifest_checksums"] == payload["authority_manifest_checksums"]
    )
    assert response.json()["formal_data_available"] == payload["formal_data_available"]
    assert response.json()["exclusions"] == payload["exclusions"]
    assert "secret" not in response.text.lower()
