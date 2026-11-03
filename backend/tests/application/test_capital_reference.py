from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import select

from tests.support.backtest_evidence import (
    InMemoryPortfolioBacktestEvidenceRepository,
    session_close,
)
from us_stock_quant.application.capital_reference import CapitalReferenceService
from us_stock_quant.application.factor_lifecycle import FactorLifecycleService
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import CorporateAction
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    CapitalReadinessAssessmentORM,
    DataLicenseAttestationORM,
    DataSnapshotORM,
    ExecutionObservationORM,
    QlibValidationRunORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    SignalBatchORM,
    SignalORM,
    SignalOutcomeORM,
    StrategyVersionEventORM,
    StrategyVersionORM,
)

BASELINE_ID = "strategy-price-baseline-v2"
STRATEGY_ID = "strategy-capital-candidate"
RUN_ID = "quant-capital-run"
CONTEXT_ID = "context-capital-test"


class _Evidence:
    def __init__(self, bundle) -> None:  # type: ignore[no-untyped-def]
        self.bundle = bundle

    def load(self, context_snapshot_id: str):  # type: ignore[no-untyped-def]
        assert context_snapshot_id == CONTEXT_ID
        return self.bundle


def _sessions(count: int) -> tuple[date, ...]:
    calendar = TradingCalendar()
    values = [date(2023, 1, 3)]
    while len(values) < count:
        values.append(calendar.next_session(values[-1]))
    return tuple(values)


def _bundle(
    *,
    vwap: bool,
    corporate_actions: str = "complete",
    action_rows: tuple[CorporateAction, ...] = (),
    mode: str = "live",
):
    sessions = _sessions(685)
    tickers = ("AAPL", "MSFT", "NVDA", "AMZN", "WMT")
    rows: list[dict[str, object]] = []
    for session_index, session in enumerate(sessions):
        for ticker_index, ticker in enumerate(tickers):
            close = 80.0 + ticker_index * 10 + session_index * 0.03
            row: dict[str, object] = {
                "session": session,
                "ticker": ticker,
                "open": close - 0.2,
                "high": close + 0.4,
                "low": close - 0.5,
                "close": close,
                "adjusted_close": close,
                "volume": 1_000_000.0 + ticker_index,
            }
            if vwap:
                row["vwap"] = close - 0.05
            rows.append(row)
    bars = pd.DataFrame(rows)
    membership = {session: set(tickers) for session in sessions}
    levels = pd.Series(
        [400.0 + index * 0.1 for index in range(len(sessions))],
        index=pd.Index(sessions, name="session"),
    )
    return InMemoryPortfolioBacktestEvidenceRepository(
        bars=bars,
        membership=membership,
        benchmarks={"SPY": levels},
        corporate_actions=action_rows,
        corporate_action_status=corporate_actions,
        context_snapshot_id=CONTEXT_ID,
        mode=mode,
    ).load()


@pytest.fixture
def capital(tmp_path: Path):  # type: ignore[no-untyped-def]
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    bundle = _bundle(vwap=False, corporate_actions="unavailable")
    now = datetime(2026, 8, 20, 8, tzinfo=UTC)
    with database.session_factory.begin() as session:
        run = QuantResearchRunORM(
            id=RUN_ID,
            mode="live",
            question="Validate a durable capital-reference candidate.",
            max_rounds=3,
            include_trading_reports=False,
            state="running",
            current_node="formalizing",
            completed_rounds=2,
            runtime_round_offset=2,
            formal_state="formalizing",
            execution_owner_id=None,
            execution_fence=1,
            context_id=None,
            campaign_id="campaign-capital-test",
            stop_reason=None,
            error_json=None,
            report_json=None,
            formal_factor_version_ids_json=[],
            formal_evaluation_ids_json=[],
            formal_strategy_version_id=None,
            created_at=now,
            updated_at=now,
        )
        session.add(run)
        session.flush()
        session.add(
            StrategyVersionORM(
                id=STRATEGY_ID,
                parent_version_id=BASELINE_ID,
                target_size=20,
                rebalance_rule="monthly",
                hard_risk_policy_id="northstar-hard-risk-v1",
                created_by_run_id=RUN_ID,
                content_checksum="7" * 64,
                created_at=now,
            )
        )
        session.flush()
        run.formal_strategy_version_id = STRATEGY_ID
        context = ResearchContextSnapshotORM(
            id=CONTEXT_ID,
            run_id=RUN_ID,
            checksum=bundle.context_checksum,
            relative_path=f"authorities/{RUN_ID}/context/manifest.json",
            manifest_json={"schema_version": 1},
            created_at=now,
        )
        session.add(context)
        session.flush()
        run.context_id = CONTEXT_ID
        run.formal_state = "completed"
        run.state = "succeeded"
        run.current_node = "completed"
        run.completed_rounds = 3
        run.runtime_round_offset = 3
    service = CapitalReferenceService(
        database,
        _Evidence(bundle),
        tmp_path / "capital-artifacts",
        clock=lambda: now,
    )
    yield service, database
    database.engine.dispose()


