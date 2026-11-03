from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

from us_stock_quant.application.operations import (
    DueOperation,
    LocalResearchOperationHandlers,
    OperationPhaseOutcome,
    OperationsOrchestrator,
    OperationsSchedule,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.operations import OperationFailure
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.operations_repository import OperationsRepository


def test_dst_weekend_and_after_close_target_exact_xnys_sessions() -> None:
    schedule = OperationsSchedule()

    assert schedule.due(datetime(2026, 3, 9, 13, 0, tzinfo=UTC))[0].target_session == date(
        2026, 3, 6
    )
    assert schedule.due(datetime(2026, 11, 2, 14, 0, tzinfo=UTC))[0].target_session == date(
        2026, 10, 30
    )
    assert schedule.due(datetime(2026, 11, 2, 22, 0, tzinfo=UTC))[0].target_session == date(
        2026, 11, 2
    )


def _orchestrator(path: Path, outcomes: dict[str, OperationPhaseOutcome] | None = None):
    database = Database.from_path(path)
    database.initialize()
    calls: list[str] = []
    configured = outcomes or {}

    def handler(phase: str):
        def run(_target: date, _input: str) -> OperationPhaseOutcome:
            calls.append(phase)
            return configured.get(
                phase,
                OperationPhaseOutcome.succeeded(canonical_checksum({"phase": phase})),
            )

        return run

    handlers = {phase: handler(phase) for phase in OperationsOrchestrator.PHASES}
    return (
        database,
        calls,
        OperationsOrchestrator(
            OperationsRepository(database),
            schedule=OperationsSchedule(),
            handlers=handlers,
            owner="runner-a",
            clock=lambda: datetime(2026, 8, 24, 22, tzinfo=UTC),
        ),
    )


def test_terminal_notification_is_fixed_and_failure_does_not_change_run(tmp_path: Path) -> None:
    database, _calls, orchestrator = _orchestrator(tmp_path / "notify.sqlite3")
    notifications: list[str] = []
    orchestrator.notifier = lambda value: notifications.append(value.code) or "notification_failed"
    try:
        result = orchestrator.run_due()
        assert result.status == "succeeded"
        assert notifications == ["refresh_succeeded"]
    finally:
        database.engine.dispose()


def test_shared_backup_failure_stops_catch_up_and_sends_one_notification(tmp_path):
    failure = OperationPhaseOutcome.failed(OperationFailure("backup_failed", True))
    database, calls, orchestrator = _orchestrator(
        tmp_path / "backup-retry.sqlite3", {"pre_backup": failure}
    )
    operations = tuple(
        DueOperation(date(2026, 8, day), "catch_up", canonical_checksum({"day": day}))
        for day in [20, 21, 24]
    )
    orchestrator.schedule = SimpleNamespace(due=lambda *_a, **_kw: operations)
    notifications = []
    orchestrator.notifier = lambda value: notifications.append(value.code)
    try:
        result = orchestrator.run_due()
        assert result.status == "failed"
        assert calls == ["schema_audit", "pre_backup"]
        assert notifications == ["backup_failed"]
    finally:
        database.engine.dispose()


def test_terminal_sip_notification_is_fixed(tmp_path: Path) -> None:
    partial = OperationPhaseOutcome.partial(
        OperationFailure("evidence_entitlement_unavailable", False)
    )
    database, _calls, orchestrator = _orchestrator(
        tmp_path / "notify-sip.sqlite3", {"evidence": partial}
    )
    notifications = []
    orchestrator.notifier = lambda value: notifications.append(value.code) or None
    try:
        assert orchestrator.run_due().status == "partial"
        assert notifications == ["sip_unavailable"]
    finally:
        database.engine.dispose()


def test_overlapping_runner_does_not_claim_refresh_succeeded(tmp_path):
    database, calls, orchestrator = _orchestrator(tmp_path / "overlap.sqlite3")
    notifications = []
    orchestrator.notifier = lambda value: notifications.append(value.code)
    now = orchestrator.clock()
    due = orchestrator.schedule.due(now)[0]
    try:
        reservation = orchestrator.repository.reserve(
            target_session=due.target_session,
            trigger_kind=due.trigger_kind,
            input_checksum=due.input_checksum,
            owner="other-runner",
            now=now,
            lease=orchestrator.lease,
        )
        assert reservation.acquired
        assert orchestrator.run_due().status == "running"
        assert calls == []
        assert notifications == []
    finally:
        database.engine.dispose()


def test_due_run_is_ordered_and_successful_retry_reuses_one_run(tmp_path: Path) -> None:
    database, calls, orchestrator = _orchestrator(tmp_path / "operations.sqlite3")
    try:
        first = orchestrator.run_due()
        retry = orchestrator.run_due()

        assert first.status == "succeeded"
        assert first.phases == OperationsOrchestrator.PHASES
        assert retry.id == first.id
        assert calls == list(OperationsOrchestrator.PHASES)
    finally:
        database.engine.dispose()

    database, calls, orchestrator = _orchestrator(tmp_path / "failed.sqlite3")
    orchestrator.handlers["live_publication"] = lambda _target, _input: (_ for _ in ()).throw(
        RuntimeError("provider secret-like raw failure")
    )
    try:
        result = orchestrator.run_due()
        assert result.status == "failed"
        assert calls == ["schema_audit", "pre_backup", "data_bootstrap"]
        assert result.safe_failure == OperationFailure("live_refresh_failed", True)
    finally:
        database.engine.dispose()


def test_optional_partial_continues_but_fatal_publication_skips_downstream(tmp_path: Path) -> None:
    partial = OperationPhaseOutcome.partial(OperationFailure("news_refresh_partial", True))
    database, calls, orchestrator = _orchestrator(tmp_path / "partial.sqlite3", {"news": partial})
    try:
        result = orchestrator.run_due()
        assert result.status == "partial"
        assert calls == list(OperationsOrchestrator.PHASES)
    finally:
        database.engine.dispose()


def test_optional_twelve_bootstrap_rate_limit_does_not_block_live_publication(
    tmp_path: Path,
) -> None:
    assert OperationsOrchestrator.PHASES.index("data_bootstrap") < (
        OperationsOrchestrator.PHASES.index("live_publication")
    )
    limited = OperationPhaseOutcome.partial(OperationFailure("rate_limited", True))
    database, calls, orchestrator = _orchestrator(
        tmp_path / "bootstrap-retry.sqlite3",
        {"data_bootstrap": limited},
    )
    notifications: list[str] = []
    orchestrator.notifier = lambda value: notifications.append(value.code) or None
    try:
        first = orchestrator.run_due()
        assert first.status == "partial"
        assert first.safe_failure == OperationFailure("rate_limited", True)
        assert calls == list(OperationsOrchestrator.PHASES)
        assert "live_publication" in calls
        assert notifications == []
    finally:
        database.engine.dispose()


def test_local_bootstrap_handler_persists_exact_safe_reason() -> None:
    retry = datetime(2026, 8, 28, 12, 5, tzinfo=UTC)

    class Bootstrap:
        def enqueue_scope(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
            return ()

        def run_once(self, *, limit: int):  # type: ignore[no-untyped-def]
            assert limit == 100
            return SimpleNamespace(
                completed=7,
                total=12,
                next_retry_at=retry,
                blocking_reasons=("rate_limited",),
                checksum="a" * 64,
            )

    class Universe:
        def symbols(self):  # type: ignore[no-untyped-def]
            return ({"ticker": "AAPL"},)

    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=SimpleNamespace(default=lambda _mode: None),
        holding_sync=None,
        news=None,
        data=None,
        market_evidence=None,
        corporate_actions=SimpleNamespace(
            refresh=lambda **_scope: SimpleNamespace(
                records=(SimpleNamespace(ticker="AAPL", action_type="split"),),
                provider_failures=(),
            )
        ),
        capital_reference=None,
        health=lambda: True,
        data_bootstrap=Bootstrap(),
        research_universe=Universe(),
    )

    outcome = handlers.bootstrap_data(date(2026, 8, 27), "input")

    assert outcome.status == "partial"
    assert outcome.failure == OperationFailure("rate_limited", True)
    assert outcome.output_checksum is not None


def test_optional_twelve_license_absence_does_not_degrade_daily_operations() -> None:
    class Bootstrap:
        def enqueue_scope(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
            return ()

        def run_once(self, *, limit: int):  # type: ignore[no-untyped-def]
            assert limit == 100
            return SimpleNamespace(
                completed=0,
                total=4,
                next_retry_at=None,
                blocking_reasons=("license_missing",),
                checksum="d" * 64,
            )

    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=SimpleNamespace(default=lambda _mode: None),
        holding_sync=None,
        news=None,
        data=None,
        market_evidence=None,
        corporate_actions=SimpleNamespace(
            refresh=lambda **_scope: SimpleNamespace(
                records=(SimpleNamespace(ticker="AAPL", action_type="split"),),
                provider_failures=(),
            )
        ),
        capital_reference=None,
        health=lambda: True,
        data_bootstrap=Bootstrap(),
        research_universe=SimpleNamespace(symbols=lambda: ({"ticker": "AAPL"},)),
    )

    outcome = handlers.bootstrap_data(date(2026, 8, 27), "input")

    assert outcome.status == "skipped"
    assert outcome.failure is None


def test_news_rate_limits_are_degraded_but_daily_phase_succeeds_with_real_events() -> None:
    result = SimpleNamespace(
        run_id="news-run-1",
        status=SimpleNamespace(value="partial"),
        source_count=47,
        event_count=82,
    )
    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=None,
        holding_sync=None,
        news=SimpleNamespace(refresh=lambda **_scope: result),
        data=None,
        market_evidence=None,
        corporate_actions=None,
        capital_reference=None,
        health=lambda: True,
    )

    outcome = handlers.news_refresh(date(2026, 8, 27), "input")

    assert outcome.status == "succeeded"
    assert outcome.failure is None


