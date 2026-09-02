from __future__ import annotations

import re
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date
from math import ceil, isfinite

import pandas as pd

_COLUMNS = ["effective_date", "ticker", "source", "version", "checksum"]
_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")
POINT_IN_TIME_TARGET_SIZE = 60
POINT_IN_TIME_LOOKBACK_SESSIONS = 63
POINT_IN_TIME_MINIMUM_OBSERVATION_RATIO = 0.8
POINT_IN_TIME_MINIMUM_MEMBER_COVERAGE = 0.75


def point_in_time_liquid_membership_policy() -> dict[str, object]:
    return {
        "method": "trailing_median_dollar_volume",
        "target_size": POINT_IN_TIME_TARGET_SIZE,
        "lookback_sessions": POINT_IN_TIME_LOOKBACK_SESSIONS,
        "minimum_observation_ratio": POINT_IN_TIME_MINIMUM_OBSERVATION_RATIO,
        "minimum_member_coverage": POINT_IN_TIME_MINIMUM_MEMBER_COVERAGE,
        "information_lag_sessions": 1,
    }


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


@dataclass(frozen=True, slots=True)
class UniverseMembershipChange:
    effective_date: date
    added: str | None
    removed: str | None


def _ticker(value: object) -> str:
    ticker = str(value).strip().upper().replace(".", "-")
    if not ticker:
        raise ValueError("historical universe ticker must be nonblank")
    return ticker


def _optional_ticker(value: object) -> str | None:
    return None if value is None else _ticker(value)


def _identity(source: object, version: object, checksum: object) -> tuple[str, str, str]:
    values = (str(source).strip(), str(version).strip(), str(checksum).strip())
    if not values[0] or not values[1] or _CHECKSUM.fullmatch(values[2]) is None:
        raise ValueError("historical universe identity is invalid")
    return values


def reconstruct_membership_history(
    *,
    current_members: AbstractSet[str],
    changes: tuple[UniverseMembershipChange, ...],
    start: date,
    end: date,
    revision_date: date,
) -> dict[date, frozenset[str]]:
    if type(start) is not date or type(end) is not date or type(revision_date) is not date:
        raise ValueError("historical universe change window is invalid")
    if start > end or end > revision_date:
        raise ValueError("historical universe change window is invalid")
    current = {_ticker(ticker) for ticker in current_members}
    if not current:
        raise ValueError("historical universe change baseline is empty")

    normalized: list[UniverseMembershipChange] = []
    identities: set[tuple[date, str | None, str | None]] = set()
    touched: set[tuple[date, str]] = set()
    for change in changes:
        if not isinstance(change, UniverseMembershipChange):
            raise ValueError("historical universe change is invalid")
        effective_date = change.effective_date
        added = _optional_ticker(change.added)
        removed = _optional_ticker(change.removed)
        identity = (effective_date, added, removed)
        touched_symbols = tuple(ticker for ticker in (added, removed) if ticker is not None)
        if (
            type(effective_date) is not date
            or effective_date > revision_date
            or not touched_symbols
            or (added is not None and added == removed)
            or identity in identities
            or any((effective_date, ticker) in touched for ticker in touched_symbols)
        ):
            raise ValueError("historical universe change is invalid")
        identities.add(identity)
        touched.update((effective_date, ticker) for ticker in touched_symbols)
        normalized.append(UniverseMembershipChange(effective_date, added, removed))

    ordered = tuple(sorted(normalized, key=lambda item: item.effective_date))
    baseline = set(current)
    for change in reversed(ordered):
        if change.effective_date <= start:
            continue
        if (change.added is not None and change.added not in baseline) or (
            change.removed is not None and change.removed in baseline
        ):
            raise ValueError("historical universe change is discontinuous")
        if change.added is not None:
            baseline.remove(change.added)
        if change.removed is not None:
            baseline.add(change.removed)

    history: dict[date, frozenset[str]] = {start: frozenset(baseline)}
    evolving = set(baseline)
    for change in ordered:
        if not start < change.effective_date <= end:
            continue
        if (change.removed is not None and change.removed not in evolving) or (
            change.added is not None and change.added in evolving
        ):
            raise ValueError("historical universe change is discontinuous")
        if change.removed is not None:
            evolving.remove(change.removed)
        if change.added is not None:
            evolving.add(change.added)
        history[change.effective_date] = frozenset(evolving)
    return history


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


