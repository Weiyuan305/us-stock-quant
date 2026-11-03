from __future__ import annotations

from datetime import UTC, date, datetime
from inspect import signature

import numpy as np
import pandas as pd
import pytest

from tests.support.backtest_evidence import InMemoryPortfolioBacktestEvidenceRepository
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.research_protocol import StrategyFactor, StrategyRecipe
from us_stock_quant.domain.strategy_backtest import (
    BarEvidence,
    BenchmarkInput,
    BenchmarkPoint,
    CalendarEvidence,
    CorporateAction,
    CorporateActionEvidence,
    ExecutionScenario,
    MembershipEvidence,
    PortfolioBacktester,
    PortfolioBacktestEvidenceBundle,
    SimulationBounds,
    StrategyBacktestResult,
)


def _strategy() -> StrategyRecipe:
    return StrategyRecipe.create(
        factors=(StrategyFactor("quality", 0.6, 1), StrategyFactor("risk", 0.4, -1)),
        target_size=5,
        rebalance_rule="weekly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )


def _session_close(session: date) -> datetime:
    value = TradingCalendar()._calendar.session_close(pd.Timestamp(session))  # noqa: SLF001
    return value.to_pydatetime().astimezone(UTC)


def _sessions() -> tuple[date, ...]:
    calendar = TradingCalendar()
    signal = date(2026, 7, 2)
    prior: list[date] = []
    candidate = signal
    for _ in range(21):
        candidate = calendar.previous_session(candidate)
        prior.append(candidate)
    return tuple(sorted(prior) + [signal, date(2026, 7, 6), date(2026, 7, 7)])


def _bars(sessions: tuple[date, ...], tickers: tuple[str, ...] = tuple("ABCDE")) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "session": session,
                "ticker": ticker,
                "open": 100.0 + index,
                "high": 101.0 + index,
                "low": 99.0 + index,
                "close": 100.5 + index,
                "adjusted_close": 100.5 + index,
                "volume": 1_000_000.0,
            }
            for session in sessions
            for index, ticker in enumerate(tickers)
        ]
    )


def _actions(
    frame: pd.DataFrame,
    *,
    status: str = "complete",
    actions: tuple[CorporateAction, ...] = (),
) -> CorporateActionEvidence:
    symbols = tuple(sorted(frame["ticker"].unique()))
    kwargs = {
        "source": "test-corporate-action-repository",
        "source_checksum": "c" * 64,
        "symbols": symbols,
        "start_session": min(frame["session"]),
        "end_session": max(frame["session"]),
    }
    if status == "complete":
        return CorporateActionEvidence.complete(actions=actions, **kwargs)
    return CorporateActionEvidence.unavailable(
        reason="source_does_not_publish_point_in_time_actions", **kwargs
    )


def _bar_evidence(
    frame: pd.DataFrame,
    *,
    actions: CorporateActionEvidence | None = None,
    provider: str = "northstar-live-cascade",
) -> BarEvidence:
    return BarEvidence.from_snapshot(
        frame,
        provider=provider,
        snapshot_id="snapshot-1",
        snapshot_checksum="b" * 64,
        corporate_actions=actions or _actions(frame),
    )


def _membership(sessions: tuple[date, ...], tickers: set[str]) -> MembershipEvidence:
    return MembershipEvidence.from_snapshot(
        {session: set(tickers) for session in sessions},
        available_at={session: _session_close(session) for session in sessions},
        source="test-membership-repository",
        source_checksum="d" * 64,
    )


def _benchmarks(sessions: tuple[date, ...]) -> dict[str, BenchmarkInput]:
    index = pd.Index(sessions, name="session")
    values = {
        "SPY": pd.Series(np.linspace(100, 102, len(index)), index=index),
        "QQQ": pd.Series(np.linspace(200, 204, len(index)), index=index),
        "formal_strategy": pd.Series(np.linspace(100, 101, len(index)), index=index),
    }
    return {
        name: BenchmarkInput.levels(
            series,
            available_at={session: _session_close(session) for session in sessions},
            source=f"test-{name.lower()}-repository",
            source_checksum=("e" if name == "SPY" else "f" if name == "QQQ" else "a") * 64,
            price_basis=("strategy_nav" if name == "formal_strategy" else "adjusted_close"),
        )
        for name, series in values.items()
    }


