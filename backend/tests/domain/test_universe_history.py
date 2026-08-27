from datetime import date

import pandas as pd
import pytest

from us_stock_quant.domain.universe_history import (
    assess_membership_coverage,
    assess_point_in_time_price_coverage,
    expand_membership_by_session,
    membership_by_session,
    membership_frame,
)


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
