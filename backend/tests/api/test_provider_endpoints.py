from datetime import UTC, datetime

from fastapi.testclient import TestClient

from us_stock_quant.domain.data_authority import DataUsageGrant


def test_data_authority_status_is_available_on_a_fresh_runtime(client: TestClient) -> None:
    response = client.get("/api/v1/providers/data-authority/status")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["state"] in {"license_missing", "reauthorization_required"}
    assert payload["active_snapshot_id"] is None
    assert len(payload["sources"]) == 8
    assert {item["provider"] for item in payload["sources"]} == {
        "alpaca_sip",
        "massive_bars",
        "alpaca_corporate_actions",
        "massive_corporate_actions",
        "nasdaq_trader",
        "sec_edgar",
        "wikimedia_sp500",
        "us_treasury",
    }
    assert all(item["state"] == "blocked" for item in payload["sources"])
    assert "secret" not in response.text.lower()


def test_original_filing_authority_is_listed_without_becoming_a_required_source(
    client: TestClient,
) -> None:
    requirements = client.get("/api/v1/providers/data-authority/requirements")
    status = client.get("/api/v1/providers/data-authority/status")

    assert requirements.status_code == 200, requirements.text
    assert status.status_code == 200, status.text
    items = requirements.json()["items"]
    assert len(items) == 10
    original = next(item for item in items if item["requirement_id"] == "sec_edgar/original_filing")
    fdic = next(
        item for item in items if item["requirement_id"] == "fdic_bankfind/bank_call_reports"
    )
    assert original["required"] is False
    assert original["confirmed_until"] is None
    assert fdic["required"] is False
    assert fdic["confirmed_until"] is None
    assert ("sec_edgar", "original_filing") not in {
        (source["provider"], source["dataset"]) for source in status.json()["sources"]
    }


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


def test_data_authority_status_endpoint_works_before_the_first_snapshot(
    client: TestClient,
    monkeypatch,
) -> None:
    payload = {
        "state": "license_missing",
        "active_snapshot_id": None,
        "as_of": None,
        "latest_session": None,
        "snapshot_age_seconds": None,
        "progress": {"completed": 0, "total": 4, "next_retry_at": None},
        "blockers": [
            {
                "code": "license_missing",
                "provider": "twelve_data_bars",
                "dataset": "us_equity_daily_bars",
                "ticker": None,
            }
        ],
        "sources": [
            {
                "provider": "twelve_data_bars",
                "dataset": "us_equity_daily_bars",
                "role": "secondary_bars",
                "state": "blocked",
                "latest_available_at": None,
            }
        ],
    }
    container = client.app.state.container
    monkeypatch.setattr(container.data_authorities, "status", lambda: payload, raising=False)

    response = client.get("/api/v1/providers/data-authority/status")

    assert response.status_code == 200, response.text
    assert response.json() == payload
    assert "secret" not in response.text.lower()


def test_data_usage_grant_requires_explicit_attestation_and_returns_no_secret(
    client: TestClient,
    monkeypatch,
) -> None:
    expected = DataUsageGrant.create(
        provider="alpaca_sip",
        dataset="us_equity_daily_bars",
        license_attestation_id="a" * 64,
        permissions=("historical_backtest", "live_decision", "raw_storage"),
        expires_at=datetime(2027, 8, 27, tzinfo=UTC),
    )

    class UsageAuthorityStub:
        def register(self, **kwargs: object) -> DataUsageGrant:
            assert kwargs == {
                "provider": "alpaca_sip",
                "dataset": "us_equity_daily_bars",
                "license_attestation_id": "a" * 64,
                "permissions": (
                    "historical_backtest",
                    "live_decision",
                    "raw_storage",
                ),
            }
            return expected

    monkeypatch.setattr(client.app.state.container, "usage_authority", UsageAuthorityStub())

    response = client.post(
        "/api/v1/providers/data-authority/grants",
        json={
            "provider": "alpaca_sip",
            "dataset": "us_equity_daily_bars",
            "license_attestation_id": "a" * 64,
            "permissions": ["live_decision", "historical_backtest", "raw_storage"],
        },
    )

    assert response.status_code == 201, response.text
    assert response.json() == {
        "provider": "alpaca_sip",
        "dataset": "us_equity_daily_bars",
        "license_attestation_id": "a" * 64,
        "permissions": ["historical_backtest", "live_decision", "raw_storage"],
        "expires_at": "2027-08-27T00:00:00Z",
        "checksum": expected.checksum,
    }
    assert "secret" not in response.text.lower()


def test_data_authority_requirements_and_refresh_return_only_safe_metadata(
    client: TestClient,
    monkeypatch,
) -> None:
    item = {
        "requirement_id": "massive_bars/us_equity_daily_bars",
        "provider": "massive_bars",
        "dataset": "us_equity_daily_bars",
        "terms_url": "https://massive.com/terms/market_data_terms.pdf",
        "permissions": [
            "live_decision",
            "historical_backtest",
            "raw_storage",
            "derived_storage",
        ],
        "required": True,
        "document_checksum": "a" * 64,
        "captured_at": datetime(2026, 8, 28, 12, tzinfo=UTC),
        "confirmed_until": None,
    }

    class OnboardingStub:
        def status(self):  # type: ignore[no-untyped-def]
            return (item,)

        def refresh_terms(self, requirement_ids):  # type: ignore[no-untyped-def]
            assert requirement_ids == (item["requirement_id"],)
            return (item,)

    monkeypatch.setattr(
        client.app.state.container,
        "data_authority_onboarding",
        OnboardingStub(),
    )

    listed = client.get("/api/v1/providers/data-authority/requirements")
    refreshed = client.post(
        "/api/v1/providers/data-authority/requirements/refresh",
        json={"requirement_ids": [item["requirement_id"]]},
    )

    assert listed.status_code == 200, listed.text
    assert refreshed.status_code == 200, refreshed.text
    assert (
        listed.json()
        == refreshed.json()
        == {"items": [{**item, "captured_at": "2026-08-28T12:00:00Z"}]}
    )
    assert "official terms" not in listed.text.lower()
    assert "secret" not in listed.text.lower()


def test_data_authority_confirmation_maps_capture_conflicts_and_rejects_false(
    client: TestClient,
    monkeypatch,
) -> None:
    from us_stock_quant.application.data_authority_onboarding import (
        TermsCaptureRequiredError,
        TermsDocumentChangedError,
    )

    class OnboardingStub:
        error: Exception = TermsCaptureRequiredError("captured terms required")

        def confirm(self, **_kwargs):  # type: ignore[no-untyped-def]
            raise self.error

    stub = OnboardingStub()
    monkeypatch.setattr(client.app.state.container, "data_authority_onboarding", stub)
    payload = {
        "requirement_id": "massive_bars/us_equity_daily_bars",
        "document_checksum": "a" * 64,
        "expires_at": "2027-08-28T12:00:00Z",
        "confirmed": True,
    }

    missing = client.post("/api/v1/providers/data-authority/confirmations", json=payload)
    stub.error = TermsDocumentChangedError("captured terms changed")
    changed = client.post("/api/v1/providers/data-authority/confirmations", json=payload)
    denied = client.post(
        "/api/v1/providers/data-authority/confirmations",
        json={**payload, "confirmed": False},
    )

    assert missing.status_code == 409
    assert missing.json()["error"]["code"] == "terms_capture_required"
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "terms_document_changed"
    assert denied.status_code == 422