def _scores(tickers: tuple[str, ...] = tuple("ABCDE")) -> pd.DataFrame:
    signal = date(2026, 7, 2)
    return pd.DataFrame(
        [
            {
                "session": signal,
                "ticker": ticker,
                "available_at": _session_close(signal),
                "quality": float(10 - index),
                "risk": float(index),
            }
            for index, ticker in enumerate(tickers)
        ]
    )


def _run(
    *,
    bars: BarEvidence,
    membership: MembershipEvidence,
    benchmarks: dict[str, BenchmarkInput],
    scores: pd.DataFrame | None = None,
    scenario: ExecutionScenario | None = None,
    calendar: TradingCalendar | None = None,
):
    evidence = InMemoryPortfolioBacktestEvidenceRepository.from_components(
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        calendar=calendar,
    )
    return PortfolioBacktester(calendar=calendar).run(
        strategy=_strategy(),
        factor_scores=_scores() if scores is None else scores,
        evidence=evidence,
        scenario=scenario or ExecutionScenario.next_open(cost_bps=0),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
    )


def test_public_backtest_api_only_accepts_repository_bundle() -> None:
    parameters = signature(PortfolioBacktester.run).parameters

    assert "evidence" in parameters
    assert "bars" not in parameters
    assert "membership" not in parameters
    assert "benchmarks" not in parameters
    assert "verify" not in parameters
    for constructor in (
        CorporateActionEvidence.complete,
        CorporateActionEvidence.unavailable,
        BarEvidence.from_snapshot,
        MembershipEvidence.from_snapshot,
        BenchmarkInput.levels,
    ):
        assert "verify" not in signature(constructor).parameters
    for evidence_type in (
        CorporateActionEvidence,
        BarEvidence,
        MembershipEvidence,
        BenchmarkInput,
        PortfolioBacktestEvidenceBundle,
    ):
        assert "_seal" not in evidence_type.__dataclass_fields__


def test_engine_revalidates_repository_bundle_content_before_use() -> None:
    sessions = _sessions()
    frame = _bars(sessions)
    evidence = InMemoryPortfolioBacktestEvidenceRepository.from_components(
        bars=_bar_evidence(frame),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=_benchmarks(sessions),
    )
    object.__setattr__(evidence.bars, "provider", "forged-provider")

    with pytest.raises(ValueError, match="bar evidence checksum"):
        PortfolioBacktester().run(
            strategy=_strategy(),
            factor_scores=_scores(),
            evidence=evidence,
            scenario=ExecutionScenario.next_open(cost_bps=0),
            initial_cash=100_000,
        )


def test_task4_without_corporate_action_evidence_is_structured_unavailable() -> None:
    sessions = _sessions()
    frame = _bars(sessions)
    result = _run(
        bars=_bar_evidence(frame, actions=_actions(frame, status="unavailable")),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=_benchmarks(sessions),
    )

    assert result.status == "unavailable"
    assert result.reason_code == "corporate_action_evidence_unavailable"
    assert result.trades == ()


def test_corporate_actions_are_accounting_events_effective_no_later_than_ex_open() -> None:
    calendar = TradingCalendar()
    sessions = _sessions()
    frame = _bars(sessions)
    ex_session = date(2026, 7, 6)
    common = {
        "ticker": "A",
        "ex_session": ex_session,
        "record_session": date(2026, 7, 2),
        "ratio": 2.0,
    }

    evidence = _actions(
        frame,
        actions=(
            CorporateAction.split(
                available_at=calendar.session_open(ex_session),
                **common,
            ),
        ),
    )

    assert evidence.actions[0].available_at == calendar.session_open(ex_session)
    with pytest.raises(ValueError, match="effective by the ex-session open"):
        _actions(
            frame,
            actions=(
                CorporateAction.split(
                    available_at=calendar.session_close(ex_session),
                    **common,
                ),
            ),
        )


