from __future__ import annotations

from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from us_stock_quant.application.strategy_promotion import PromotionError

NOW = datetime(2026, 8, 19, 12, tzinfo=UTC)
CHECKSUM = "a" * 64


def _safe_get(client: TestClient, path: str):  # type: ignore[no-untyped-def]
    transport = client._transport  # type: ignore[attr-defined]
    original = transport.raise_server_exceptions
    transport.raise_server_exceptions = False
    try:
        return client.get(path)
    finally:
        transport.raise_server_exceptions = original


def _evaluation() -> dict[str, object]:
    gates = [
        {
            "code": code,
            "state": "not_applicable" if code == "optional_source_coverage" else "passed",
            "actual": None if code == "optional_source_coverage" else 1.0,
            "threshold": None if code == "optional_source_coverage" else 0.0,
            "hard": code != "optional_source_coverage",
            "reason": f"{code.replace('_', ' ').capitalize()} was evaluated.",
        }
        for code in (
            "minimum_price_market_sessions",
            "minimum_sec_quarters",
            "minimum_news_sessions",
            "minimum_news_clusters",
            "minimum_median_coverage",
            "minimum_fold_coverage",
            "minimum_rank_ic_20d",
            "minimum_icir",
            "minimum_direction_hit_rate",
            "minimum_aligned_horizons",
            "maximum_reverse_rank_ic",
            "minimum_quintile_fold_ratio",
            "minimum_neutralized_rank_ic",
            "maximum_rank_correlation",
            "minimum_ablation_sharpe_gain",
            "minimum_deflated_sharpe_probability",
            "optional_source_coverage",
        )
    ]
    gates[6] = {
        "code": "minimum_rank_ic_20d",
        "state": "passed",
        "actual": 0.03,
        "threshold": 0.02,
        "hard": True,
        "reason": "Minimum rank ic 20d was evaluated.",
    }
    return {
        "id": "evaluation-1",
        "factor_version_id": "factor-1",
        "context_snapshot_id": "context-1",
        "data_manifest_checksum": CHECKSUM,
        "judge_policy_version": "factor-promotion-v1",
        "metrics": {
            "minimum_price_market_sessions": 1260,
            "minimum_sec_quarters": None,
            "minimum_news_sessions": None,
            "minimum_news_clusters": None,
            "minimum_median_coverage": 0.91,
            "minimum_fold_coverage": 0.82,
            "minimum_rank_ic_20d": 0.03,
            "minimum_icir": 0.4,
            "minimum_direction_hit_rate": 0.57,
            "minimum_aligned_horizons": 3,
            "maximum_reverse_rank_ic": 0.005,
            "minimum_quintile_fold_ratio": 0.8,
            "minimum_neutralized_rank_ic": 0.02,
            "maximum_rank_correlation": 0.4,
            "minimum_ablation_sharpe_gain": None,
            "minimum_deflated_sharpe_probability": 0.97,
            "optional_source_coverage": None,
        },
        "gates": gates,
        "verdict": "qualified",
        "checksum": CHECKSUM,
        "created_at": NOW,
    }


def _factor_summary() -> dict[str, object]:
    return {
        "id": "factor-1",
        "name": "price momentum",
        "family": "momentum",
        "source_dependencies": ["price_volume"],
        "expected_direction": 1,
        "primary_horizon": 20,
        "code_checksum": CHECKSUM,
        "parent_factor_version_id": None,
        "created_by_run_id": "research-run-1",
        "created_at": NOW,
        "latest_evaluation": _evaluation(),
    }


def _factor_detail() -> dict[str, object]:
    return {
        "version": _factor_summary(),
        "expression": {"operator": "column", "name": "momentum_20d"},
        "observation_policy": {
            "as_of": "session_close",
            "lag_sessions": 1,
            "missing": None,
        },
        "evaluations": [_evaluation()],
    }


def _gate(*, state: str = "passed") -> dict[str, object]:
    return {
        "code": "positive_holdout_sharpe",
        "state": state,
        "actual": 0.8 if state == "passed" else -0.1,
        "threshold": 0.0,
        "reason": "Final holdout net Sharpe must be positive.",
    }


def _strategy_gates(*, state: str = "passed") -> list[dict[str, object]]:
    codes = (
        "positive_holdout_sharpe",
        "sharpe_improvement",
        "net_return_improvement",
        "drawdown_tolerance",
        "walk_forward_majority",
        "cost_30bps_ir",
        "stress_50bps",
        "delay_resilience",
        "breakeven_cost",
        "adv_capacity",
        "portfolio_validity",
        "deflated_sharpe",
    )
    return [
        {
            **_gate(state=state if code == "positive_holdout_sharpe" else "passed"),
            "code": code,
        }
        for code in codes
    ]


