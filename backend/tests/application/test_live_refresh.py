import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from tests.authority_fixtures import make_authoritative_coordinator
from us_stock_quant.application.active_strategy import ActiveStrategyResolver
from us_stock_quant.application.container import Container
from us_stock_quant.application.data_coordinator import DailySnapshotCoordinator
from us_stock_quant.domain.errors import StaleDataError
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    StrategyRecipe,
    canonical_strategy_content_checksum,
    canonical_strategy_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    DataSnapshotORM,
    ScreeningORM,
    SignalBatchORM,
    StrategyActivationORM,
    StrategyVersionEventORM,
    TodayDecisionORM,
)
from us_stock_quant.infrastructure.repositories import ResearchUnitOfWork
from us_stock_quant.infrastructure.research_repositories import (
    StrategyActivationRecord,
    StrategyVersionEventRecord,
    StrategyVersionFactorRecord,
    StrategyVersionRecord,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotValidationError


def _install_live_coordinator(container: Container) -> DailySnapshotCoordinator:
    coordinator = make_authoritative_coordinator(
        container.database,
        container.data.store,
        container.data.store.root.parent,
        Path(__file__).parents[3],
    )
    container.live_publication.coordinator = coordinator
    return coordinator


def _seed_candidate_strategy(container: Container) -> str:
    active = ActiveStrategyResolver(container.database).resolve(DataMode.LIVE)
    recipe = StrategyRecipe.create(
        factors=active.recipe.factors,
        target_size=15,
        rebalance_rule="weekly",
        hard_risk_policy_id=active.recipe.hard_risk_policy_id,
    )
    candidate_id = canonical_strategy_id(active.version_id, recipe)
    with ResearchUnitOfWork(container.database) as unit:
        unit.strategies.add_version(
            StrategyVersionRecord(
                id=candidate_id,
                parent_version_id=active.version_id,
                target_size=recipe.target_size,
                rebalance_rule=recipe.rebalance_rule,
                hard_risk_policy_id=recipe.hard_risk_policy_id,
                created_by_run_id=None,
                content_checksum=canonical_strategy_content_checksum(recipe),
                created_at=datetime.now(UTC),
            ),
            tuple(
                StrategyVersionFactorRecord(
                    id=None,
                    strategy_version_id=candidate_id,
                    factor_version_id=factor.factor_version_id,
                    weight=factor.weight,
                    direction=factor.direction,
                    transform_json={"operator": "identity"},
                    missing_policy_json={"missing": None},
                )
                for factor in recipe.factors
            ),
        )
        unit.commit()
    return candidate_id


def _seed_pending_candidate(container: Container) -> StrategyActivationRecord:
    active = ActiveStrategyResolver(container.database).resolve(DataMode.LIVE)
    candidate_id = _seed_candidate_strategy(container)
    now = datetime.now(UTC)
    event_id = canonical_checksum({"pending": "event", "at": now})
    activation_id = canonical_checksum({"pending": "activation", "at": now})
    with ResearchUnitOfWork(container.database) as unit:
        event = unit.activations.add_event(
            StrategyVersionEventRecord(
                id=event_id,
                strategy_version_id=candidate_id,
                mode=DataMode.LIVE,
                event_type="activation_requested",
                actor_type="user",
                actor_id="test-user",
                payload_json={},
                idempotency_key=f"pending-event-{event_id}",
                created_at=now,
            )
        )
        activation = unit.activations.add_activation(
            StrategyActivationRecord(
                id=activation_id,
                mode=DataMode.LIVE,
                strategy_version_id=candidate_id,
                replaced_strategy_version_id=active.version_id,
                request_event_id=event.id,
                approved_by="test-user",
                approved_at=now,
                evidence_checksum="a" * 64,
                effective_snapshot_id=None,
                effective_signal_batch_id=None,
                rollback_of_activation_id=None,
                state="pending",
                warnings_json=(),
                note="Atomic publication fixture",
                idempotency_key=f"pending-activation-{activation_id}",
                safe_error_json=None,
                created_at=now,
                activated_at=None,
            )
        )
        unit.commit()
    return activation


def _seed_pending_rollback(
    container: Container,
    original: StrategyActivationRecord,
) -> StrategyActivationRecord:
    active = ActiveStrategyResolver(container.database).resolve(DataMode.LIVE)
    target = original.replaced_strategy_version_id
    assert target is not None
    now = datetime.now(UTC) + timedelta(milliseconds=1)
    event_id = canonical_checksum({"rollback": original.id, "at": now})
    activation_id = canonical_checksum({"rollback_activation": original.id, "at": now})
    with ResearchUnitOfWork(container.database) as unit:
        event = unit.activations.add_event(
            StrategyVersionEventRecord(
                id=event_id,
                strategy_version_id=target,
                mode=DataMode.LIVE,
                event_type="rollback_requested",
                actor_type="user",
                actor_id="test-user",
                payload_json={"rollback_of_activation_id": original.id},
                idempotency_key=f"rollback-event-{event_id}",
                created_at=now,
            )
        )
        activation = unit.activations.add_activation(
            StrategyActivationRecord(
                id=activation_id,
                mode=DataMode.LIVE,
                strategy_version_id=target,
                replaced_strategy_version_id=active.version_id,
                request_event_id=event.id,
                approved_by="test-user",
                approved_at=now,
                evidence_checksum="b" * 64,
                effective_snapshot_id=None,
                effective_signal_batch_id=None,
                rollback_of_activation_id=original.id,
                state="pending",
                warnings_json=(),
                note="Atomic rollback fixture",
                idempotency_key=f"rollback-activation-{activation_id}",
                safe_error_json=None,
                created_at=now,
                activated_at=None,
            )
        )
        unit.commit()
    return activation


def _active_state(container: Container) -> tuple[object, ...]:
    with container.database.session_factory() as session:
        active_snapshot = session.scalar(
            select(DataSnapshotORM).where(
                DataSnapshotORM.mode == "live", DataSnapshotORM.active.is_(True)
            )
        )
        active_strategy = session.get(ActiveStrategyORM, "live")
        assert active_strategy is not None
        return (
            None if active_snapshot is None else active_snapshot.id,
            active_strategy.strategy_version_id,
            active_strategy.activation_event_id,
            active_strategy.lock_version,
            session.scalar(select(func.count()).select_from(ScreeningORM)),
            session.scalar(select(func.count()).select_from(SignalBatchORM)),
            session.scalar(select(func.count()).select_from(TodayDecisionORM)),
        )


def test_free_live_refresh_promotes_an_isolated_usable_snapshot(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        snapshot = container.live_publication.run(years=2)
        status = container.data.status(DataMode.LIVE)
        bars = container.data.read_frame("bars", DataMode.LIVE)
        fundamentals = container.data.read_frame("fundamentals", DataMode.LIVE)

        assert snapshot.mode is DataMode.LIVE
        assert status["provider"] == "licensed-multi-source"
        assert status["providers"]["fundamentals"] == "sec_edgar"
        assert len(fundamentals["ticker"].unique()) == 60
        assert {"SPY", "QQQ"} <= set(bars["ticker"])
        assert fundamentals["free_cash_flow_margin"].notna().all()
        assert container.screenings.create(DataMode.LIVE)["eligible_count"] >= 40
        assert container.check_live_consistency() is True
        before_today = container.today.get()
        with container.database.session_factory.begin() as session:
            session.add(
                ScreeningORM(
                    id="screen-orphan-startup-check",
                    snapshot_id=snapshot.id,
                    mode="live",
                    session=snapshot.latest_session,
                    strategy="orphaned-unpublished-screening",
                    strategy_version_id=None,
                    payload_json={},
                    idempotency_key="orphan-startup-check",
                    created_at=datetime.now(UTC) + timedelta(days=1),
                )
            )
        assert container.check_live_consistency() is False
        assert container.today.get()["decision_id"] == before_today["decision_id"]
    finally:
        container.close()


def test_portfolio_import_persists_the_explicit_live_mode(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        container.data.ensure_demo()
        container.live_publication.run(years=2)

        imported = container.portfolios.import_portfolio(
            "Live Portfolio",
            [{"ticker": "AAPL", "shares": 1.0, "cost_basis": 300.0}],
            mode=DataMode.LIVE,
            cash_balance_usd=1250.5,
        )

        assert imported["mode"] == "live"
        assert imported["cash_balance_usd"] == 1250.5
        default = container.portfolios.default()
        assert default["mode"] == "live"
        assert default["cash_balance_usd"] == 1250.5
    finally:
        container.close()


def test_existing_portfolio_can_be_analyzed_with_the_selected_live_snapshot(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        container.data.ensure_demo()
        container.screenings.create(DataMode.DEMO)
        imported = container.portfolios.import_portfolio(
            "Existing Portfolio",
            [{"ticker": "AAPL", "shares": 1.0, "cost_basis": 300.0}],
            mode=DataMode.DEMO,
        )
        assert imported["mode"] == "demo"

        live_snapshot = container.live_publication.run(years=2)
        analysis = container.portfolios.analysis(imported["id"], mode=DataMode.LIVE)

        assert analysis is not None
        assert analysis["session"] == live_snapshot.latest_session.isoformat()
        live_bars = container.data.read_frame("bars", DataMode.LIVE)
        expected = float(
            live_bars[live_bars["ticker"] == "AAPL"]
            .sort_values("session")
            .iloc[-1]["adjusted_close"]
        )
        assert analysis["positions"][0]["reference_price"] == expected
    finally:
        container.close()


@pytest.mark.parametrize("failure_point", ("screening", "signals", "today_decision"))
def test_late_publication_failure_keeps_all_old_active_records(
    tmp_path: Path,
    failure_point: str,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        container.live_publication.run(years=2)
        before = _active_state(container)
        container.live_publication.fail_at = failure_point

        with pytest.raises(RuntimeError, match=failure_point):
            container.live_publication.run(years=2)

        assert _active_state(container) == before
    finally:
        container.close()


@pytest.mark.parametrize("failure_point", ("activation_event", "strategy_pointer"))
def test_activation_failure_rolls_back_pending_transition_and_every_product(
    tmp_path: Path,
    failure_point: str,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        container.live_publication.run(years=2)
        pending = _seed_pending_candidate(container)
        before = _active_state(container)
        container.live_publication.fail_at = failure_point

        with pytest.raises(RuntimeError, match=failure_point):
            container.live_publication.run(years=2)

        assert _active_state(container) == before
        with container.database.session_factory() as session:
            stored = session.get(StrategyActivationORM, pending.id)
            assert stored is not None
            assert stored.state == "pending"
            assert stored.effective_snapshot_id is None
            assert stored.effective_signal_batch_id is None
    finally:
        container.close()


def test_snapshot_strategy_screening_signal_and_today_switch_atomically(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        first = container.live_publication.run(years=2)
        with container.database.session_factory() as session:
            historical_before = session.scalar(
                select(TodayDecisionORM).where(
                    TodayDecisionORM.snapshot_id == first.id,
                    TodayDecisionORM.strategy_version_id == "strategy-price-baseline-v2",
                )
            )
            assert historical_before is not None
            historical_identity = (
                historical_before.id,
                historical_before.checksum,
                historical_before.decision_json,
                historical_before.created_at,
            )
        pending = _seed_pending_candidate(container)
        before = _active_state(container)

        published = container.live_publication.run(years=2)

        assert published == first
        after = _active_state(container)
        assert after[0] == published.id
        assert after[1] == pending.strategy_version_id
        assert after[3] == before[3] + 1
        with container.database.session_factory() as session:
            stored = session.get(StrategyActivationORM, pending.id)
            assert stored is not None
            assert stored.state == "activated"
            assert stored.effective_snapshot_id == published.id
            assert stored.effective_signal_batch_id is not None
            decision = session.scalar(
                select(TodayDecisionORM).where(
                    TodayDecisionORM.snapshot_id == published.id,
                    TodayDecisionORM.strategy_version_id == pending.strategy_version_id,
                )
            )
            assert decision is not None
            assert decision.strategy_version_id == pending.strategy_version_id
            historical_after = session.get(TodayDecisionORM, historical_before.id)
            assert historical_after is not None
            assert (
                historical_after.id,
                historical_after.checksum,
                historical_after.decision_json,
                historical_after.created_at,
            ) == historical_identity
    finally:
        container.close()


def test_corrupt_legacy_pointer_is_ignored_and_repeated_publication_is_idempotent(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        first = container.live_publication.run(years=2)
        pointer = container.data.store.root / "live" / "active.json"
        pointer.write_text("{not-json", encoding="utf-8")
        before = _active_state(container)

        second = container.live_publication.run(years=2)

        assert second == first
        assert _active_state(container) == before
    finally:
        container.close()


def test_pending_rollback_reactivates_the_exact_prior_strategy_atomically(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        container.live_publication.run(years=2)
        candidate = _seed_pending_candidate(container)
        container.live_publication.run(years=2)
        rollback = _seed_pending_rollback(container, candidate)
        before = _active_state(container)

        published = container.live_publication.run(years=2)

        after = _active_state(container)
        assert after[0] == published.id
        assert after[1] == rollback.strategy_version_id
        assert after[3] == before[3] + 1
        with container.database.session_factory() as session:
            stored = session.get(StrategyActivationORM, rollback.id)
            assert stored is not None
            assert stored.state == "activated"
            assert stored.effective_snapshot_id == published.id
            event = session.get(StrategyVersionEventORM, after[2])
            assert event is not None
            assert event.event_type == "reactivated"
            assert event.payload_json["activation_id"] == rollback.id
    finally:
        container.close()


def test_pending_request_created_during_build_triggers_optimistic_authority_rollback(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    original_build = container.live_publication._build_products
    try:
        container.live_publication.run(years=2)
        before = _active_state(container)

        def build_then_change_authority(*args, **kwargs):  # type: ignore[no-untyped-def]
            products = original_build(*args, **kwargs)
            _seed_pending_candidate(container)
            return products

        container.live_publication._build_products = build_then_change_authority  # type: ignore[method-assign]
        with pytest.raises(StaleDataError, match="authority changed"):
            container.live_publication.run(years=2)

        assert _active_state(container) == before
        with container.database.session_factory() as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(StrategyActivationORM)
                    .where(StrategyActivationORM.state == "pending")
                )
                == 1
            )
    finally:
        container.close()


def test_failure_after_new_files_are_materialized_leaves_only_an_unreferenced_orphan(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path)
    coordinator = _install_live_coordinator(container)
    try:
        first = container.live_publication.run(years=2)
        before = _active_state(container)
        coordinator.market_data.shift = 1.0
        container.live_publication.fail_at = "today_decision"

        with pytest.raises(RuntimeError, match="today_decision"):
            container.live_publication.run(years=2)

        assert _active_state(container) == before
        materialized = {
            item.name
            for item in (container.data.store.root / "live").iterdir()
            if item.is_dir() and not item.name.startswith(".")
        }
        with container.database.session_factory() as session:
            persisted = set(
                session.scalars(select(DataSnapshotORM.id).where(DataSnapshotORM.mode == "live"))
            )
        assert first.id in persisted
        assert len(materialized - persisted) == 1
    finally:
        container.close()


def test_materialization_failure_never_changes_database_authority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    try:
        container.live_publication.run(years=2)
        before = _active_state(container)

        def fail_materialization(_staged):  # type: ignore[no-untyped-def]
            raise SnapshotValidationError("injected materialization failure")

        monkeypatch.setattr(container.data.store, "materialize", fail_materialization)
        with pytest.raises(SnapshotValidationError, match="injected"):
            container.live_publication.run(years=2)

        assert _active_state(container) == before
    finally:
        container.close()


def test_two_refresh_workers_are_serialized_and_reconcile_to_one_publication(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path)
    coordinator = _install_live_coordinator(container)
    first_entered = threading.Event()
    allow_first = threading.Event()
    second_entered = threading.Event()
    stage_count = 0
    stage_guard = threading.Lock()
    original_stage = coordinator.stage

    def staged(*, years: int):  # type: ignore[no-untyped-def]
        nonlocal stage_count
        with stage_guard:
            stage_count += 1
            ordinal = stage_count
        if ordinal == 1:
            first_entered.set()
            assert allow_first.wait(timeout=5)
        else:
            second_entered.set()
        return original_stage(years=years)

    coordinator.stage = staged  # type: ignore[method-assign]
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(container.live_publication.run, years=2)
            assert first_entered.wait(timeout=5)
            second = pool.submit(container.live_publication.run, years=2)
            assert not second_entered.wait(timeout=0.2)
            allow_first.set()
            first_snapshot = first.result(timeout=60)
            second_snapshot = second.result(timeout=60)

        assert second_snapshot == first_snapshot
        with container.database.session_factory() as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(DataSnapshotORM)
                    .where(DataSnapshotORM.mode == "live", DataSnapshotORM.active.is_(True))
                )
                == 1
            )
    finally:
        container.close()


def test_existing_today_decision_remains_readable_while_next_snapshot_is_staged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container = Container.for_demo(tmp_path)
    coordinator = _install_live_coordinator(container)
    stage_entered = threading.Event()
    allow_stage = threading.Event()
    original_stage = coordinator.stage
    try:
        container.live_publication.run(years=2)
        existing = container.today.get(DataMode.LIVE)

        def staged(*, years: int):  # type: ignore[no-untyped-def]
            stage_entered.set()
            assert allow_stage.wait(timeout=5)
            return original_stage(years=years)

        monkeypatch.setattr(coordinator, "stage", staged)
        with ThreadPoolExecutor(max_workers=2) as pool:
            refresh = pool.submit(container.live_publication.run, years=2)
            assert stage_entered.wait(timeout=5)
            read = pool.submit(container.today.get, DataMode.LIVE)
            try:
                observed = read.result(timeout=1)
            finally:
                allow_stage.set()
            refresh.result(timeout=60)

        assert observed["decision_id"] == existing["decision_id"]
        assert observed["snapshot_id"] == existing["snapshot_id"]
    finally:
        allow_stage.set()
        container.close()


def test_today_decision_waits_during_live_publication_critical_section(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    publication_entered = threading.Event()
    allow_publication = threading.Event()
    reader_entered = threading.Event()
    reader_finished = threading.Event()
    original_materialize = container.data.store.materialize
    try:
        container.live_publication.run(years=2)

        def materialize(staged):  # type: ignore[no-untyped-def]
            publication_entered.set()
            assert allow_publication.wait(timeout=5)
            return original_materialize(staged)

        def read_today():  # type: ignore[no-untyped-def]
            reader_entered.set()
            try:
                return container.today.get(DataMode.LIVE)
            finally:
                reader_finished.set()

        monkeypatch.setattr(container.data.store, "materialize", materialize)
        with ThreadPoolExecutor(max_workers=2) as pool:
            refresh = pool.submit(container.live_publication.run, years=2)
            assert publication_entered.wait(timeout=5)
            read = pool.submit(read_today)
            assert reader_entered.wait(timeout=5)
            assert not reader_finished.wait(timeout=0.2)
            allow_publication.set()
            refresh.result(timeout=60)
            observed = read.result(timeout=5)

        assert observed["mode"] == "live"
    finally:
        allow_publication.set()
        container.close()


def test_service_restart_replays_the_same_publication_without_mutating_history(
    tmp_path: Path,
) -> None:
    first_container = Container.for_demo(tmp_path)
    _install_live_coordinator(first_container)
    try:
        first = first_container.live_publication.run(years=2)
        before = _active_state(first_container)
    finally:
        first_container.close()

    restarted = Container.for_demo(tmp_path)
    _install_live_coordinator(restarted)
    try:
        replayed = restarted.live_publication.run(years=2)

        assert replayed == first
        assert _active_state(restarted) == before
    finally:
        restarted.close()


def test_live_publication_reports_completed_evidence_stages_in_monotonic_order(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path)
    _install_live_coordinator(container)
    progress: list[tuple[str, float]] = []

    try:
        snapshot = container.live_publication.run(
            years=2,
            progress=lambda stage, value: progress.append((stage, value)),
        )

        assert snapshot.id.startswith("live-")
        assert progress[:2] == [
            ("wikimedia_completed", 0.2),
            ("alpaca_completed", 0.35),
        ]
        massive = progress[2:-7]
        total = len(massive)
        assert total > 1
        assert [stage for stage, _value in massive] == ["massive_symbol_completed"] * total
        assert [value for _stage, value in massive] == pytest.approx(
            [0.35 + 0.2 * completed / (total + 1) for completed in range(1, total + 1)]
        )
        assert all(0.35 < value < 0.55 for _stage, value in massive)
        assert progress[-7:] == [
            ("massive_completed", 0.55),
            ("industry_exposures_completed", 0.65),
            ("sec_completed", 0.78),
            ("snapshot_staged", 0.86),
            ("snapshot_materialized", 0.9),
            ("products_built", 0.95),
            ("snapshot_published", 0.99),
        ]
        values = [value for _stage, value in progress]
        assert values == sorted(set(values))
        assert all(0 < value < 1 for value in values)
    finally:
        container.close()