def build_point_in_time_liquid_membership(
    history: Mapping[date, AbstractSet[str]],
    sessions: tuple[date, ...],
    bars: pd.DataFrame,
    *,
    target_size: int = 60,
    lookback_sessions: int = 63,
    minimum_observation_ratio: float = 0.8,
    minimum_member_coverage: float = 0.95,
) -> dict[date, frozenset[str]]:
    """Select a bounded historical universe using only prices known before each session."""

    if (
        not isinstance(sessions, tuple)
        or sessions != tuple(sorted(set(sessions)))
        or len(sessions) <= lookback_sessions
        or type(target_size) is not int
        or target_size < 2
        or type(lookback_sessions) is not int
        or lookback_sessions < 2
        or type(minimum_observation_ratio) is not float
        or not 0 < minimum_observation_ratio <= 1
        or type(minimum_member_coverage) is not float
        or not 0 < minimum_member_coverage <= 1
    ):
        raise ValueError("point-in-time liquid membership policy is invalid")
    required = {"session", "ticker", "close", "volume"}
    if not isinstance(bars, pd.DataFrame) or not required <= set(bars):
        raise ValueError("point-in-time liquid membership bars are invalid")

    expanded = expand_membership_by_session(history, sessions)
    if any(session not in expanded for session in sessions):
        raise ValueError("point-in-time liquid membership history is incomplete")
    observed = bars.loc[:, ["session", "ticker", "close", "volume"]].copy()
    observed["session"] = pd.to_datetime(observed["session"], errors="raise").dt.date
    observed["ticker"] = observed["ticker"].map(_ticker)
    observed["close"] = pd.to_numeric(observed["close"], errors="coerce")
    observed["volume"] = pd.to_numeric(observed["volume"], errors="coerce")
    if (
        observed.duplicated(["session", "ticker"]).any()
        or observed["close"].map(lambda value: not isfinite(float(value))).any()
        or observed["volume"].map(lambda value: not isfinite(float(value))).any()
        or observed["close"].le(0).any()
        or observed["volume"].lt(0).any()
    ):
        raise ValueError("point-in-time liquid membership bars are invalid")
    observed = observed.loc[observed["session"].isin(sessions)].copy()
    observed["dollar_volume"] = observed["close"] * observed["volume"]
    minimum_observations = ceil(lookback_sessions * minimum_observation_ratio)
    dollar_volume = (
        observed.pivot(index="session", columns="ticker", values="dollar_volume")
        .reindex(sessions)
        .sort_index(axis=1)
    )
    prior_counts = dollar_volume.notna().rolling(lookback_sessions, min_periods=1).sum().shift(1)
    prior_medians = dollar_volume.rolling(lookback_sessions, min_periods=1).median().shift(1)
    signal_observed = dollar_volume.notna()
    observed_tickers = set(dollar_volume.columns.astype(str))

    selected: dict[date, frozenset[str]] = {}
    for offset in range(lookback_sessions, len(sessions)):
        session = sessions[offset]
        prior_sessions = sessions[offset - lookback_sessions : offset]
        mature_members = expanded[session].intersection(expanded[prior_sessions[0]])
        if len(mature_members) < target_size:
            raise ValueError("point-in-time liquid membership has too few mature members")
        mature_observed = sorted(mature_members.intersection(observed_tickers))
        counts = prior_counts.loc[session, mature_observed]
        signal_day_observed = set(signal_observed.columns[signal_observed.loc[session]].astype(str))
        eligible = sorted(
            set(counts.loc[counts.ge(minimum_observations)].index.astype(str)).intersection(
                signal_day_observed
            )
        )
        if len(eligible) / len(mature_members) < minimum_member_coverage:
            raise ValueError("point-in-time liquid membership price coverage is incomplete")
        if len(eligible) < target_size:
            raise ValueError("point-in-time liquid membership has too few eligible members")
        scores = prior_medians.loc[session, eligible]
        ranked = sorted(eligible, key=lambda ticker: (-float(scores[ticker]), ticker))
        selected[session] = frozenset(ranked[:target_size])
    return selected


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
