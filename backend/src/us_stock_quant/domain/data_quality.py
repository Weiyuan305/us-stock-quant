from __future__ import annotations

from datetime import date

import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.errors import ModeMismatchError
from us_stock_quant.domain.models import (
    DataIssue,
    DataMode,
    DataState,
    QualityAssessment,
    SnapshotRef,
)


def classify_freshness(
    expected_latest: date,
    available_latest: date,
    calendar: TradingCalendar | None = None,
) -> DataState:
    if available_latest > expected_latest:
        return DataState.FRESH
    distance = (calendar or TradingCalendar()).session_distance(available_latest, expected_latest)
    if distance == 0:
        return DataState.FRESH
    if distance <= 3:
        return DataState.STALE
    return DataState.BLOCKED


def assess_price_series(
    frame: pd.DataFrame,
    *,
    expected_sessions: int,
    minimum_sessions: int = 252,
    minimum_coverage: float = 0.7,
) -> QualityAssessment:
    issues: list[DataIssue] = []
    valid_sessions = len(frame)
    coverage = min(1.0, valid_sessions / expected_sessions) if expected_sessions > 0 else 0.0

    if "session" not in frame:
        issues.append(DataIssue("missing_session", "session column is required"))
    else:
        parsed = pd.to_datetime(frame["session"], errors="coerce")
        if parsed.isna().any():
            issues.append(DataIssue("invalid_session", "one or more sessions are invalid"))
        if parsed.duplicated().any():
            issues.append(DataIssue("duplicate_session", "duplicate trading sessions found"))
        if not parsed.is_monotonic_increasing:
            issues.append(DataIssue("non_monotonic_session", "sessions must be increasing"))

    required = {"open", "high", "low", "close", "adj_close", "volume"}
    missing = sorted(required.difference(frame.columns))
    if missing:
        issues.append(
            DataIssue(
                "missing_columns",
                "required price columns are missing",
                details={"count": len(missing)},
            )
        )
    else:
        numeric = frame[list(required)].apply(pd.to_numeric, errors="coerce")
        invalid_price = numeric[["open", "high", "low", "close", "adj_close"]].le(0).any(axis=1)
        impossible = numeric["high"].lt(numeric[["open", "low", "close"]].max(axis=1)) | numeric[
            "low"
        ].gt(numeric[["open", "high", "close"]].min(axis=1))
        if invalid_price.any():
            issues.append(DataIssue("nonpositive_price", "prices must be positive"))
        if impossible.any():
            issues.append(DataIssue("impossible_ohlc", "OHLC relationships are invalid"))
        if numeric["volume"].lt(0).any():
            issues.append(DataIssue("negative_volume", "volume must be nonnegative"))

    if valid_sessions < minimum_sessions:
        issues.append(
            DataIssue(
                "insufficient_history",
                "price history is shorter than required",
                details={"observed": valid_sessions, "required": minimum_sessions},
            )
        )
    if coverage < minimum_coverage:
        issues.append(
            DataIssue(
                "low_coverage",
                "price coverage is below the threshold",
                details={"observed": coverage, "required": minimum_coverage},
            )
        )

    return QualityAssessment(
        state=DataState.BLOCKED if any(issue.blocking for issue in issues) else DataState.FRESH,
        coverage=coverage,
        valid_sessions=valid_sessions,
        issues=tuple(issues),
    )


def require_same_mode(*refs: SnapshotRef) -> DataMode:
    if not refs:
        raise ValueError("at least one snapshot reference is required")
    modes = {ref.mode for ref in refs}
    if len(modes) != 1:
        details = {"refs": [{"id": ref.id, "mode": ref.mode.value} for ref in refs]}
        raise ModeMismatchError("demo and live snapshots cannot be mixed", details=details)
    return refs[0].mode
