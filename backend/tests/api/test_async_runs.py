from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
from us_stock_quant.application.run_manager import RunManager
from us_stock_quant.domain.errors import DomainError
from us_stock_quant.infrastructure.database import Database


def test_long_write_returns_pollable_idempotent_run(client: TestClient) -> None:
    first = client.post("/api/v1/screenings", json={"mode": "demo"})
    second = client.post("/api/v1/screenings", json={"mode": "demo"})

    assert first.status_code == second.status_code == 202
    first_run = client.get(f"/api/v1/runs/{first.json()['run_id']}").json()
    second_run = client.get(f"/api/v1/runs/{second.json()['run_id']}").json()
    assert first_run["state"] == second_run["state"] == "succeeded"
    assert first_run["result_id"] == second_run["result_id"]


def test_generic_run_catch_all_never_persists_exception_text(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "runs.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)

    def fail() -> str:
        raise RuntimeError("authorization=super-secret-value")

    try:
        run_id = runs.submit("safe_failure", fail)
        result = runs.get(run_id)
        assert result is not None
        assert result["error"] == {
            "code": "run_failed",
            "message": "The background operation failed.",
            "details": {},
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
