from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient


class _CapitalStub:
    def latest(self, strategy_version_id: str | None = None) -> dict[str, object]:
        assert strategy_version_id in {None, "strategy-v1"}
        return {
            "id": "capital-assessment-1",
            "strategy_version_id": "strategy-v1",
            "context_snapshot_id": "context-v1",
            "qlib_run_id": "qlib-v1",
            "policy_version": "capital-reference-v1",
            "state": "blocked",
            "ready": False,
            "inputs": {
                "policy_inputs": {
                    "qlib_incremental_rank_ic": None,
                    "qlib_seed_runs": 0,
                    "unresolved_warnings": [
                        "missing_authoritative_vwap",
                        "provider_license_unverified",
                    ],
                },
                "qlib": {
                    "status": "unavailable",
                    "reason_code": "authoritative_vwap_unavailable",
                },
                "deflated_sharpe": {"probability": None},
                "backtest_overfitting": {"probability": None},
                "execution_calibration": {
                    "status": "unavailable",
                    "sample_count": 0,
                    "rmse": None,
                },
                "regime_stress": {"status": "unavailable"},
                "shadow": {
                    "observations": 0,
                    "sessions": 0,
                    "tracking_error": None,
                },
                "data_licenses": {
                    "authority": "user-attested-private-research-license-v1",
                    "required_providers": ["market-data"],
                    "missing_providers": ["market-data"],
                    "attestation_ids": [],
                },
            },
            "gates": [
                {
                    "code": code,
                    "passed": code != "authoritative_data",
                    "actual": code != "authoritative_data",
                    "required": True,
                }
                for code in (
                    "live_only",
                    "historical_promotion",
                    "authoritative_data",
                    "qlib_baselines",
                    "qlib_incremental_rank_ic",
                    "qlib_seed_stability",
                    "deflated_sharpe",
                    "backtest_overfitting",
                    "execution_calibration",
                    "stress_tests",
                    "shadow_observations",
                    "shadow_duration",
                    "shadow_tracking_error",
                    "unresolved_warnings",
                )
            ],
            "checksum": "1" * 64,
            "created_at": datetime(2026, 8, 20, tzinfo=UTC),
        }

    def qlib_status(self, strategy_version_id: str | None = None) -> dict[str, object]:
        assert strategy_version_id in {None, "strategy-v1"}
        return {
            "installed": True,
            "required_for_capital_reference": True,
            "message": "Qlib validation is available.",
            "latest": None,
        }

    def validate_authority(self, strategy_version_id: str, context_snapshot_id: str) -> None:
        del strategy_version_id, context_snapshot_id
        raise ValueError("not bound")

    def record_data_license_attestation(self, **kwargs: object) -> dict[str, object]:
        assert kwargs["provider"] == "market-data"
        assert kwargs["private_research_permitted"] is True
        return {
            "id": "a" * 64,
            "provider": "market-data",
            "usage_scope": "private_research",
            "terms_url": "https://licenses.example/market-data",
            "document_checksum": "b" * 64,
            "private_research_permitted": True,
            "source": "user_attested",
            "checksum": "a" * 64,
            "expires_at": datetime(2027, 8, 20, tzinfo=UTC),
            "created_at": datetime(2026, 8, 20, tzinfo=UTC),
        }


def test_capital_readiness_is_strict_and_exposes_real_blockers(
    client: TestClient,
) -> None:
    client.app.state.container.capital_reference = _CapitalStub()

    response = client.get(
        "/api/v1/research/capital-readiness", params={"strategy_version_id": "strategy-v1"}
    )

    assert response.status_code == 200
    payload = response.json()["assessment"]
    assert payload["state"] == "blocked"
    assert payload["ready"] is False
    assert payload["metrics"]["qlib_reason"] == "authoritative_vwap_unavailable"
    assert payload["metrics"]["warnings"] == [
        "missing_authoritative_vwap",
        "provider_license_unverified",
    ]
    assert payload["metrics"]["missing_license_providers"] == ["market-data"]
    assert set(payload) == {
        "id",
        "strategy_version_id",
        "context_snapshot_id",
        "qlib_run_id",
        "policy_version",
        "state",
        "ready",
        "metrics",
        "gates",
        "checksum",
        "created_at",
    }


def test_capital_authority_rejects_unbound_or_demo_work(client: TestClient) -> None:
    client.app.state.container.capital_reference = _CapitalStub()

    response = client.post(
        "/api/v1/research/capital-readiness/qlib",
        json={"strategy_version_id": "strategy-v1", "context_snapshot_id": "context-v1"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_authority"


def test_capital_openapi_has_no_order_or_broker_mutation(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]

    assert "/api/v1/research/capital-readiness" in paths
    assert "/api/v1/research/capital-readiness/qlib" in paths
    assert "/api/v1/research/capital-readiness/assess" in paths
    assert "/api/v1/research/capital-readiness/execution-observations" in paths
    assert "/api/v1/research/capital-readiness/data-license-attestations" in paths
    assert all("order" not in path and "broker" not in path for path in paths)


def test_data_license_attestation_is_explicit_private_research_only(client: TestClient) -> None:
    client.app.state.container.capital_reference = _CapitalStub()

    response = client.post(
        "/api/v1/research/capital-readiness/data-license-attestations",
        json={
            "provider": "market-data",
            "terms_url": "https://licenses.example/market-data",
            "document_checksum": "b" * 64,
            "expires_at": "2027-08-20T00:00:00Z",
            "private_research_permitted": True,
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["usage_scope"] == "private_research"
    assert response.json()["source"] == "user_attested"
    hostile = client.post(
        "/api/v1/research/capital-readiness/data-license-attestations",
        json={
            "provider": "market-data",
            "terms_url": "https://licenses.example/market-data?api_key=secret",
            "document_checksum": "b" * 64,
            "expires_at": "2027-08-20T00:00:00Z",
            "private_research_permitted": True,
        },
    )
    assert hostile.status_code == 422