def test_unavailable_bundle_still_rejects_invalid_or_unbounded_score_frames() -> None:
    sessions = _sessions()
    frame = _bars(sessions)
    evidence = InMemoryPortfolioBacktestEvidenceRepository.from_components(
        bars=_bar_evidence(frame, actions=_actions(frame, status="unavailable")),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=_benchmarks(sessions),
    )
    common = {
        "strategy": _strategy(),
        "evidence": evidence,
        "scenario": ExecutionScenario.next_open(cost_bps=0),
        "initial_cash": 100_000,
    }

    with pytest.raises(ValueError, match="resource limit"):
        PortfolioBacktester(max_rows=1).run(factor_scores=_scores(), **common)

    nonstring = _scores().rename(columns={"risk": 7})
    with pytest.raises(ValueError, match="column names must be strings"):
        PortfolioBacktester().run(factor_scores=nonstring, **common)

    duplicate = pd.concat([_scores(), _scores().iloc[[0]]], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate factor score"):
        PortfolioBacktester().run(factor_scores=duplicate, **common)

    nonfinite = _scores()
    nonfinite.loc[0, "quality"] = np.inf
    with pytest.raises(ValueError, match="finite values or null"):
        PortfolioBacktester().run(factor_scores=nonfinite, **common)

    naive = _scores()
    naive["available_at"] = naive["available_at"].astype(object)
    naive.loc[0, "available_at"] = datetime(2026, 7, 2, 20)
    with pytest.raises(ValueError, match="timezone-aware"):
        PortfolioBacktester().run(factor_scores=naive, **common)

    attributed = _scores()
    attributed.attrs["unbounded"] = "x" * 1_000_000
    with pytest.raises(ValueError, match="attrs"):
        PortfolioBacktester().run(factor_scores=attributed, **common)

    class DifferentCalendar(TradingCalendar):
        @property
        def evidence_version(self) -> str:
            return "different-calendar-authority"

    with pytest.raises(ValueError, match="calendar evidence"):
        PortfolioBacktester(calendar=DifferentCalendar()).run(
            factor_scores=_scores(),
            **common,
        )


def test_one_surviving_name_keeps_one_target_slot_and_remaining_cash() -> None:
    sessions = _sessions()
    frame = _bars(sessions)
    scores = _scores()
    scores.loc[scores["ticker"] != "A", "quality"] = np.nan

    result = _run(
        bars=_bar_evidence(frame),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=_benchmarks(sessions),
        scores=scores,
    )

    valued = [point for point in result.daily if point.nav is not None]
    assert valued
    assert all(dict(point.weights).get("A", 0.0) <= 0.2 + 1e-12 for point in valued)
    assert all((point.cash_weight or 0.0) >= 0.79 for point in valued)
    assert {item.code for item in result.rejections} == {"missing_factor_score"}


def test_equal_weight_uses_previous_membership_and_stays_null_after_gap() -> None:
    sessions = _sessions()
    axis = (date(2026, 7, 6), date(2026, 7, 7))
    frame = _bars(sessions)
    frame = frame.loc[~(frame["session"].eq(axis[1]) & frame["ticker"].eq("B"))].reset_index(
        drop=True
    )
    members = {session: set("ABCDE") for session in sessions}
    members[axis[0]] = {"A"}
    members[axis[1]] = {"B"}
    membership = MembershipEvidence.from_snapshot(
        members,
        available_at={session: _session_close(session) for session in sessions},
        source="test-membership-repository",
        source_checksum="d" * 64,
    )

    result = _run(
        bars=_bar_evidence(frame),
        membership=membership,
        benchmarks=_benchmarks(sessions),
    )
    equal = dict(result.benchmarks)["equal_weight_universe"]

    assert equal[0].value == pytest.approx(1.0)
    assert equal[1].value is not None
    assert equal[1].reason is None

    missing_previous = dict(members)
    missing_previous.pop(axis[0])
    missing_membership = MembershipEvidence.from_snapshot(
        missing_previous,
        available_at={session: _session_close(session) for session in missing_previous},
        source="test-membership-repository",
        source_checksum="d" * 64,
    )
    unavailable = _run(
        bars=_bar_evidence(frame),
        membership=missing_membership,
        benchmarks=_benchmarks(sessions),
    )
    missing_equal = dict(unavailable.benchmarks)["equal_weight_universe"]
    assert missing_equal[0].value is None
    assert missing_equal[0].reason == "missing_membership"
    assert missing_equal[1].value is None
    assert missing_equal[1].reason == "benchmark_path_unavailable"


def test_benchmark_point_and_inputs_are_typed_and_reasoned() -> None:
    with pytest.raises(ValueError, match="reason"):
        BenchmarkPoint(date(2026, 7, 6), None, "unavailable", None)
    with pytest.raises(ValueError, match="reason"):
        BenchmarkPoint(date(2026, 7, 6), 1.0, "valued", "missing_benchmark_level")

    sessions = _sessions()
    with pytest.raises(ValueError, match="repository-produced"):
        PortfolioBacktester().run(
            strategy=_strategy(),
            factor_scores=_scores(),
            evidence={name: item.to_series() for name, item in _benchmarks(sessions).items()},  # type: ignore[arg-type]
            scenario=ExecutionScenario.next_open(cost_bps=0),
            initial_cash=100_000,
        )


def test_untrusted_vwap_and_nonstring_extra_column_fail_closed() -> None:
    sessions = _sessions()
    frame = _bars(sessions)
    frame["vwap"] = frame["open"]
    frame.attrs["vwap_provider"] = "x"
    with pytest.raises(ValueError, match="repository-produced"):
        PortfolioBacktester().run(
            strategy=_strategy(),
            factor_scores=_scores(),
            evidence=frame,  # type: ignore[arg-type]
            scenario=ExecutionScenario.next_vwap(cost_bps=0),
            initial_cash=100_000,
        )
    with pytest.raises(ValueError, match="VWAP evidence"):
        _bar_evidence(frame)

    invalid = _bars(sessions)
    invalid[1] = 1
    with pytest.raises(ValueError, match="column names must be strings"):
        _bar_evidence(invalid)


class _VersionedCalendar(TradingCalendar):
    def __init__(self, version: str) -> None:
        self._version = version

    @property
    def evidence_version(self) -> str:
        return self._version


def test_calendar_materialization_and_version_are_checksum_bound() -> None:
    sessions = _sessions()
    bounds = SimulationBounds(date(2026, 7, 6), date(2026, 7, 7))
    first = CalendarEvidence.from_calendar(_VersionedCalendar("calendar-v1"), bounds)
    second = CalendarEvidence.from_calendar(_VersionedCalendar("calendar-v2"), bounds)

    assert first.sessions == second.sessions
    assert first.checksum != second.checksum

    frame = _bars(sessions)
    common = {
        "bars": _bar_evidence(frame),
        "membership": _membership(sessions, set("ABCDE")),
        "benchmarks": _benchmarks(sessions),
    }
    result_v1 = _run(calendar=_VersionedCalendar("calendar-v1"), **common)
    result_v2 = _run(calendar=_VersionedCalendar("calendar-v2"), **common)
    assert result_v1.trades == result_v2.trades
    assert result_v1.input_checksum != result_v2.input_checksum


def test_benchmark_reason_and_source_manifest_are_checksum_bound() -> None:
    point_a = BenchmarkPoint(date(2026, 7, 6), None, "unavailable", "missing_benchmark_level")
    point_b = BenchmarkPoint(date(2026, 7, 6), None, "unavailable", "missing_membership")
    common = {
        "strategy": _strategy(),
        "scenario": ExecutionScenario.next_open(cost_bps=0),
        "daily": (),
        "trades": (),
        "rejections": (),
        "input_checksum": "1" * 64,
    }
    first = StrategyBacktestResult.create(benchmarks=(("SPY", (point_a,)),), **common)
    second = StrategyBacktestResult.create(benchmarks=(("SPY", (point_b,)),), **common)
    assert first.checksum != second.checksum

    sessions = _sessions()
    frame = _bars(sessions)
    baseline = _benchmarks(sessions)
    changed = dict(baseline)
    changed["SPY"] = BenchmarkInput.levels(
        baseline["SPY"].to_series(),
        available_at={session: _session_close(session) for session in sessions},
        source="different-spy-repository",
        source_checksum="9" * 64,
        price_basis="adjusted_close",
    )
    first_result = _run(
        bars=_bar_evidence(frame),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=baseline,
    )
    changed_result = _run(
        bars=_bar_evidence(frame),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=changed,
    )
    assert first_result.trades == changed_result.trades
    assert first_result.input_checksum != changed_result.input_checksum


def test_split_dividend_and_adv_share_basis_are_coherent() -> None:
    calendar = TradingCalendar()
    first_signal = date(2026, 6, 26)
    second_signal = date(2026, 7, 2)
    prior: list[date] = []
    candidate = first_signal
    for _ in range(21):
        candidate = calendar.previous_session(candidate)
        prior.append(candidate)
    sessions = tuple(
        sorted(prior)
        + [
            first_signal,
            date(2026, 6, 29),
            date(2026, 6, 30),
            date(2026, 7, 1),
            second_signal,
            date(2026, 7, 6),
            date(2026, 7, 7),
        ]
    )
    rows: list[dict[str, object]] = []
    for session in sessions:
        split = session >= date(2026, 7, 6)
        rows.extend(
            [
                {
                    "session": session,
                    "ticker": "A",
                    "open": 100.0 if split else 400.0,
                    "high": 101.0 if split else 404.0,
                    "low": 99.0 if split else 396.0,
                    "close": 100.0 if split else 400.0,
                    "adjusted_close": 100.0,
                    "volume": 400_000.0 if split else 100_000.0,
                },
                {
                    "session": session,
                    "ticker": "B",
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.0,
                    "adjusted_close": 100.0,
                    "volume": 400_000.0,
                },
            ]
        )
    frame = pd.DataFrame(rows)
    actions = (
        CorporateAction.split(
            ticker="A",
            ex_session=date(2026, 7, 6),
            record_session=second_signal,
            available_at=_session_close(second_signal),
            ratio=4.0,
        ),
        CorporateAction.cash_dividend(
            ticker="A",
            ex_session=date(2026, 7, 6),
            record_session=second_signal,
            available_at=_session_close(second_signal),
            cash_per_share=1.0,
        ),
    )
    action_evidence = _actions(frame, actions=actions)
    scores = pd.DataFrame(
        [
            {
                "session": session,
                "ticker": ticker,
                "available_at": _session_close(session),
                "quality": (
                    np.nan
                    if session == second_signal and ticker == "A"
                    else 10.0
                    if (session == first_signal and ticker == "A")
                    or (session == second_signal and ticker == "B")
                    else 0.0
                ),
                "risk": 0.0,
            }
            for session in (first_signal, second_signal)
            for ticker in ("A", "B")
        ]
    )
    memberships = {session: {"A", "B"} for session in sessions}
    memberships[first_signal] = {"A"}
    membership = MembershipEvidence.from_snapshot(
        memberships,
        available_at={session: _session_close(session) for session in sessions},
        source="test-membership-repository",
        source_checksum="d" * 64,
    )

    evidence = InMemoryPortfolioBacktestEvidenceRepository.from_components(
        bars=_bar_evidence(frame, actions=action_evidence),
        membership=membership,
        benchmarks=_benchmarks(sessions),
    )
    result = PortfolioBacktester().run(
        strategy=_strategy(),
        factor_scores=scores,
        evidence=evidence,
        scenario=ExecutionScenario.next_open(cost_bps=0),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 6, 29), date(2026, 7, 7)),
    )

    split_application = next(item for item in result.corporate_actions if item.kind == "split")
    dividend_application = next(
        item for item in result.corporate_actions if item.kind == "cash_dividend"
    )
    split_sale = next(
        item for item in result.trades if item.ticker == "A" and item.session == date(2026, 7, 6)
    )
    assert split_application.shares_delta == pytest.approx(150.0)
    assert split_application.cost_basis_after == pytest.approx(100.0)
    assert dividend_application.cash_delta == pytest.approx(200.0)
    assert split_sale.shares == pytest.approx(-200.0)
    assert split_sale.adv_shares == pytest.approx(400_000.0)
    assert result.daily[-1].nav == pytest.approx(100_200.0)
    equal = dict(result.benchmarks)["equal_weight_universe"]
    by_session = {point.session: point for point in equal}
    assert by_session[date(2026, 7, 6)].value / by_session[second_signal].value == pytest.approx(
        1.005
    )