def test_daily_evidence_phase_verifies_published_authority_without_recapturing() -> None:
    status = {
        "snapshot_id": "live-2026-08-27-verified",
        "formal_data_available": {
            "historical_backtest": True,
            "live_decision": True,
        },
        "authority_manifest_checksums": {
            "historical_backtest": "a" * 64,
            "live_decision": "b" * 64,
        },
        "sources": [
            "alpaca_sip/us_equity_daily_bars",
            "massive_bars/us_equity_daily_bars",
            "alpaca_corporate_actions/us_equity_corporate_actions",
            "massive_corporate_actions/us_equity_corporate_actions",
            "nasdaq_trader/us_equity_listings",
            "sec_edgar/company_facts",
            "wikimedia_sp500/historical_membership",
            "us_treasury/daily_rates",
        ],
        "exclusions": [],
    }
    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=None,
        holding_sync=None,
        news=None,
        data=SimpleNamespace(
            active_snapshot=lambda _mode: SimpleNamespace(
                id="live-2026-08-27-verified",
                latest_session=date(2026, 8, 27),
            )
        ),
        market_evidence=SimpleNamespace(
            capture=lambda _request: (_ for _ in ()).throw(AssertionError("must not recapture"))
        ),
        corporate_actions=None,
        capital_reference=None,
        health=lambda: True,
        data_authorities=SimpleNamespace(active_status=lambda: status),
    )

    outcome = handlers.evidence(date(2026, 8, 27), "input")

    assert outcome.status == "succeeded"
    assert outcome.output_checksum == canonical_checksum(status)


