from __future__ import annotations

import re
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date

import pandas as pd

_COLUMNS = ["effective_date", "ticker", "source", "version", "checksum"]
_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class UniverseCoverage:
    effective_date_count: int
    expected_ticker_dates: int
    available_ticker_dates: int
    ratio: float
    missing_tickers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PointInTimeUniverseCoverage:
    expected_pairs: int
    available_pairs: int
    ratio: float
    missing_pairs: tuple[tuple[date, str], ...]
    exited_tickers: tuple[str, ...]


def _ticker(value: object) -> str:
    ticker = str(value).strip().upper().replace(".", "-")
    if not ticker:
        raise ValueError("historical universe ticker must be nonblank")
    return ticker


def _identity(source: object, version: object, checksum: object) -> tuple[str, str, str]:
    values = (str(source).strip(), str(version).strip(), str(checksum).strip())
    if not values[0] or not values[1] or _CHECKSUM.fullmatch(values[2]) is None:
        raise ValueError("historical universe identity is invalid")
    return values


def membership_frame(
    history: Mapping[date, AbstractSet[str]],
    *,
    source: str,
    version: str,
    checksum: str,
) -> pd.DataFrame:
    identity = _identity(source, version, checksum)
    rows: list[dict[str, object]] = []
    for effective_date, tickers in history.items():
        if not isinstance(effective_date, date):
            raise ValueError("historical universe effective date is invalid")
        normalized = sorted({_ticker(ticker) for ticker in tickers})
        if not normalized:
            raise ValueError("historical universe membership must be nonempty")
        rows.extend(
            {
                "effective_date": effective_date,
                "ticker": ticker,
                "source": identity[0],
                "version": identity[1],
                "checksum": identity[2],
            }
            for ticker in normalized
        )
    if not rows:
        raise ValueError("historical universe history must be nonempty")
    return pd.DataFrame(rows, columns=_COLUMNS).sort_values(
        ["effective_date", "ticker"], ignore_index=True
    )


def membership_by_session(frame: pd.DataFrame) -> dict[date, set[str]]:
    if list(frame.columns) != _COLUMNS or frame.empty:
        raise ValueError("historical universe schema is invalid")
    identities = {
        _identity(row.source, row.version, row.checksum) for row in frame.itertuples(index=False)
    }
    if len(identities) != 1:
        raise ValueError("historical universe identity must be uniform")
    result: dict[date, set[str]] = {}
    for row in frame.itertuples(index=False):
        effective_date = pd.Timestamp(row.effective_date).date()
        result.setdefault(effective_date, set()).add(_ticker(row.ticker))
    return dict(sorted(result.items()))


def assess_membership_coverage(
    history: Mapping[date, AbstractSet[str]],
    available_tickers: AbstractSet[str],
    start: date,
    end: date,
) -> UniverseCoverage:
    available = {_ticker(ticker) for ticker in available_tickers}
    selected: dict[date, set[str]] = {}
    prior = [effective_date for effective_date in history if effective_date <= start]
    if prior:
        baseline = max(prior)
        selected[baseline] = {_ticker(ticker) for ticker in history[baseline]}
    selected.update(
        {
            effective_date: {_ticker(ticker) for ticker in tickers}
            for effective_date, tickers in history.items()
            if start < effective_date <= end
        }
    )
    expected = sum(len(tickers) for tickers in selected.values())
    present = sum(len(tickers.intersection(available)) for tickers in selected.values())
    missing = sorted(set().union(*selected.values()).difference(available)) if selected else []
    return UniverseCoverage(
        effective_date_count=len(selected),
        expected_ticker_dates=expected,
        available_ticker_dates=present,
        ratio=(present / expected if expected else 0.0),
        missing_tickers=tuple(missing),
    )


def expand_membership_by_session(
    history: Mapping[date, AbstractSet[str]],
    sessions: tuple[date, ...],
) -> dict[date, frozenset[str]]:
    changes: list[tuple[date, frozenset[str]]] = []
    for effective, tickers in history.items():
        if type(effective) is not date:
            raise ValueError("historical universe effective date is invalid")
        normalized = frozenset(_ticker(ticker) for ticker in tickers)
        if not normalized:
            raise ValueError("historical universe membership must be nonempty")
        changes.append((effective, normalized))
    changes.sort(key=lambda item: item[0])

    result: dict[date, frozenset[str]] = {}
    change_index = 0
    current: frozenset[str] | None = None
    for session in tuple(sorted(set(sessions))):
        if type(session) is not date:
            raise ValueError("historical universe session is invalid")
        while change_index < len(changes) and changes[change_index][0] <= session:
            current = changes[change_index][1]
            change_index += 1
        if current is not None:
            result[session] = current
    return result


def assess_point_in_time_price_coverage(
    history: Mapping[date, AbstractSet[str]],
    sessions: tuple[date, ...],
    available_pairs: AbstractSet[tuple[date, str]],
) -> PointInTimeUniverseCoverage:
    expanded = expand_membership_by_session(history, sessions)
    expected = {(session, ticker) for session, members in expanded.items() for ticker in members}
    normalized_available: set[tuple[date, str]] = set()
    for session, ticker in available_pairs:
        if type(session) is not date:
            raise ValueError("price coverage session is invalid")
        normalized_available.add((session, _ticker(ticker)))
    available = expected.intersection(normalized_available)
    missing = tuple(sorted(expected.difference(normalized_available)))
    latest = expanded[max(expanded)] if expanded else frozenset()
    historical = set().union(*expanded.values()) if expanded else set()
    return PointInTimeUniverseCoverage(
        expected_pairs=len(expected),
        available_pairs=len(available),
        ratio=(len(available) / len(expected) if expected else 0.0),
        missing_pairs=missing,
        exited_tickers=tuple(sorted(historical.difference(latest))),
    )