def _split_entitlement_result(initial_cash: float, ratio: float) -> StrategyBacktestResult:
    calendar = TradingCalendar()
    signal = date(2026, 6, 26)
    execution = date(2026, 6, 29)
    ex_session = date(2026, 6, 30)
    prior: list[date] = []
    candidate = signal
    for _ in range(21):
        candidate = calendar.previous_session(candidate)
        prior.append(candidate)
    sessions = tuple(sorted(prior) + [signal, execution, ex_session])
    frame = pd.DataFrame(
        [
            {
                "session": session,
                "ticker": ticker,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "adjusted_close": 100.0,
                "volume": 1_000_000.0,
            }
            for session in sessions
            for ticker in tuple("ABCDE")
        ]
    )
    action = CorporateAction.split(
        ticker="A",
        ex_session=ex_session,
        record_session=execution,
        available_at=_session_close(execution),
        ratio=ratio,
    )
    scores = _scores()
    scores["session"] = signal
    scores["available_at"] = _session_close(signal)

    evidence = InMemoryPortfolioBacktestEvidenceRepository.from_components(
        bars=_bar_evidence(frame, actions=_actions(frame, actions=(action,))),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=_benchmarks(sessions),
    )
    return PortfolioBacktester().run(
        strategy=_strategy(),
        factor_scores=scores,
        evidence=evidence,
        scenario=ExecutionScenario.next_open(cost_bps=0),
        initial_cash=initial_cash,
        simulation_bounds=SimulationBounds(execution, ex_session),
    )