def _strategy_summary(*, eligible: bool = True) -> dict[str, object]:
    return {
        "id": "strategy-1",
        "parent_version_id": "strategy-price-baseline-v2",
        "target_size": 15,
        "rebalance_rule": "weekly",
        "hard_risk_policy_id": "northstar-hard-risk-v1",
        "created_by_run_id": "research-run-1",
        "content_checksum": CHECKSUM,
        "created_at": NOW,
        "status": "candidate",
        "backtest_id": "backtest-1",
        "gates": _strategy_gates(state="passed" if eligible else "failed"),
        "required_warnings": [],
        "activation_eligible": eligible,
        "failure": None,
    }


def _strategy_detail(*, eligible: bool = True) -> dict[str, object]:
    summary = _strategy_summary(eligible=eligible)
    summary["gates"] = _strategy_gates(state="passed" if eligible else "failed")
    return {
        "version": summary,
        "factors": [
            {
                "factor_version_id": "factor-1",
                "weight": 1.0,
                "direction": 1,
                "transform": {"operator": "identity"},
                "missing_policy": {"missing": None},
            }
        ],
        "events": [],
        "scenarios": [
            {
                "code": code,
                "status": "completed",
                "reason_code": None,
                "full_checksum": CHECKSUM,
                "fold_checksums": [CHECKSUM] * 5,
                "holdout_checksum": CHECKSUM,
                "formal_full_checksum": CHECKSUM,
                "formal_fold_checksums": [CHECKSUM] * 5,
                "formal_holdout_checksum": CHECKSUM,
            }
            for code in ("base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session")
        ],
        "metrics": {
            "holdout_sharpe": 0.8,
            "holdout_sharpe_gain": 0.2,
            "holdout_net_return_gain": 0.04,
            "drawdown_degradation": 0.01,
            "better_fold_ratio": 0.8,
            "cost_30bps_ir": 0.2,
            "stress_holdout_return": 0.01,
            "delayed_excess_return": 0.02,
            "breakeven_cost_multiple": 2.4,
            "maximum_adv_participation": 0.02,
            "portfolio_valid": 1,
            "deflated_sharpe_probability": 0.97,
        },
    }


def _activation(*, state: str = "pending") -> dict[str, object]:
    return {
        "id": "activation-1",
        "mode": "live",
        "strategy_version_id": "strategy-1",
        "replaced_strategy_version_id": "strategy-price-baseline-v2",
        "request_event_id": "event-1",
        "approved_by": "local-user",
        "approved_at": NOW,
        "evidence_checksum": CHECKSUM,
        "effective_snapshot_id": None,
        "effective_signal_batch_id": None,
        "rollback_of_activation_id": None,
        "state": state,
        "warnings": [],
        "note": "reviewed",
        "idempotency_key": "request-1",
        "safe_error": None,
        "created_at": NOW,
        "activated_at": None,
    }