def test_qlib_missing_corporate_actions_is_persisted_not_faked(capital) -> None:  # type: ignore[no-untyped-def]
    service, database = capital

    result = service.run_qlib(STRATEGY_ID, CONTEXT_ID)

    assert result["status"] == "unavailable"
    assert result["reason_code"] == "corporate_action_evidence_unavailable"
    assert result["seed_count"] == 0
    with database.session_factory() as session:
        row = session.scalar(select(QlibValidationRunORM))
        assert row is not None
        assert row.result_json["incremental_rank_ic"] is None
        assert row.artifact_manifest_json["files"]


def test_qlib_split_adjusts_volume_to_the_same_share_basis() -> None:
    sessions = _sessions(685)
    calendar = TradingCalendar()
    ex_session = sessions[400]
    split = CorporateAction.split(
        ticker="AAPL",
        ex_session=ex_session,
        record_session=ex_session,
        available_at=session_close(calendar.previous_session(ex_session), calendar),
        ratio=4.0,
    )
    evidence = _bundle(vwap=True, action_rows=(split,))

    frame = CapitalReferenceService._qlib_frame(evidence)  # noqa: SLF001

    before = frame.loc[
        frame["ticker"].eq("AAPL") & frame["session"].eq(pd.Timestamp(sessions[399])),
        "volume",
    ].item()
    after = frame.loc[
        frame["ticker"].eq("AAPL") & frame["session"].eq(pd.Timestamp(ex_session)),
        "volume",
    ].item()
    assert before == 4_000_000.0
    assert after == 1_000_000.0


