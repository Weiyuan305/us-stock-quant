from datetime import date

import pandas as pd
import pytest

from us_stock_quant.domain.universe_history import (
    UniverseMembershipChange,
    assess_membership_coverage,
    assess_point_in_time_price_coverage,
    build_point_in_time_liquid_membership,
    expand_membership_by_session,
    membership_by_session,
    membership_frame,
    point_in_time_liquid_membership_policy,
    reconstruct_membership_history,
)


def _liquidity_bars(
    sessions: tuple[date, ...],
    symbols: tuple[str, ...],
) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "session": session,
                "ticker": symbol,
                "close": 10.0,
                "volume": float(len(symbols) - index) * 1_000.0,
            }
            for session in sessions
            for index, symbol in enumerate(symbols)
        ]
    )


def test_liquid_membership_uses_only_prior_point_in_time_members_and_prices() -> None:
    sessions = tuple(pd.bdate_range("2025-01-02", periods=25).date)
    symbols = tuple(f"S{index:03d}" for index in range(100))
    history = {
        sessions[0]: frozenset(symbols),
        sessions[22]: frozenset({*symbols[1:], "NEW"}),
    }
    bars = _liquidity_bars(sessions, symbols)
    bars.loc[
        bars["session"].eq(sessions[20]) & bars["ticker"].eq("S099"),
        "volume",
    ] = 1_000_000_000.0

    membership = build_point_in_time_liquid_membership(
        history,
        sessions,
        bars,
        target_size=5,
        lookback_sessions=20,
    )

    assert tuple(membership) == sessions[20:]
    assert membership[sessions[20]] == frozenset({"S000", "S001", "S002", "S003", "S004"})
    assert "S099" not in membership[sessions[20]]
    assert membership[sessions[22]] == frozenset({"S001", "S002", "S003", "S004", "S005"})
    assert "NEW" not in membership[sessions[22]]


def test_liquid_membership_rejects_survivor_only_price_coverage() -> None:
    sessions = tuple(pd.bdate_range("2025-01-02", periods=25).date)
    symbols = tuple(f"S{index:03d}" for index in range(100))
    survivor_only = _liquidity_bars(sessions, symbols[:10])

    with pytest.raises(ValueError, match="coverage"):
        build_point_in_time_liquid_membership(
            {sessions[0]: frozenset(symbols)},
            sessions,
            survivor_only,
            target_size=5,
            lookback_sessions=20,
        )


def test_formal_liquid_membership_requires_broad_point_in_time_observability() -> None:
    sessions = tuple(pd.bdate_range("2025-01-02", periods=25).date)
    symbols = tuple(f"S{index:03d}" for index in range(100))
    observed = _liquidity_bars(sessions, symbols[:75])
    policy = point_in_time_liquid_membership_policy()

    membership = build_point_in_time_liquid_membership(
        {sessions[0]: frozenset(symbols)},
        sessions,
        observed,
        target_size=5,
        lookback_sessions=20,
        minimum_member_coverage=float(policy["minimum_member_coverage"]),
    )

    assert policy["minimum_member_coverage"] == 0.75
    assert membership[sessions[20]] == frozenset({"S000", "S001", "S002", "S003", "S004"})


def test_liquid_membership_skips_a_prior_ranked_stock_without_a_signal_day_bar() -> None:
    sessions = tuple(pd.bdate_range("2025-01-02", periods=25).date)
    symbols = tuple(f"S{index:03d}" for index in range(100))
    bars = _liquidity_bars(sessions, symbols)
    bars = bars.loc[~(bars["session"].eq(sessions[20]) & bars["ticker"].eq("S000"))].copy()

    membership = build_point_in_time_liquid_membership(
        {sessions[0]: frozenset(symbols)},
        sessions,
        bars,
        target_size=5,
        lookback_sessions=20,
    )

    assert membership[sessions[20]] == frozenset({"S001", "S002", "S003", "S004", "S005"})
    assert "S000" in membership[sessions[21]]


def test_membership_frame_is_canonical_and_effective_dated() -> None:
    frame = membership_frame(
        {
            date(2020, 1, 2): {"BRK.B", "AAPL"},
            date(2020, 2, 3): {"AAPL", "MSFT"},
        },
        source="sp500-reference",
        version="commit-abc",
        checksum="a" * 64,
    )

    assert list(frame.columns) == [
        "effective_date",
        "ticker",
        "source",
        "version",
        "checksum",
    ]
    assert frame[["effective_date", "ticker"]].values.tolist() == [
        [date(2020, 1, 2), "AAPL"],
        [date(2020, 1, 2), "BRK-B"],
        [date(2020, 2, 3), "AAPL"],
        [date(2020, 2, 3), "MSFT"],
    ]
    assert membership_by_session(frame)[date(2020, 1, 2)] == {"AAPL", "BRK-B"}


@pytest.mark.parametrize(
    ("source", "version", "checksum"),
    [("", "commit", "a" * 64), ("source", "", "a" * 64), ("source", "commit", "bad")],
)
def test_membership_frame_rejects_invalid_identity(
    source: str, version: str, checksum: str
) -> None:
    with pytest.raises(ValueError, match="identity"):
        membership_frame(
            {date(2020, 1, 2): {"AAPL"}},
            source=source,
            version=version,
            checksum=checksum,
        )