class _PromotionStub:
    def __init__(self) -> None:
        self.eligible = True

    def overview(self) -> dict[str, object]:
        return {
            "active_strategy": {
                "mode": "live",
                "strategy_version_id": "strategy-price-baseline-v2",
                "activation_event_id": "event-baseline",
                "activation_id": "activation-baseline",
                "rollback_eligible": False,
                "lock_version": 1,
                "updated_at": NOW,
            },
            "pending_activation": None,
            "factors": [_factor_summary()],
            "strategies": [_strategy_summary(eligible=self.eligible)],
        }

    def list_factors(self, limit: int, cursor: str | None):  # type: ignore[no-untyped-def]
        assert limit <= 50
        if cursor == "malformed":
            raise ValueError("secret-like malformed cursor should not escape")
        return ((_factor_detail(),), "next-factor" if cursor is None and limit == 1 else None)

    def factor_detail(self, factor_version_id: str):  # type: ignore[no-untyped-def]
        return None if factor_version_id == "missing" else _factor_detail()

    def list_factor_evaluations(self, factor_version_id: str, limit: int, cursor: str | None):  # type: ignore[no-untyped-def]
        if factor_version_id == "missing":
            return None
        return ((_evaluation(),), "next-evaluation" if limit == 1 and cursor is None else None)

    def list_strategies(self, limit: int, cursor: str | None):  # type: ignore[no-untyped-def]
        assert limit <= 50
        return ((_strategy_detail(eligible=self.eligible),), None)

    def strategy_detail(self, strategy_version_id: str):  # type: ignore[no-untyped-def]
        if strategy_version_id == "missing":
            raise KeyError(strategy_version_id)
        return _strategy_detail(eligible=self.eligible)

    def diff(self, strategy_version_id: str) -> dict[str, object]:
        if strategy_version_id == "missing":
            raise KeyError(strategy_version_id)
        return {
            "formal_strategy_version_id": "strategy-price-baseline-v2",
            "candidate_strategy_version_id": "strategy-1",
            "factor_changes": [
                {
                    "factor_version_id": "factor-1",
                    "formal_weight": 0.5,
                    "candidate_weight": 1.0,
                    "formal_direction": 1,
                    "candidate_direction": 1,
                }
            ],
            "target_size": {"formal": 20, "candidate": 15},
            "rebalance_rule": {"formal": "monthly", "candidate": "weekly"},
            "holdings": {"formal": [], "candidate": []},
            "cash": {"formal": 1_000_000.0, "candidate": 1_000_000.0},
            "turnover": {"formal": 0.0, "candidate": 0.0},
            "evidence_checksum": CHECKSUM,
        }

    def request_activation(self, strategy_version_id: str, **_request: object):  # type: ignore[no-untyped-def]
        assert strategy_version_id == "strategy-1"
        return SimpleNamespace(id="activation-1")

    def get_activation(self, activation_id: str):  # type: ignore[no-untyped-def]
        if activation_id == "missing":
            return None
        result = _activation(state="activated")
        result["activated_at"] = NOW
        result["effective_snapshot_id"] = "snapshot-1"
        result["effective_signal_batch_id"] = "batch-1"
        return result

    def request_rollback(self, activation_id: str, **_request: object):  # type: ignore[no-untyped-def]
        assert activation_id == "activation-1"
        return SimpleNamespace(id="rollback-1")