def test_live_refresh_reuses_same_session_formal_snapshot_without_network() -> None:
    snapshot = SimpleNamespace(
        id="live-2026-08-27-verified",
        mode=DataMode.LIVE,
        state=SimpleNamespace(value="partial"),
        latest_session=date(2026, 8, 27),
    )
    status = {
        "snapshot_id": snapshot.id,
        "formal_data_available": {
            "historical_backtest": True,
            "live_decision": True,
        },
    }
    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=SimpleNamespace(
            run=lambda **_scope: (_ for _ in ()).throw(AssertionError("must not republish"))
        ),
        portfolios=None,
        holding_sync=None,
        news=None,
        data=SimpleNamespace(active_snapshot=lambda _mode: snapshot),
        market_evidence=None,
        corporate_actions=None,
        capital_reference=None,
        health=lambda: True,
        data_authorities=SimpleNamespace(active_status=lambda: status),
    )

    outcome = handlers.live_refresh(date(2026, 8, 27), "input")

    assert outcome.status == "succeeded"
    assert outcome.output_checksum == canonical_checksum(
        {
            "snapshot_id": snapshot.id,
            "session": "2026-08-27",
            "state": "partial",
        }
    )


def test_local_bootstrap_enqueues_split_adjustment_tasks_from_alpaca_actions() -> None:
    calls: list[dict[str, object]] = []

    class Bootstrap:
        def enqueue_scope(self, *_args, **kwargs):  # type: ignore[no-untyped-def]
            calls.append(kwargs)
            return ()

        def run_once(self, *, limit: int):  # type: ignore[no-untyped-def]
            assert limit == 100
            return SimpleNamespace(
                completed=3,
                total=3,
                next_retry_at=None,
                blocking_reasons=(),
                checksum="c" * 64,
            )

    class Universe:
        def symbols(self):  # type: ignore[no-untyped-def]
            return ({"ticker": "AAPL"}, {"ticker": "NVDA"})

    class CorporateActions:
        def refresh(self, **_scope):  # type: ignore[no-untyped-def]
            return SimpleNamespace(
                records=(
                    SimpleNamespace(ticker="AAPL", action_type="dividend"),
                    SimpleNamespace(ticker="NVDA", action_type="split"),
                ),
                provider_failures=(),
            )

    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=SimpleNamespace(default=lambda _mode: None),
        holding_sync=None,
        news=None,
        data=None,
        market_evidence=None,
        corporate_actions=CorporateActions(),
        capital_reference=None,
        health=lambda: True,
        data_bootstrap=Bootstrap(),
        research_universe=Universe(),
    )

    outcome = handlers.bootstrap_data(date(2026, 8, 27), "input")

    assert outcome.status == "succeeded"
    assert calls[0]["split_candidates"] == ("NVDA",)