def test_membership_by_session_rejects_mixed_identity() -> None:
    frame = pd.DataFrame(
        [
            {
                "effective_date": date(2020, 1, 2),
                "ticker": "AAPL",
                "source": "one",
                "version": "v1",
                "checksum": "a" * 64,
            },
            {
                "effective_date": date(2020, 1, 2),
                "ticker": "MSFT",
                "source": "two",
                "version": "v1",
                "checksum": "a" * 64,
            },
        ]
    )

    with pytest.raises(ValueError, match="identity"):
        membership_by_session(frame)


def test_membership_coverage_reports_missing_ticker_dates() -> None:
    history = {
        date(2020, 1, 2): {"AAPL", "OLD"},
        date(2020, 2, 3): {"AAPL", "MSFT"},
    }

    coverage = assess_membership_coverage(
        history,
        {"AAPL", "MSFT"},
        date(2020, 1, 1),
        date(2020, 12, 31),
    )

    assert coverage.effective_date_count == 2
    assert coverage.expected_ticker_dates == 4
    assert coverage.available_ticker_dates == 3
    assert coverage.ratio == pytest.approx(0.75)
    assert coverage.missing_tickers == ("OLD",)


def test_membership_coverage_includes_the_last_state_before_the_price_window() -> None:
    coverage = assess_membership_coverage(
        {date(2019, 1, 1): {"AAPL", "OLD"}},
        {"AAPL"},
        date(2020, 1, 1),
        date(2020, 12, 31),
    )

    assert coverage.effective_date_count == 1
    assert coverage.expected_ticker_dates == 2
    assert coverage.available_ticker_dates == 1
    assert coverage.missing_tickers == ("OLD",)


def test_point_in_time_coverage_counts_exited_tickers() -> None:
    history = {
        date(2020, 1, 2): {"AAPL", "OLD"},
        date(2020, 1, 6): {"AAPL", "MSFT"},
    }
    sessions = (date(2020, 1, 2), date(2020, 1, 3), date(2020, 1, 6))
    available = {
        (date(2020, 1, 2), "AAPL"),
        (date(2020, 1, 2), "OLD"),
        (date(2020, 1, 3), "AAPL"),
        (date(2020, 1, 6), "AAPL"),
        (date(2020, 1, 6), "MSFT"),
    }

    coverage = assess_point_in_time_price_coverage(history, sessions, available)

    assert coverage.expected_pairs == 6
    assert coverage.available_pairs == 5
    assert coverage.missing_pairs == ((date(2020, 1, 3), "OLD"),)
    assert coverage.exited_tickers == ("OLD",)


def test_membership_expansion_uses_only_information_effective_by_session() -> None:
    expanded = expand_membership_by_session(
        {
            date(2020, 1, 2): {"BRK.B", "OLD"},
            date(2020, 1, 6): {"BRK.B", "NEW"},
        },
        (
            date(2020, 1, 1),
            date(2020, 1, 3),
            date(2020, 1, 6),
            date(2020, 1, 3),
        ),
    )

    assert expanded == {
        date(2020, 1, 3): frozenset({"BRK-B", "OLD"}),
        date(2020, 1, 6): frozenset({"BRK-B", "NEW"}),
    }


def test_reconstruct_membership_history_undoes_changes_after_the_requested_start() -> None:
    history = reconstruct_membership_history(
        current_members={"AAPL", "MSFT", "SMCI"},
        changes=(
            UniverseMembershipChange(
                effective_date=date(2024, 3, 18),
                added="SMCI",
                removed="WHR",
            ),
        ),
        start=date(2024, 2, 29),
        end=date(2024, 3, 18),
        revision_date=date(2024, 3, 20),
    )

    assert history == {
        date(2024, 2, 29): frozenset({"AAPL", "MSFT", "WHR"}),
        date(2024, 3, 18): frozenset({"AAPL", "MSFT", "SMCI"}),
    }


def test_reconstruct_membership_history_supports_one_sided_additions_and_removals() -> None:
    history = reconstruct_membership_history(
        current_members={"AAPL", "SPIN"},
        changes=(
            UniverseMembershipChange(date(2024, 3, 1), None, "OLD"),
            UniverseMembershipChange(date(2024, 3, 4), "SPIN", None),
        ),
        start=date(2024, 2, 29),
        end=date(2024, 3, 4),
        revision_date=date(2024, 3, 20),
    )

    assert history == {
        date(2024, 2, 29): frozenset({"AAPL", "OLD"}),
        date(2024, 3, 1): frozenset({"AAPL"}),
        date(2024, 3, 4): frozenset({"AAPL", "SPIN"}),
    }


@pytest.mark.parametrize(
    "changes",
    [
        (
            UniverseMembershipChange(date(2024, 3, 18), "SMCI", "WHR"),
            UniverseMembershipChange(date(2024, 3, 18), "SMCI", "WHR"),
        ),
        (UniverseMembershipChange(date(2024, 3, 18), "SMCI", "SMCI"),),
        (UniverseMembershipChange(date(2024, 3, 18), None, None),),
        (UniverseMembershipChange(date(2024, 3, 18), "MISSING", "WHR"),),
    ],
)
def test_reconstruct_membership_history_rejects_discontinuous_changes(
    changes: tuple[UniverseMembershipChange, ...],
) -> None:
    with pytest.raises(ValueError, match="historical universe change"):
        reconstruct_membership_history(
            current_members={"AAPL", "MSFT", "SMCI"},
            changes=changes,
            start=date(2024, 2, 29),
            end=date(2024, 3, 18),
            revision_date=date(2024, 3, 20),
        )