@pytest.mark.parametrize(
    ("initial_cash", "ratio", "shares_after"),
    ((50_000.0, 0.1, 10.0), (1_000.0, 1.5, 3.0)),
)
def test_split_accepts_integer_actual_entitlement(
    initial_cash: float,
    ratio: float,
    shares_after: float,
) -> None:
    result = _split_entitlement_result(initial_cash, ratio)

    assert result.status == "completed"
    split = next(item for item in result.corporate_actions if item.kind == "split")
    assert dict(result.daily[-1].holdings)["A"] == pytest.approx(shares_after)
    assert split.shares_delta == pytest.approx(shares_after - initial_cash / 500.0)


def test_fractional_actual_split_entitlement_is_structured_unavailable() -> None:
    result = _split_entitlement_result(1_000.0, 0.1)

    assert result.status == "unavailable"
    assert result.reason_code == "fractional_split_entitlement_unavailable"
    assert result.corporate_actions == ()


def test_fractional_split_on_unheld_symbol_is_ignored() -> None:
    sessions = _sessions()
    frame = pd.concat(
        [
            _bars(sessions),
            _bars(sessions, ("Z",)),
        ],
        ignore_index=True,
    )
    action = CorporateAction.split(
        ticker="Z",
        ex_session=date(2026, 7, 6),
        record_session=date(2026, 7, 2),
        available_at=_session_close(date(2026, 7, 2)),
        ratio=1.5,
    )

    result = _run(
        bars=_bar_evidence(frame, actions=_actions(frame, actions=(action,))),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=_benchmarks(sessions),
    )

    assert result.status == "completed"
    assert all(item.ticker != "Z" for item in result.corporate_actions)