def test_local_bootstrap_handler_isolates_terminal_schema_drift() -> None:
    class Bootstrap:
        def enqueue_scope(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
            return ()

        def run_once(self, *, limit: int):  # type: ignore[no-untyped-def]
            assert limit == 100
            return SimpleNamespace(
                completed=11,
                total=12,
                next_retry_at=None,
                blocking_reasons=("schema_changed",),
                checksum="b" * 64,
            )

    class Universe:
        def symbols(self):  # type: ignore[no-untyped-def]
            return ({"ticker": "AAPL"}, {"ticker": "DE"})

    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=SimpleNamespace(default=lambda _mode: None),
        holding_sync=None,
        news=None,
        data=None,
        market_evidence=None,
        corporate_actions=SimpleNamespace(
            refresh=lambda **_scope: SimpleNamespace(
                records=(SimpleNamespace(ticker="AAPL", action_type="split"),),
                provider_failures=(),
            )
        ),
        capital_reference=None,
        health=lambda: True,
        data_bootstrap=Bootstrap(),
        research_universe=Universe(),
    )

    outcome = handlers.bootstrap_data(date(2026, 8, 27), "input")

    assert outcome.status == "succeeded"
    assert outcome.failure is None
    assert outcome.output_checksum == "b" * 64


def test_corporate_action_provider_failure_preserves_sip_receipt_as_safe_partial() -> None:
    class MarketEvidence:
        def capture(self, _request):  # type: ignore[no-untyped-def]
            return SimpleNamespace(id="a" * 64)

    class CorporateActions:
        def refresh(self, **_scope):  # type: ignore[no-untyped-def]
            raise EvidenceProviderError("evidence_entitlement_unavailable", False)

    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=None,
        holding_sync=None,
        news=None,
        data=None,
        market_evidence=MarketEvidence(),
        corporate_actions=CorporateActions(),
        capital_reference=None,
        health=lambda: True,
    )

    result = handlers.refresh_evidence(
        ("AAPL", "SPY"),
        date(2026, 8, 17),
        date(2026, 8, 21),
    )

    assert result.status == "partial"
    assert result.failure == OperationFailure("evidence_entitlement_unavailable", False)
    assert result.output_checksum is not None