@pytest.fixture
def promotion_stub(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> _PromotionStub:
    stub = _PromotionStub()
    monkeypatch.setattr(client.app.state.container, "promotion", stub, raising=False)
    return stub


def test_strict_research_read_shapes_and_keyset_lists(
    client: TestClient, promotion_stub: _PromotionStub
) -> None:
    overview = client.get("/api/v1/research/overview")
    factors = client.get("/api/v1/research/factors?limit=1")
    factor = client.get("/api/v1/research/factors/factor-1")
    evaluations = client.get("/api/v1/research/factors/factor-1/evaluations?limit=1")
    strategies = client.get("/api/v1/research/strategy-versions")
    strategy = client.get("/api/v1/research/strategy-versions/strategy-1")
    difference = client.get("/api/v1/research/strategy-versions/strategy-1/diff")

    assert overview.status_code == 200
    assert set(overview.json()) == {
        "active_strategy",
        "pending_activation",
        "factors",
        "strategies",
    }
    assert factors.json()["next_cursor"] == "next-factor"
    assert factor.json()["version"]["latest_evaluation"]["verdict"] == "qualified"
    assert evaluations.json()["next_cursor"] == "next-evaluation"
    assert strategies.json()["items"][0]["activation_eligible"] is True
    assert strategy.json()["scenarios"][0]["code"] == "base_open"
    assert difference.json()["target_size"] == {"formal": 20, "candidate": 15}


@pytest.mark.parametrize("lifecycle_state", ["qualified_not_active", "blocked", "failed"])
def test_factor_evidence_endpoint_returns_verified_dual_benchmark_read_model(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    lifecycle_state: str,
) -> None:
    class Evidence:
        def read(self, factor_version_id: str):  # type: ignore[no-untyped-def]
            if factor_version_id == "missing":
                return None
            return SimpleNamespace(
                factor_version_id=factor_version_id,
                lifecycle_state=lifecycle_state,
                semantic_trial_count=4,
                first_hard_failure="cost_rejected",
                analytics={"rolling_metrics": [{"horizon": 20, "rank_ic": 0.03}]},
                equity=(
                    {
                        "session": date(2026, 8, 18),
                        "candidate": 1.01,
                        "SPY": 1.0,
                        "investable_equal_weight": 1.005,
                    },
                ),
                partitions=(
                    {
                        "partition": "final_holdout",
                        "start_session": date(2025, 8, 18),
                        "end_session": date(2026, 8, 18),
                        "metrics": {"net_return_gain": 0.01},
                        "checksum": CHECKSUM,
                    },
                ),
                benchmarks=("SPY", "investable_equal_weight"),
                strategy_version_id="strategy-1",
                backtest_id="backtest-1",
                backtest_trial_id="trial-1",
            )

    monkeypatch.setattr(client.app.state.container, "factor_evidence", Evidence(), raising=False)

    response = client.get("/api/v1/research/factors/factor-1/evidence")
    missing = client.get("/api/v1/research/factors/missing/evidence")

    assert response.status_code == 200
    assert response.json()["lifecycle_state"] == lifecycle_state
    assert response.json()["benchmarks"] == ["SPY", "investable_equal_weight"]
    assert response.json()["equity"][0]["candidate"] == 1.01
    assert response.json()["first_hard_failure"] == "cost_rejected"
    assert missing.status_code == 404


def test_real_persisted_candidate_serializes_through_the_public_endpoint(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.application.test_strategy_promotion import (
        _build_promotion_fixture,
        _QualifiedRunner,
    )

    service, _database, candidate_id, _clock, _result = _build_promotion_fixture(
        tmp_path, _QualifiedRunner()
    )
    monkeypatch.setattr(client.app.state.container, "promotion", service, raising=False)

    response = client.get(f"/api/v1/research/strategy-versions/{candidate_id}")

    assert response.status_code == 200
    payload = response.json()
    assert {item["code"] for item in payload["scenarios"]} == {
        "base_open",
        "cost_30",
        "cost_50",
        "next_vwap",
        "delay_one_session",
    }
    assert len(payload["version"]["gates"]) == 12
    assert payload["metrics"]["deflated_sharpe_probability"] == pytest.approx(1.0)


def test_openapi_contains_the_complete_promotion_surface(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]

    assert {
        "/api/v1/research/overview",
        "/api/v1/research/factors",
        "/api/v1/research/factors/{factor_version_id}",
        "/api/v1/research/factors/{factor_version_id}/evaluations",
        "/api/v1/research/strategy-versions",
        "/api/v1/research/strategy-versions/{strategy_version_id}",
        "/api/v1/research/strategy-versions/{strategy_version_id}/diff",
        "/api/v1/research/strategy-versions/{strategy_version_id}/activation-requests",
        "/api/v1/research/strategy-activations/{activation_id}/rollback-requests",
    }.issubset(paths)
    assert paths["/api/v1/research/strategy-versions/{strategy_version_id}/activation-requests"][
        "post"
    ]["responses"]["202"]


def test_legacy_factor_studies_remain_available_with_explicit_mode(
    client: TestClient, promotion_stub: _PromotionStub
) -> None:
    response = client.get("/api/v1/research/factors?mode=demo")

    assert response.status_code == 200
    assert isinstance(response.json()["items"], list)
    assert "next_cursor" not in response.json()


def test_unknown_ids_and_malformed_cursor_are_safe(
    client: TestClient, promotion_stub: _PromotionStub
) -> None:
    assert client.get("/api/v1/research/factors/missing").status_code == 404
    assert client.get("/api/v1/research/strategy-versions/missing").status_code == 404
    cursor = client.get("/api/v1/research/factors?cursor=malformed")

    assert cursor.status_code == 422
    assert cursor.json()["error"]["code"] == "validation_error"
    assert "secret-like" not in str(cursor.json())


def test_wrong_mode_extra_request_fields_and_risk_controls_are_rejected(
    client: TestClient, promotion_stub: _PromotionStub
) -> None:
    assert client.get("/api/v1/research/overview?mode=demo").status_code == 422
    body = {
        "warnings": [],
        "note": "reviewed",
        "idempotency_key": "request-1",
    }
    assert (
        client.post(
            "/api/v1/research/strategy-versions/strategy-1/activation-requests",
            json={**body, "judge_override": True},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/research/strategy-versions/strategy-1/activation-requests",
            json={**body, "hard_risk_policy_id": "unsafe"},
        ).status_code
        == 422
    )


def test_activation_and_rollback_submit_safe_background_runs(
    client: TestClient, promotion_stub: _PromotionStub
) -> None:
    activation = client.post(
        "/api/v1/research/strategy-versions/strategy-1/activation-requests",
        json={"warnings": [], "note": "reviewed", "idempotency_key": "request-1"},
    )
    rollback = client.post(
        "/api/v1/research/strategy-activations/activation-1/rollback-requests",
        json={"note": "restore prior strategy", "idempotency_key": "rollback-1"},
    )

    assert activation.status_code == 202
    assert rollback.status_code == 202
    activation_run = client.get(f"/api/v1/runs/{activation.json()['run_id']}").json()
    rollback_run = client.get(f"/api/v1/runs/{rollback.json()['run_id']}").json()
    assert activation_run["state"] == "succeeded"
    assert activation_run["result_id"] == "activation-1"
    assert rollback_run["state"] == "succeeded"
    assert rollback_run["result_id"] == "rollback-1"


def test_failed_gate_is_a_safe_fixed_error(
    client: TestClient, promotion_stub: _PromotionStub
) -> None:
    promotion_stub.eligible = False

    response = client.post(
        "/api/v1/research/strategy-versions/strategy-1/activation-requests",
        json={"warnings": [], "note": "reviewed", "idempotency_key": "request-1"},
    )

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "judge_gate_failed",
            "message": "The strategy has not passed every fixed promotion gate.",
            "details": {},
            "retryable": False,
        }
    }