def test_fractional_split_outside_simulation_bounds_is_ignored() -> None:
    sessions = (*_sessions(), date(2026, 7, 8))
    frame = _bars(sessions)
    action = CorporateAction.split(
        ticker="A",
        ex_session=date(2026, 7, 8),
        record_session=date(2026, 7, 7),
        available_at=_session_close(date(2026, 7, 7)),
        ratio=1.5,
    )

    result = _run(
        bars=_bar_evidence(frame, actions=_actions(frame, actions=(action,))),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=_benchmarks(sessions),
    )

    assert result.status == "completed"
    assert all(item.session <= date(2026, 7, 7) for item in result.corporate_actions)


def _pending_reverse_split_result(*, whole_shares: bool) -> StrategyBacktestResult:
    calendar = TradingCalendar()
    signal = date(2026, 6, 26)
    execution = date(2026, 6, 29)
    prior: list[date] = []
    candidate = signal
    for _ in range(21):
        candidate = calendar.previous_session(candidate)
        prior.append(candidate)
    sessions = tuple(sorted(prior) + [signal, execution])
    frame = _bars(sessions)
    action = CorporateAction.split(
        ticker="A",
        ex_session=execution,
        record_session=signal,
        available_at=_session_close(signal),
        ratio=0.001,
    )
    scores = _scores()
    scores["session"] = signal
    scores["available_at"] = _session_close(signal)
    evidence = InMemoryPortfolioBacktestEvidenceRepository.from_components(
        bars=_bar_evidence(frame, actions=_actions(frame, actions=(action,))),
        membership=_membership(sessions, set("ABCDE")),
        benchmarks=_benchmarks(sessions),
    )
    return PortfolioBacktester().run(
        strategy=_strategy(),
        factor_scores=scores,
        evidence=evidence,
        scenario=ExecutionScenario.next_open(cost_bps=0, whole_shares=whole_shares),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(execution, execution),
    )


def test_pending_reverse_split_fractional_target_fails_closed_for_whole_shares() -> None:
    result = _pending_reverse_split_result(whole_shares=True)

    assert result.status == "unavailable"
    assert result.reason_code == "fractional_split_entitlement_unavailable"
    assert result.trades == ()
    assert result.corporate_actions == ()


def test_pending_reverse_split_keeps_exact_fractional_basis_when_policy_allows_it() -> None:
    result = _pending_reverse_split_result(whole_shares=False)

    assert result.status == "completed"
    split_trade = next(item for item in result.trades if item.ticker == "A")
    assert split_trade.shares == pytest.approx(100_000 * 0.2 / 100.5 * 0.001)