def test_sip_entitlement_failure_does_not_skip_corporate_action_collection() -> None:
    calls: list[str] = []

    class MarketEvidence:
        def capture(self, _request):  # type: ignore[no-untyped-def]
            raise EvidenceProviderError("evidence_entitlement_unavailable", False)

    class CorporateActions:
        def refresh(self, **_scope):  # type: ignore[no-untyped-def]
            calls.append("corporate_actions")
            return SimpleNamespace(
                receipt_ids=("b" * 64,),
                matches=(),
                formal_available=False,
                provider_failures=(),
            )

    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=None,
        holding_sync=None,
        news=None,
        data=None,
        market_evidence=MarketEvidence(),
        corporate_actions=CorporateActions(),
        capital_reference=None,
        health=lambda: True,
    )

    result = handlers.refresh_evidence(
        ("AAPL", "SPY"),
        date(2026, 8, 17),
        date(2026, 8, 21),
    )

    assert calls == ["corporate_actions"]
    assert result.status == "partial"
    assert result.failure == OperationFailure("evidence_entitlement_unavailable", False)
    assert result.output_checksum is not None


def test_strategy_validation_materializes_a_backtest_for_the_published_snapshot() -> None:
    calls: list[object] = []

    class Backtests:
        def create(self, mode):  # type: ignore[no-untyped-def]
            calls.append(mode)
            return "backtest-live-1"

        def get(self, backtest_id: str):  # type: ignore[no-untyped-def]
            assert backtest_id == "backtest-live-1"
            return {"id": backtest_id, "snapshot_id": "live-1", "mode": "live"}

    class Data:
        def active_snapshot(self, mode):  # type: ignore[no-untyped-def]
            calls.append(mode)
            return SimpleNamespace(id="live-1")

    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=None,
        holding_sync=None,
        news=None,
        data=Data(),
        market_evidence=None,
        corporate_actions=None,
        capital_reference=None,
        health=lambda: True,
        backtests=Backtests(),
    )

    result = handlers.strategy_validation(date(2026, 8, 26), "input")

    assert result.status == "succeeded"
    assert calls == [DataMode.LIVE, DataMode.LIVE]
    assert result.output_checksum == canonical_checksum(
        {"backtest_id": "backtest-live-1", "snapshot_id": "live-1"}
    )