def test_stale_activation_race_is_preserved_as_a_fixed_run_error(
    client: TestClient,
    promotion_stub: _PromotionStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def stale(*_args: object, **_kwargs: object) -> object:
        raise PromotionError("stale_evidence")

    monkeypatch.setattr(promotion_stub, "request_activation", stale)
    response = client.post(
        "/api/v1/research/strategy-versions/strategy-1/activation-requests",
        json={"warnings": [], "note": "reviewed", "idempotency_key": "request-1"},
    )

    assert response.status_code == 202
    run = client.get(f"/api/v1/runs/{response.json()['run_id']}").json()
    assert run["state"] == "failed"
    assert run["error"] == {
        "code": "stale_evidence",
        "message": "The promotion evidence is stale and must be refreshed.",
        "details": {},
        "retryable": True,
    }


def test_response_validation_rejects_nonfinite_and_nested_raw_payload(
    client: TestClient, promotion_stub: _PromotionStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    invalid = promotion_stub.overview()
    invalid_metric = deepcopy(invalid)
    invalid_metric["factors"][0]["latest_evaluation"]["metrics"][  # type: ignore[index]
        "minimum_rank_ic_20d"
    ] = float("nan")
    monkeypatch.setattr(promotion_stub, "overview", lambda: invalid_metric)
    response = _safe_get(client, "/api/v1/research/overview")
    assert response.status_code == 500
    assert "nan" not in response.text.lower()

    invalid_raw = deepcopy(invalid)
    invalid_raw["strategies"][0]["failure"] = {  # type: ignore[index]
        "code": "agent_failed",
        "retryable": False,
        "message": "safe",
        "raw_payload": {"api_key": "must-not-survive"},
    }
    monkeypatch.setattr(promotion_stub, "overview", lambda: invalid_raw)
    response = _safe_get(client, "/api/v1/research/overview")
    assert response.status_code == 500
    assert "must-not-survive" not in response.text

    invalid_expression = _factor_detail()
    invalid_expression["expression"] = {
        "operator": "column",
        "name": "momentum_20d",
        "raw_payload": {"api_key": "must-not-survive"},
    }
    monkeypatch.setattr(promotion_stub, "factor_detail", lambda _factor_id: invalid_expression)
    response = _safe_get(client, "/api/v1/research/factors/factor-1")
    assert response.status_code == 500
    assert "must-not-survive" not in response.text


def test_public_failure_requires_the_fixed_message_and_retryable_pair(
    client: TestClient, promotion_stub: _PromotionStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    invalid = promotion_stub.overview()
    invalid["strategies"][0]["failure"] = {  # type: ignore[index]
        "code": "agent_failed",
        "retryable": False,
        "message": "The research Agent stopped without a promotable result.",
    }
    monkeypatch.setattr(promotion_stub, "overview", lambda: invalid)

    response = _safe_get(client, "/api/v1/research/overview")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"


def test_unexpected_secret_like_exception_uses_generic_safe_envelope(
    client: TestClient, promotion_stub: _PromotionStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        promotion_stub,
        "overview",
        lambda: (_ for _ in ()).throw(RuntimeError("api_key=must-not-survive")),
    )

    response = _safe_get(client, "/api/v1/research/overview")

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_error",
            "message": "The local service could not complete the request.",
            "details": {},
            "retryable": False,
        }
    }