def test_qlib_publish_recovers_after_database_commit_window(capital, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    service, database = capital
    persist = service._persist_qlib  # noqa: SLF001

    def crash_after_publish(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise RuntimeError("simulated process loss after artifact publication")

    monkeypatch.setattr(service, "_persist_qlib", crash_after_publish)
    with pytest.raises(RuntimeError, match="simulated process loss"):
        service.run_qlib(STRATEGY_ID, CONTEXT_ID)
    with database.session_factory() as session:
        assert session.scalar(select(QlibValidationRunORM)) is None

    monkeypatch.setattr(service, "_persist_qlib", persist)
    recovered = service.run_qlib(STRATEGY_ID, CONTEXT_ID)

    assert recovered["reason_code"] == "corporate_action_evidence_unavailable"
    with database.session_factory() as session:
        assert len(tuple(session.scalars(select(QlibValidationRunORM)))) == 1


def test_concurrent_same_qlib_request_has_one_durable_result(capital) -> None:  # type: ignore[no-untyped-def]
    service, database = capital
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = tuple(
            executor.map(
                lambda _: service.run_qlib(STRATEGY_ID, CONTEXT_ID),
                range(2),
            )
        )

    assert results[0] == results[1]
    with database.session_factory() as session:
        assert len(tuple(session.scalars(select(QlibValidationRunORM)))) == 1


def test_capital_artifact_root_rejects_symlink(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    actual.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(actual, target_is_directory=True)
    database = Database.from_path(tmp_path / "quant.sqlite3")

    with pytest.raises(ValueError, match="symlink ancestor"):
        CapitalReferenceService(database, _Evidence(None), linked)

    database.engine.dispose()


def test_capital_assessment_fails_closed_and_is_idempotent(capital) -> None:  # type: ignore[no-untyped-def]
    service, database = capital
    service.run_qlib(STRATEGY_ID, CONTEXT_ID)

    first = service.assess(STRATEGY_ID, CONTEXT_ID)
    second = service.assess(STRATEGY_ID, CONTEXT_ID)

    assert first == second
    assert first["state"] == "blocked"
    assert first["ready"] is False
    warnings = first["inputs"]["policy_inputs"]["unresolved_warnings"]
    assert "missing_authoritative_vwap" in warnings
    assert "missing_corporate_actions" in warnings
    assert "provider_license_unverified" in warnings
    with database.session_factory() as session:
        assert len(tuple(session.scalars(select(CapitalReadinessAssessmentORM)))) == 1
        events = tuple(
            session.scalars(
                select(StrategyVersionEventORM).where(
                    StrategyVersionEventORM.strategy_version_id == STRATEGY_ID,
                    StrategyVersionEventORM.event_type == "shadow_started",
                )
            )
        )
        assert len(events) == 1
        assert events[0].payload_json == {"snapshot_id": CONTEXT_ID}


def test_capital_assessment_forwards_fixed_monitoring_state_to_lifecycle(
    capital, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    service, database = capital
    service.run_qlib(STRATEGY_ID, CONTEXT_ID)
    result = service.assess(STRATEGY_ID, CONTEXT_ID)
    observed: dict[str, object] = {}

    def record_monitoring(
        cls,
        session,
        *,
        strategy_version_id,
        assessment_checksum,
        assessment_state,
        now,
    ):  # type: ignore[no-untyped-def]
        observed.update(
            strategy_version_id=strategy_version_id,
            assessment_checksum=assessment_checksum,
            assessment_state=assessment_state,
            now=now,
        )
        return None

    monkeypatch.setattr(
        FactorLifecycleService,
        "record_monitoring_in_session",
        classmethod(record_monitoring),
    )
    service.factor_lifecycle = object()  # type: ignore[assignment]
    with database.session_factory.begin() as session:
        assessment = session.get(CapitalReadinessAssessmentORM, result["id"])
        assert assessment is not None
        service._record_assessment_event(session, assessment)  # noqa: SLF001

    assert observed["strategy_version_id"] == STRATEGY_ID
    assert observed["assessment_checksum"] == result["checksum"]
    assert observed["assessment_state"] == "blocked"


def test_private_research_license_attestations_are_auditable_and_remove_only_exact_sources(
    capital,
) -> None:  # type: ignore[no-untyped-def]
    service, database = capital
    providers = (
        "in-memory-corporate-actions",
        "in-memory-market-data",
        "in-memory-membership",
        "in-memory-spy",
    )
    records = []
    for provider in providers:
        first = service.record_data_license_attestation(
            provider=provider,
            terms_url=f"https://licenses.example/{provider}",
            document_checksum="a" * 64,
            expires_at=datetime(2027, 8, 20, 8, tzinfo=UTC),
            private_research_permitted=True,
        )
        second = service.record_data_license_attestation(
            provider=provider,
            terms_url=f"https://licenses.example/{provider}",
            document_checksum="a" * 64,
            expires_at=datetime(2027, 8, 20, 8, tzinfo=UTC),
            private_research_permitted=True,
        )
        assert first == second
        records.append(first)

    result = service.assess(STRATEGY_ID, CONTEXT_ID)

    policy = result["inputs"]["policy_inputs"]
    licenses = result["inputs"]["data_licenses"]
    assert "provider_license_unverified" not in policy["unresolved_warnings"]
    assert licenses["required_providers"] == list(providers)
    assert licenses["missing_providers"] == []
    assert licenses["attestation_ids"] == sorted(item["id"] for item in records)
    with database.session_factory() as session:
        assert len(tuple(session.scalars(select(DataLicenseAttestationORM)))) == 4


@pytest.mark.parametrize(
    ("terms_url", "document_checksum", "expires_at", "permitted"),
    [
        ("http://licenses.example/terms", "a" * 64, datetime(2027, 1, 1, tzinfo=UTC), True),
        (
            "https://licenses.example/terms?" + "to" + "ken=x",
            "a" * 64,
            datetime(2027, 1, 1, tzinfo=UTC),
            True,
        ),
        ("https://licenses.example/terms", "A" * 64, datetime(2027, 1, 1, tzinfo=UTC), True),
        ("https://licenses.example/terms", "a" * 64, datetime(2026, 8, 20, 8, tzinfo=UTC), True),
        ("https://licenses.example/terms", "a" * 64, datetime(2027, 1, 1, tzinfo=UTC), False),
    ],
)
def test_license_attestation_rejects_unsafe_or_non_permissive_claims(
    capital, terms_url, document_checksum, expires_at, permitted
) -> None:  # type: ignore[no-untyped-def]
    service, _ = capital
    with pytest.raises(ValueError):
        service.record_data_license_attestation(
            provider="in-memory-market-data",
            terms_url=terms_url,
            document_checksum=document_checksum,
            expires_at=expires_at,
            private_research_permitted=permitted,
        )


def test_capital_reference_rejects_non_live_evidence(capital) -> None:  # type: ignore[no-untyped-def]
    service, _ = capital
    service.evidence_repository = _Evidence(
        _bundle(vwap=False, corporate_actions="unavailable", mode="test")
    )

    with pytest.raises(ValueError, match="LIVE evidence"):
        service.assess(STRATEGY_ID, CONTEXT_ID)


def test_user_confirmed_execution_observation_is_bound_and_idempotent(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    signal_created_at = datetime(2026, 8, 20, 21, tzinfo=UTC)
    executed_at = datetime(2026, 8, 21, 14, tzinfo=UTC)
    manifest = {"schema_version": 1, "mode": "live"}
    snapshot_checksum = canonical_checksum(manifest)
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id="snapshot-execution",
                mode="live",
                state="fresh",
                latest_session=date(2026, 8, 20),
                manifest_json=manifest,
                checksum=snapshot_checksum,
                active=False,
                created_at=signal_created_at,
            )
        )
        session.add(
            SignalBatchORM(
                id="batch-execution",
                batch_key="8" * 64,
                strategy="price-baseline-v2",
                strategy_version_id=BASELINE_ID,
                session=date(2026, 8, 20),
                snapshot_id="snapshot-execution",
                mode="live",
                parameters_checksum="9" * 64,
                created_at=signal_created_at,
            )
        )
        session.add(
            SignalORM(
                id="signal-execution",
                batch_id="batch-execution",
                ticker="AAPL",
                rank=1,
                score=1.0,
                action="add",
                reasons_json=["正式策略调仓研究候选"],
                reference_price=100.0,
            )
        )
    service = CapitalReferenceService(
        database,
        _Evidence(None),
        tmp_path / "capital-artifacts",
        clock=lambda: executed_at,
    )

    first = service.record_execution_observation(
        strategy_version_id=BASELINE_ID,
        signal_id="signal-execution",
        executed_at=executed_at,
        shares=10,
        fill_price=100.12,
        fees=1.0,
    )
    second = service.record_execution_observation(
        strategy_version_id=BASELINE_ID,
        signal_id="signal-execution",
        executed_at=executed_at,
        shares=10,
        fill_price=100.12,
        fees=1.0,
    )

    assert first == second
    assert first["reference_price"] == 100.0
    assert first["source"] == "user_confirmed"
    with pytest.raises(ValueError, match="calibration window"):
        service.record_execution_observation(
            strategy_version_id=BASELINE_ID,
            signal_id="signal-execution",
            executed_at=datetime(2026, 8, 24, 14, tzinfo=UTC),
            shares=10,
            fill_price=100.12,
            fees=1.0,
        )
    with database.session_factory() as session:
        assert len(tuple(session.scalars(select(ExecutionObservationORM)))) == 1

    calendar = TradingCalendar()
    outcome_session = date(2026, 8, 20)
    for _ in range(20):
        outcome_session = calendar.next_session(outcome_session)
    with database.session_factory.begin() as session:
        session.add(
            SignalORM(
                id="signal-execution-2",
                batch_id="batch-execution",
                ticker="MSFT",
                rank=2,
                score=0.9,
                action="add",
                reasons_json=["正式策略调仓研究候选"],
                reference_price=200.0,
            )
        )
        session.add_all(
            [
                SignalOutcomeORM(
                    id="outcome-execution-1",
                    signal_id="signal-execution",
                    horizon=20,
                    outcome_session=outcome_session,
                    return_value=0.03,
                    reference_price=100.0,
                    benchmark_return=0.01,
                    snapshot_id="snapshot-execution",
                    created_at=executed_at,
                ),
                SignalOutcomeORM(
                    id="outcome-execution-2",
                    signal_id="signal-execution-2",
                    horizon=20,
                    outcome_session=outcome_session,
                    return_value=0.05,
                    reference_price=200.0,
                    benchmark_return=0.01,
                    snapshot_id="snapshot-execution",
                    created_at=executed_at,
                ),
            ]
        )
    with database.session_factory() as session:
        shadow = CapitalReferenceService._shadow_evidence(session, BASELINE_ID)  # noqa: SLF001
    assert shadow["formula"] == "live-rebalance-active-return-shadow-v1"
    assert shadow["observations"] == 1
    assert shadow["tracking_error"] == pytest.approx(0.03)
    database.engine.dispose()