def test_holding_overlay_checks_the_completed_sync_status() -> None:
    class HoldingSync:
        def sync(self, portfolio_id: str) -> str:
            assert portfolio_id == "portfolio-live"
            return portfolio_id

        def status(self, portfolio_id: str) -> dict[str, object]:
            assert portfolio_id == "portfolio-live"
            return {
                "portfolio_id": portfolio_id,
                "run_id": "sync-1",
                "state": "failed",
                "items": [
                    {
                        "ticker": "AAPL",
                        "state": "failed",
                        "error": {"code": "history_insufficient", "retryable": False},
                    }
                ],
            }

    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=SimpleNamespace(
            default=lambda _mode: {
                "id": "portfolio-live",
                "positions": [{"ticker": "AAPL"}],
            }
        ),
        holding_sync=HoldingSync(),
        news=None,
        data=None,
        market_evidence=None,
        corporate_actions=None,
        capital_reference=None,
        health=lambda: True,
    )

    outcome = handlers.holding_overlay(date(2026, 8, 27), "input")

    assert outcome.status == "partial"
    assert outcome.failure == OperationFailure("holding_sync_partial", True)


def test_holding_overlay_only_succeeds_when_every_holding_is_ready() -> None:
    status = {
        "portfolio_id": "portfolio-live",
        "run_id": "sync-2",
        "state": "ready",
        "items": [
            {"ticker": "AAPL", "state": "ready", "error": None},
            {"ticker": "INTC", "state": "ready", "error": None},
        ],
    }
    handlers = LocalResearchOperationHandlers(
        database=None,
        live_publication=None,
        portfolios=SimpleNamespace(
            default=lambda _mode: {
                "id": "portfolio-live",
                "positions": [{"ticker": "AAPL"}, {"ticker": "INTC"}],
            }
        ),
        holding_sync=SimpleNamespace(
            sync=lambda _portfolio_id: "portfolio-live",
            status=lambda _portfolio_id: status,
        ),
        news=None,
        data=None,
        market_evidence=None,
        corporate_actions=None,
        capital_reference=None,
        health=lambda: True,
    )

    outcome = handlers.holding_overlay(date(2026, 8, 27), "input")

    assert outcome.status == "succeeded"
    assert outcome.failure is None
    assert outcome.output_checksum == canonical_checksum(status)


def test_retryable_fatal_step_resumes_same_run_without_repeating_successes(tmp_path: Path) -> None:
    database, calls, orchestrator = _orchestrator(tmp_path / "retry.sqlite3")
    orchestrator.handlers["live_publication"] = lambda _target, _input: (_ for _ in ()).throw(
        RuntimeError("temporary provider failure")
    )
    try:
        failed = orchestrator.run_due()
        orchestrator.handlers["live_publication"] = lambda _target, _input: (
            OperationPhaseOutcome.succeeded(canonical_checksum({"phase": "live_publication"}))
        )
        recovered = orchestrator.run_due()

        assert failed.status == "failed"
        assert recovered.id == failed.id
        assert recovered.status == "succeeded"
        assert calls.count("schema_audit") == 1
        assert calls.count("pre_backup") == 1
    finally:
        database.engine.dispose()


def test_retryable_fatal_step_remains_resumable_after_optional_terminal_partial(
    tmp_path: Path,
) -> None:
    outcomes = {
        "data_bootstrap": OperationPhaseOutcome.partial(OperationFailure("license_missing", False))
    }
    database, calls, orchestrator = _orchestrator(
        tmp_path / "retry-after-optional-partial.sqlite3",
        outcomes,
    )
    orchestrator.handlers["live_publication"] = lambda _target, _input: (_ for _ in ()).throw(
        RuntimeError("temporary publication failure")
    )
    try:
        failed = orchestrator.run_due()
        outcomes["data_bootstrap"] = OperationPhaseOutcome.succeeded(
            canonical_checksum({"phase": "data_bootstrap"})
        )
        orchestrator.handlers["live_publication"] = lambda _target, _input: (
            OperationPhaseOutcome.succeeded(canonical_checksum({"phase": "live_publication"}))
        )
        recovered = orchestrator.run_due()

        assert failed.safe_failure == OperationFailure("live_refresh_failed", True)
        assert recovered.id == failed.id
        assert recovered.status == "succeeded"
        assert calls.count("schema_audit") == 1
        assert calls.count("pre_backup") == 1
    finally:
        database.engine.dispose()
