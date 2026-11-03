import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
from us_stock_quant.application.run_manager import RunManager
from us_stock_quant.domain.errors import DomainError
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.provider_errors import ProviderError


def test_long_write_returns_pollable_idempotent_run(client: TestClient) -> None:
    first = client.post("/api/v1/screenings", json={"mode": "demo"})
    second = client.post("/api/v1/screenings", json={"mode": "demo"})

    assert first.status_code == second.status_code == 202
    first_run = client.get(f"/api/v1/runs/{first.json()['run_id']}").json()
    second_run = client.get(f"/api/v1/runs/{second.json()['run_id']}").json()
    assert first_run["state"] == second_run["state"] == "succeeded"
    assert first_run["result_id"] == second_run["result_id"]


def test_generic_run_catch_all_never_persists_exception_text(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "runs.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)

    def fail() -> str:
        raise RuntimeError("authorization=super-secret-value")

    try:
        with caplog.at_level(logging.ERROR, logger="us_stock_quant.application.run_manager"):
            run_id = runs.submit("safe_failure", fail)
        result = runs.get(run_id)
        assert result is not None
        assert result["error"] == {
            "code": "run_failed",
            "message": "The background operation failed.",
            "details": {},
            "retryable": False,
        }
        assert "background run failed: kind=safe_failure" in caplog.text
        assert "exception_type=RuntimeError" in caplog.text
        assert "origin=test_async_runs.py" in caplog.text
        assert "super-secret-value" not in caplog.text
    finally:
        runs.shutdown()
        database.engine.dispose()


def test_provider_run_failure_preserves_safe_source_and_retry_contract(tmp_path) -> None:
    database = Database.from_path(tmp_path / "provider-runs.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)

    def fail() -> str:
        raise ProviderError(
            "upstream response may contain credentials",
            category="network",
            retryable=True,
            provider="sec_edgar",
            dataset="company_facts",
        )

    try:
        result = runs.get(runs.submit("data_refresh", fail))
        assert result is not None
        assert result["error"] == {
            "code": "formal_provider_network_unavailable",
            "message": "The formal data provider could not be reached.",
            "details": {
                "category": "network",
                "provider": "sec_edgar",
                "dataset": "company_facts",
            },
            "retryable": True,
        }
    finally:
        runs.shutdown()
        database.engine.dispose()


@pytest.mark.parametrize(
    ("provider_code", "retryable", "category", "run_code", "message"),
    [
        (
            "evidence_authentication_failed",
            False,
            "authentication",
            "formal_provider_authentication_failed",
            "The formal data provider credentials were rejected.",
        ),
        (
            "evidence_entitlement_unavailable",
            False,
            "entitlement",
            "formal_provider_entitlement_unavailable",
            "The formal data provider entitlement is unavailable.",
        ),
        (
            "evidence_rate_limited",
            True,
            "rate_limited",
            "formal_provider_rate_limited",
            "The formal data provider rate limit was reached.",
        ),
        (
            "evidence_provider_unavailable",
            True,
            "network",
            "formal_provider_network_unavailable",
            "The formal data provider could not be reached.",
        ),
        (
            "evidence_invalid_response",
            False,
            "schema_changed",
            "formal_provider_schema_changed",
            "The formal data provider response could not be validated.",
        ),
    ],
)
def test_market_evidence_run_failure_preserves_safe_provider_reason(
    tmp_path,
    provider_code: str,
    retryable: bool,
    category: str,
    run_code: str,
    message: str,
) -> None:
    database = Database.from_path(tmp_path / "market-evidence-runs.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)

    def fail() -> str:
        raise EvidenceProviderError(
            provider_code,
            retryable,
            provider="massive_corporate_actions",
            dataset="us_equity_corporate_actions",
        )

    try:
        result = runs.get(runs.submit("data_refresh", fail))
        assert result is not None
        assert result["error"] == {
            "code": run_code,
            "message": message,
            "details": {
                "category": category,
                "provider": "massive_corporate_actions",
                "dataset": "us_equity_corporate_actions",
            },
            "retryable": retryable,
        }
    finally:
        runs.shutdown()
        database.engine.dispose()


def test_point_in_time_failure_has_a_distinct_safe_run_error(tmp_path) -> None:
    database = Database.from_path(tmp_path / "point-in-time-runs.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)

    def fail() -> str:
        raise ProviderError(
            "raw coverage details stay private",
            category="point_in_time_incomplete",
            retryable=False,
            provider="wikimedia_sp500",
            dataset="historical_membership",
        )

    try:
        result = runs.get(runs.submit("data_refresh", fail))
        assert result is not None
        assert result["error"] == {
            "code": "formal_point_in_time_evidence_incomplete",
            "message": "The point-in-time evidence is incomplete.",
            "details": {
                "category": "point_in_time_incomplete",
                "provider": "wikimedia_sp500",
                "dataset": "historical_membership",
            },
            "retryable": False,
        }
    finally:
        runs.shutdown()
        database.engine.dispose()


def test_successful_run_may_truthfully_have_no_result_id(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "no-result-runs.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)

    try:
        result = runs.get(runs.submit("month_end_signal_check", lambda: None))
        assert result is not None
        assert result["state"] == "succeeded"
        assert result["result_id"] is None
        assert result["error"] is None
    finally:
        runs.shutdown()
        database.engine.dispose()


def test_domain_run_preserves_an_explicit_safe_retryable_contract(tmp_path) -> None:  # type: ignore[no-untyped-def]
    class RetryableFailure(DomainError):
        code = "safe_retryable_failure"
        retryable = True

    database = Database.from_path(tmp_path / "retryable-runs.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)

    def fail() -> str:
        raise RetryableFailure("请稍后重试", details={"category": "temporary"})

    try:
        result = runs.get(runs.submit("safe_failure", fail))
        assert result is not None
        assert result["error"] == {
            "code": "safe_retryable_failure",
            "message": "请稍后重试",
            "details": {"category": "temporary"},
            "retryable": True,
        }
    finally:
        runs.shutdown()
        database.engine.dispose()


def test_run_request_context_survives_a_new_manager_instance(tmp_path) -> None:
    database = Database.from_path(tmp_path / "request-runs.sqlite3")
    database.initialize()
    first = RunManager(database, inline=True)

    try:
        run_id = first.submit(
            "ai_single_stock",
            lambda: "ai-" + "1" * 32,
            request={
                "ticker": "AMZN",
                "analysis_date": "2026-08-11",
                "depth": 2,
                "analysts": ["market", "news"],
            },
        )
        first.shutdown()
        second = RunManager(database, inline=True)
        items, cursor = second.list(kind="ai_single_stock")

        assert cursor is None
        assert items[0]["id"] == run_id
        assert items[0]["request"] == {
            "ticker": "AMZN",
            "analysis_date": "2026-08-11",
            "depth": 2,
            "analysts": ["market", "news"],
        }
    finally:
        first.shutdown()
        if "second" in locals():
            second.shutdown()
        database.engine.dispose()


def test_lifespan_start_failure_still_stops_started_resources(monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    calls: list[str] = []

    class AsyncResource:
        def __init__(self, name: str, *, fail_start: bool = False) -> None:
            self.name = name
            self.fail_start = fail_start

        async def start(self) -> None:
            calls.append(f"{self.name}.start")
            if self.fail_start:
                raise RuntimeError("secret=startup-value")

        async def stop(self) -> None:
            calls.append(f"{self.name}.stop")

    fake = SimpleNamespace(
        recover_startup=lambda: calls.append("holding.recover"),
        data=SimpleNamespace(ensure_demo=lambda: calls.append("data.ensure_demo")),
        screenings=SimpleNamespace(create=lambda _mode: calls.append("screenings.create")),
        news=SimpleNamespace(refresh=lambda **_kwargs: calls.append("news.refresh")),
        monitoring=SimpleNamespace(refresh=lambda: calls.append("monitoring.refresh")),
        realtime_enabled=True,
        quote_hub=AsyncResource("quote"),
        news_scheduler=AsyncResource("news_scheduler", fail_start=True),
        data_bootstrap=None,
        operations=None,
        factor_lifecycle=None,
        desktop_onboarding=SimpleNamespace(repository=SimpleNamespace()),
        close=lambda: calls.append("container.close"),
    )
    monkeypatch.setattr(
        "us_stock_quant.api.app.Container.for_demo", classmethod(lambda cls, *args, **kwargs: fake)
    )
    app = create_app(runtime_path=tmp_path, auto_seed=True)

    with pytest.raises(RuntimeError, match="startup"):
        with TestClient(app):
            pass

    assert calls[-3:] == ["news_scheduler.stop", "quote.stop", "container.close"]


def test_lifespan_auto_seed_and_shutdown_order_is_exact(monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    calls: list[str] = []

    class AsyncResource:
        def __init__(self, name: str) -> None:
            self.name = name

        async def start(self) -> None:
            calls.append(f"{self.name}.start")

        async def stop(self) -> None:
            calls.append(f"{self.name}.stop")

    fake = SimpleNamespace(
        recover_startup=lambda: calls.append("holding.recover"),
        data=SimpleNamespace(ensure_demo=lambda: calls.append("data.ensure_demo")),
        screenings=SimpleNamespace(create=lambda _mode: calls.append("screenings.create")),
        news=SimpleNamespace(refresh=lambda **_kwargs: calls.append("news.refresh")),
        monitoring=SimpleNamespace(refresh=lambda: calls.append("monitoring.refresh")),
        realtime_enabled=True,
        quote_hub=AsyncResource("quote"),
        news_scheduler=AsyncResource("news_scheduler"),
        data_bootstrap=None,
        operations=None,
        factor_lifecycle=None,
        desktop_onboarding=SimpleNamespace(repository=SimpleNamespace()),
        close=lambda: calls.append("container.close"),
    )
    monkeypatch.setattr(
        "us_stock_quant.api.app.Container.for_demo", classmethod(lambda cls, *args, **kwargs: fake)
    )

    with TestClient(create_app(runtime_path=tmp_path, auto_seed=True)):
        pass

    assert calls == [
        "holding.recover",
        "data.ensure_demo",
        "screenings.create",
        "news.refresh",
        "monitoring.refresh",
        "quote.start",
        "news_scheduler.start",
        "news_scheduler.stop",
        "quote.stop",
        "container.close",
    ]
