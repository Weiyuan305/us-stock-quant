"""Deterministic, causal, long-only portfolio simulation.

The simulator consumes Task 4's raw tradeable daily OHLCV contract.  Signals
are observed at the exact XNYS close, target quantities are fixed at that
decision point, and a later open or provider VWAP is used only to fill the
already-fixed batch.  Nothing in this module connects to a broker.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

import exchange_calendars as xcals
import numpy as np
import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.research_protocol import StrategyRecipe
from us_stock_quant.domain.signals import canonical_checksum

ExecutionKind = Literal["next_open", "next_vwap", "delayed_open"]
ResultStatus = Literal["completed", "unavailable"]
PointStatus = Literal["valued", "unavailable"]
BenchmarkStatus = Literal["valued", "unavailable"]
CorporateActionKind = Literal["split", "cash_dividend"]
CorporateActionEvidenceStatus = Literal["complete", "unavailable"]
_EXECUTIONS = frozenset(("next_open", "next_vwap", "delayed_open"))
_REBALANCE_RULES = frozenset(("weekly", "biweekly", "monthly"))
_REJECTION_CODES = frozenset(
    (
        "adv_participation_exceeded",
        "factor_not_available",
        "insufficient_adv_history",
        "insufficient_cash",
        "missing_execution_price",
        "missing_factor_score",
        "missing_membership",
        "missing_signal_price",
        "provider_vwap_unavailable",
        "unknown_symbol",
    )
)
_REQUIRED_BENCHMARKS = frozenset(("SPY", "QQQ", "formal_strategy"))
_BENCHMARK_REASONS = frozenset(
    (
        "benchmark_path_unavailable",
        "corporate_action_evidence_unavailable",
        "missing_benchmark_level",
        "missing_constituent_close",
        "missing_membership",
    )
)
_RESULT_REASONS = frozenset(
    (
        "benchmark_evidence_unavailable",
        "corporate_action_evidence_unavailable",
        "fractional_split_entitlement_unavailable",
        "execution_failed",
        "provider_vwap_unavailable",
    )
)
_TRUSTED_VWAP_PROVIDERS = frozenset(
    ("alpaca-sip-vwap", "massive-aggregate-vwap", "polygon-sip-vwap")
)
_BAR_COLUMNS = frozenset(
    ("session", "ticker", "open", "high", "low", "close", "adjusted_close", "volume")
)
_VWAP_COLUMNS = frozenset(("vwap", "vwap_provider", "vwap_available_at"))
_CORPORATE_ACTION_POLICY = (
    "accounting_only_effective_by_ex_session_open_split_then_cash_dividend_"
    "to_prior_close_holders_using_post_split_shares"
)
_CORPORATE_ACTION_UNAVAILABLE_REASON = "source_does_not_publish_point_in_time_actions"
_BIWEEKLY_POLICY_EPOCH = date(1970, 1, 5)


def _finite_number(value: object, *, field: str, minimum: float = 0.0) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.number)):
        raise ValueError(f"{field} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    if result < minimum:
        raise ValueError(f"{field} must be at least {minimum}")
    return result


def _strict_date(value: object, *, field: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{field} must contain date-only values")
    return value


def _missing(value: object) -> bool:
    if value is None or value is pd.NA or value is pd.NaT:
        return True
    return isinstance(value, (float, np.floating)) and math.isnan(float(value))


def _optional_number(
    value: object,
    *,
    field: str,
    positive: bool = False,
    nonnegative: bool = False,
) -> float | None:
    if _missing(value):
        return None
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.number)):
        raise ValueError(f"{field} must contain numeric values or null")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must contain finite values or null")
    if positive and result <= 0:
        raise ValueError(f"{field} must contain positive values when present")
    if nonnegative and result < 0:
        raise ValueError(f"{field} must contain nonnegative values when present")
    return result


def _ticker(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field} is invalid")
    return value


def _strict_string(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field} must be a nonblank string")
    return value


def _checksum(value: object, *, field: str) -> str:
    result = _strict_string(value, field=field)
    if len(result) != 64 or any(character not in "0123456789abcdef" for character in result):
        raise ValueError(f"{field} must be a lowercase sha256 checksum")
    return result


def _aware_utc(value: object, *, field: str) -> datetime:
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _strict_frame_columns(frame: pd.DataFrame, *, field: str) -> frozenset[str]:
    if not isinstance(frame, pd.DataFrame):
        raise ValueError(f"{field} must be a DataFrame")
    if any(type(column) is not str for column in frame.columns):
        raise ValueError(f"{field} column names must be strings")
    if frame.columns.has_duplicates:
        raise ValueError(f"{field} column names must be unique")
    return frozenset(frame.columns)


def _session_close_utc(calendar: TradingCalendar, session: date) -> datetime:
    exchange = calendar._calendar  # noqa: SLF001 - TradingCalendar is the calendar authority.
    value = exchange.session_close(pd.Timestamp(session))
    result = value.to_pydatetime()
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("XNYS session close must be timezone-aware")
    return result.astimezone(UTC)


def _sessions_in_bounds(bounds: SimulationBounds, calendar: TradingCalendar) -> tuple[date, ...]:
    if not calendar.is_session(bounds.start_session) or not calendar.is_session(bounds.end_session):
        raise ValueError("simulation bounds must be exact XNYS sessions")
    result = [bounds.start_session]
    while result[-1] < bounds.end_session:
        result.append(calendar.next_session(result[-1]))
    if result[-1] != bounds.end_session:
        raise ValueError("simulation bounds must be exact XNYS sessions")
    return tuple(result)


def _canonical_scalar(value: object) -> object:
    if _missing(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _frame_manifest(frame: pd.DataFrame) -> dict[str, object]:
    columns = sorted(str(column) for column in frame.columns)
    ordered = frame.copy(deep=True)
    sort_columns = [column for column in ("session", "ticker") if column in ordered]
    if sort_columns:
        ordered = ordered.sort_values(sort_columns, kind="stable")
    records = [
        {column: _canonical_scalar(record[column]) for column in columns}
        for record in ordered.to_dict(orient="records")
    ]
    return {
        "columns": columns,
        "dtypes": {column: str(frame[column].dtype) for column in columns},
        "rows": records,
        "attrs": {
            str(key): _canonical_scalar(value)
            for key, value in sorted(frame.attrs.items(), key=lambda item: str(item[0]))
        },
    }


def _series_manifest(series: pd.Series) -> dict[str, object]:
    records = sorted(
        (
            _strict_date(index, field="benchmark index"),
            _canonical_scalar(value),
        )
        for index, value in series.items()
    )
    return {
        "name": None if series.name is None else str(series.name),
        "dtype": str(series.dtype),
        "rows": records,
    }


@dataclass(frozen=True, slots=True)
class SimulationBounds:
    start_session: date
    end_session: date

    def __post_init__(self) -> None:
        start = _strict_date(self.start_session, field="simulation start")
        end = _strict_date(self.end_session, field="simulation end")
        if start > end:
            raise ValueError("simulation start must not follow simulation end")

    def to_json(self) -> dict[str, date]:
        return {"start_session": self.start_session, "end_session": self.end_session}


@dataclass(frozen=True, slots=True)
class CalendarSessionEvidence:
    session: date
    open_at: datetime
    close_at: datetime

    def to_json(self) -> dict[str, object]:
        return {
            "session": self.session,
            "open_at": self.open_at,
            "close_at": self.close_at,
        }


@dataclass(frozen=True, slots=True)
class CalendarEvidence:
    name: str
    version: str
    sessions: tuple[CalendarSessionEvidence, ...]
    checksum: str

    @classmethod
    def from_calendar(cls, calendar: TradingCalendar, bounds: SimulationBounds) -> CalendarEvidence:
        if not isinstance(calendar, TradingCalendar):
            raise ValueError("calendar evidence requires TradingCalendar authority")
        sessions = _sessions_in_bounds(bounds, calendar)
        exchange = calendar._calendar  # noqa: SLF001 - materialize the calendar authority.
        records = tuple(
            CalendarSessionEvidence(
                session,
                _aware_utc(
                    exchange.session_open(pd.Timestamp(session)),
                    field="XNYS session open",
                ),
                _aware_utc(
                    exchange.session_close(pd.Timestamp(session)),
                    field="XNYS session close",
                ),
            )
            for session in sessions
        )
        name = str(getattr(exchange, "name", ""))
        if name != "XNYS":
            raise ValueError("calendar evidence must use XNYS")
        version = _strict_string(
            getattr(
                calendar,
                "evidence_version",
                f"exchange_calendars-{getattr(xcals, '__version__', 'unknown')}",
            ),
            field="calendar version",
        )
        payload = {
            "name": name,
            "version": version,
            "decision_timestamp": "official_session_close_utc",
            "biweekly_epoch": _BIWEEKLY_POLICY_EPOCH,
            "sessions": [record.to_json() for record in records],
        }
        return cls(name, version, records, canonical_checksum(payload))

    def close_at(self, session: date) -> datetime:
        for record in self.sessions:
            if record.session == session:
                return record.close_at
        raise ValueError("session is outside materialized calendar evidence")

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "decision_timestamp": "official_session_close_utc",
            "biweekly_epoch": _BIWEEKLY_POLICY_EPOCH,
            "sessions": [record.to_json() for record in self.sessions],
            "checksum": self.checksum,
        }


@dataclass(frozen=True, slots=True)
class CorporateAction:
    kind: CorporateActionKind
    ticker: str
    ex_session: date
    record_session: date | None
    available_at: datetime
    ratio: float | None = None
    cash_per_share: float | None = None

    def __post_init__(self) -> None:
        _ticker(self.ticker, field="corporate action ticker")
        _strict_date(self.ex_session, field="corporate action ex session")
        if self.record_session is not None:
            _strict_date(self.record_session, field="corporate action record session")
        object.__setattr__(
            self,
            "available_at",
            _aware_utc(self.available_at, field="corporate action available_at"),
        )
        if self.kind == "split":
            ratio = _optional_number(self.ratio, field="split ratio", positive=True)
            if ratio is None or math.isclose(ratio, 1.0):
                raise ValueError("split ratio must be positive and different from one")
            if self.cash_per_share is not None:
                raise ValueError("split cannot carry cash dividend value")
            object.__setattr__(self, "ratio", ratio)
        elif self.kind == "cash_dividend":
            cash = _optional_number(
                self.cash_per_share, field="cash dividend per share", positive=True
            )
            if cash is None or self.ratio is not None:
                raise ValueError("cash dividend requires only cash_per_share")
            object.__setattr__(self, "cash_per_share", cash)
        else:
            raise ValueError("corporate action kind is invalid")

    @classmethod
    def split(
        cls,
        *,
        ticker: str,
        ex_session: date,
        record_session: date | None,
        available_at: datetime,
        ratio: float,
    ) -> CorporateAction:
        return cls("split", ticker, ex_session, record_session, available_at, ratio, None)

    @classmethod
    def cash_dividend(
        cls,
        *,
        ticker: str,
        ex_session: date,
        record_session: date | None,
        available_at: datetime,
        cash_per_share: float,
    ) -> CorporateAction:
        return cls(
            "cash_dividend",
            ticker,
            ex_session,
            record_session,
            available_at,
            None,
            cash_per_share,
        )

    def to_json(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "ticker": self.ticker,
            "ex_session": self.ex_session,
            "record_session": self.record_session,
            "available_at": self.available_at,
            "ratio": self.ratio,
            "cash_per_share": self.cash_per_share,
        }


@dataclass(frozen=True, slots=True)
class CorporateActionEvidence:
    status: CorporateActionEvidenceStatus
    source: str
    source_checksum: str
    symbols: tuple[str, ...]
    start_session: date
    end_session: date
    policy: str
    actions: tuple[CorporateAction, ...]
    reason: str | None
    checksum: str

    def __post_init__(self) -> None:
        payload = self._identity_payload(
            status=self.status,
            source=self.source,
            source_checksum=self.source_checksum,
            symbols=self.symbols,
            start_session=self.start_session,
            end_session=self.end_session,
            policy=self.policy,
            actions=self.actions,
            reason=self.reason,
        )
        if canonical_checksum(payload) != self.checksum:
            raise ValueError("corporate action evidence checksum mismatch")

    @staticmethod
    def _identity_payload(
        *,
        status: CorporateActionEvidenceStatus,
        source: str,
        source_checksum: str,
        symbols: tuple[str, ...],
        start_session: date,
        end_session: date,
        policy: str,
        actions: tuple[CorporateAction, ...],
        reason: str | None,
    ) -> dict[str, object]:
        return {
            "status": status,
            "source": source,
            "source_checksum": source_checksum,
            "symbols": symbols,
            "start_session": start_session,
            "end_session": end_session,
            "policy": policy,
            "actions": [action.to_json() for action in actions],
            "reason": reason,
        }

    @classmethod
    def _create(
        cls,
        *,
        status: CorporateActionEvidenceStatus,
        source: str,
        source_checksum: str,
        symbols: tuple[str, ...],
        start_session: date,
        end_session: date,
        actions: tuple[CorporateAction, ...],
        reason: str | None,
    ) -> CorporateActionEvidence:
        source = _strict_string(source, field="corporate action source")
        source_checksum = _checksum(source_checksum, field="corporate action source checksum")
        start = _strict_date(start_session, field="corporate action coverage start")
        end = _strict_date(end_session, field="corporate action coverage end")
        if start > end:
            raise ValueError("corporate action coverage is invalid")
        normalized_symbols = tuple(
            sorted(_ticker(item, field="corporate action symbol") for item in symbols)
        )
        if not normalized_symbols or len(normalized_symbols) != len(set(normalized_symbols)):
            raise ValueError("corporate action symbols must be unique and nonempty")
        ordered_actions = tuple(
            sorted(
                actions,
                key=lambda item: (
                    item.ex_session,
                    item.ticker,
                    0 if item.kind == "split" else 1,
                ),
            )
        )
        identities = [(item.ex_session, item.ticker, item.kind) for item in ordered_actions]
        if len(identities) != len(set(identities)):
            raise ValueError("corporate action evidence is ambiguous")
        calendar = TradingCalendar()
        for action in ordered_actions:
            if action.ticker not in normalized_symbols or not start <= action.ex_session <= end:
                raise ValueError("corporate action falls outside declared coverage")
            if not calendar.is_session(action.ex_session):
                raise ValueError("corporate action ex dates must be exact XNYS sessions")
            # Corporate actions are mechanical portfolio-accounting events, never
            # factor inputs or signals. Historical providers need not prove an
            # announcement timestamp, but an event must be effective by the open
            # at which the simulator applies it; later knowledge is rejected.
            if action.available_at > calendar.session_open(action.ex_session):
                raise ValueError("corporate action was not effective by the ex-session open")
        if status == "complete":
            if reason is not None:
                raise ValueError("complete corporate action evidence cannot have a reason")
        elif status == "unavailable":
            if ordered_actions or reason != _CORPORATE_ACTION_UNAVAILABLE_REASON:
                raise ValueError("unavailable corporate action evidence is invalid")
        else:
            raise ValueError("corporate action evidence status is invalid")
        payload = cls._identity_payload(
            status=status,
            source=source,
            source_checksum=source_checksum,
            symbols=normalized_symbols,
            start_session=start,
            end_session=end,
            policy=_CORPORATE_ACTION_POLICY,
            actions=ordered_actions,
            reason=reason,
        )
        return cls(
            status,
            source,
            source_checksum,
            normalized_symbols,
            start,
            end,
            _CORPORATE_ACTION_POLICY,
            ordered_actions,
            reason,
            canonical_checksum(payload),
        )

    @classmethod
    def complete(
        cls,
        *,
        source: str,
        source_checksum: str,
        symbols: tuple[str, ...],
        start_session: date,
        end_session: date,
        actions: tuple[CorporateAction, ...],
    ) -> CorporateActionEvidence:
        return cls._create(
            status="complete",
            source=source,
            source_checksum=source_checksum,
            symbols=symbols,
            start_session=start_session,
            end_session=end_session,
            actions=actions,
            reason=None,
        )

    @classmethod
    def unavailable(
        cls,
        *,
        source: str,
        source_checksum: str,
        symbols: tuple[str, ...],
        start_session: date,
        end_session: date,
        reason: str,
    ) -> CorporateActionEvidence:
        return cls._create(
            status="unavailable",
            source=source,
            source_checksum=source_checksum,
            symbols=symbols,
            start_session=start_session,
            end_session=end_session,
            actions=(),
            reason=reason,
        )

    def to_json(self) -> dict[str, object]:
        return {
            **self._identity_payload(
                status=self.status,
                source=self.source,
                source_checksum=self.source_checksum,
                symbols=self.symbols,
                start_session=self.start_session,
                end_session=self.end_session,
                policy=self.policy,
                actions=self.actions,
                reason=self.reason,
            ),
            "checksum": self.checksum,
        }


@dataclass(frozen=True, slots=True)
class BarRecord:
    session: date
    ticker: str
    open: float
    high: float
    low: float
    close: float
    adjusted_close: float
    volume: float
    vwap: float | None = None
    vwap_provider: str | None = None
    vwap_available_at: datetime | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "session": self.session,
            "ticker": self.ticker,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "adjusted_close": self.adjusted_close,
            "volume": self.volume,
            "vwap": self.vwap,
            "vwap_provider": self.vwap_provider,
            "vwap_available_at": self.vwap_available_at,
        }


@dataclass(frozen=True, slots=True)
class BarEvidence:
    provider: str
    snapshot_id: str
    snapshot_checksum: str
    price_basis: str
    volume_basis: str
    currency: str
    records: tuple[BarRecord, ...]
    frame_checksum: str
    corporate_actions: CorporateActionEvidence
    checksum: str

    def __post_init__(self) -> None:
        if self.price_basis != "raw_tradeable" or self.volume_basis != "raw_shares":
            raise ValueError("bar evidence basis must be raw_tradeable/raw_shares")
        if self.currency != "USD":
            raise ValueError("bar evidence currency must be USD")
        if canonical_checksum([record.to_json() for record in self.records]) != self.frame_checksum:
            raise ValueError("bar evidence frame checksum mismatch")
        if canonical_checksum(self._identity_payload()) != self.checksum:
            raise ValueError("bar evidence checksum mismatch")

    def _identity_payload(self) -> dict[str, object]:
        return {
            "authority_kind": "snapshot_repository",
            "provider": self.provider,
            "snapshot_id": self.snapshot_id,
            "snapshot_checksum": self.snapshot_checksum,
            "price_basis": self.price_basis,
            "volume_basis": self.volume_basis,
            "currency": self.currency,
            "frame_checksum": self.frame_checksum,
            "corporate_actions": self.corporate_actions.to_json(),
        }

    @classmethod
    def from_snapshot(
        cls,
        frame: pd.DataFrame,
        *,
        provider: str,
        snapshot_id: str,
        snapshot_checksum: str,
        corporate_actions: CorporateActionEvidence,
    ) -> BarEvidence:
        columns = _strict_frame_columns(frame, field="bar evidence")
        if columns not in (_BAR_COLUMNS, _BAR_COLUMNS | _VWAP_COLUMNS):
            if "vwap" in columns:
                raise ValueError(
                    "VWAP evidence requires vwap, vwap_provider, and vwap_available_at exactly"
                )
            extras = sorted(columns - _BAR_COLUMNS)
            missing = sorted(_BAR_COLUMNS - columns)
            raise ValueError(f"bar evidence columns are invalid; missing={missing}, extra={extras}")
        if frame.empty:
            raise ValueError("bar evidence cannot be empty")
        provider = _strict_string(provider, field="bar provider")
        snapshot_id = _strict_string(snapshot_id, field="bar snapshot id")
        snapshot_checksum = _checksum(snapshot_checksum, field="bar snapshot checksum")
        if not isinstance(corporate_actions, CorporateActionEvidence):
            raise ValueError("bar evidence requires CorporateActionEvidence")
        calendar = TradingCalendar()
        records: list[BarRecord] = []
        for raw in frame.to_dict(orient="records"):
            session = _strict_date(raw["session"], field="bar session")
            if not calendar.is_session(session):
                raise ValueError("bar sessions must be exact XNYS sessions")
            ticker = _ticker(raw["ticker"], field="bar ticker")
            open_price = _optional_number(raw["open"], field="open", positive=True)
            high = _optional_number(raw["high"], field="high", positive=True)
            low = _optional_number(raw["low"], field="low", positive=True)
            close = _optional_number(raw["close"], field="close", positive=True)
            adjusted_close = _optional_number(
                raw["adjusted_close"], field="adjusted_close", positive=True
            )
            volume = _optional_number(raw["volume"], field="volume", nonnegative=True)
            if None in (open_price, high, low, close, adjusted_close, volume):
                raise ValueError("authoritative bar evidence cannot contain null OHLCV")
            if low > min(open_price, close) or high < max(open_price, close) or low > high:
                raise ValueError("bar OHLC relationships are invalid")
            vwap: float | None = None
            vwap_provider: str | None = None
            vwap_available_at: datetime | None = None
            if columns == _BAR_COLUMNS | _VWAP_COLUMNS:
                vwap = _optional_number(raw["vwap"], field="vwap", positive=True)
                if vwap is None:
                    raise ValueError("VWAP evidence cannot contain null values")
                vwap_provider = _strict_string(raw["vwap_provider"], field="VWAP provider")
                if vwap_provider not in _TRUSTED_VWAP_PROVIDERS:
                    raise ValueError("VWAP evidence provider is not trusted")
                vwap_available_at = _aware_utc(raw["vwap_available_at"], field="VWAP available_at")
                close_at = _session_close_utc(calendar, session)
                next_open = _aware_utc(
                    calendar._calendar.session_open(  # noqa: SLF001
                        pd.Timestamp(calendar.next_session(session))
                    ),
                    field="next XNYS session open",
                )
                if not close_at <= vwap_available_at < next_open:
                    raise ValueError("VWAP evidence availability is outside the exact session")
            records.append(
                BarRecord(
                    session,
                    ticker,
                    float(open_price),
                    float(high),
                    float(low),
                    float(close),
                    float(adjusted_close),
                    float(volume),
                    vwap,
                    vwap_provider,
                    vwap_available_at,
                )
            )
        ordered = tuple(sorted(records, key=lambda item: (item.session, item.ticker)))
        keys = [(record.session, record.ticker) for record in ordered]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate bar evidence rows are invalid")
        symbols = tuple(sorted({record.ticker for record in ordered}))
        if corporate_actions.symbols != symbols:
            raise ValueError("corporate action symbols do not match bar evidence")
        if corporate_actions.start_session != min(
            record.session for record in ordered
        ) or corporate_actions.end_session != max(record.session for record in ordered):
            raise ValueError("corporate action coverage does not match bar evidence")
        frame_checksum = canonical_checksum([record.to_json() for record in ordered])
        payload = {
            "authority_kind": "snapshot_repository",
            "provider": provider,
            "snapshot_id": snapshot_id,
            "snapshot_checksum": snapshot_checksum,
            "price_basis": "raw_tradeable",
            "volume_basis": "raw_shares",
            "currency": "USD",
            "frame_checksum": frame_checksum,
            "corporate_actions": corporate_actions.to_json(),
        }
        return cls(
            provider,
            snapshot_id,
            snapshot_checksum,
            "raw_tradeable",
            "raw_shares",
            "USD",
            ordered,
            frame_checksum,
            corporate_actions,
            canonical_checksum(payload),
        )

    @property
    def has_vwap(self) -> bool:
        return bool(self.records) and self.records[0].vwap is not None

    def to_frame(self) -> pd.DataFrame:
        include_vwap = self.has_vwap
        rows = []
        for record in self.records:
            row = record.to_json()
            if not include_vwap:
                for column in _VWAP_COLUMNS:
                    row.pop(column)
            rows.append(row)
        return pd.DataFrame(rows)

    def to_json(self) -> dict[str, object]:
        return {**self._identity_payload(), "checksum": self.checksum}


@dataclass(frozen=True, slots=True)
class MembershipRecord:
    session: date
    members: tuple[str, ...]
    available_at: datetime

    def to_json(self) -> dict[str, object]:
        return {
            "session": self.session,
            "members": self.members,
            "available_at": self.available_at,
        }


@dataclass(frozen=True, slots=True)
class MembershipEvidence:
    source: str
    source_checksum: str
    basis: str
    records: tuple[MembershipRecord, ...]
    content_checksum: str
    checksum: str

    @classmethod
    def from_snapshot(
        cls,
        membership: Mapping[date, set[str]],
        *,
        available_at: Mapping[date, datetime],
        source: str,
        source_checksum: str,
    ) -> MembershipEvidence:
        if not isinstance(membership, Mapping) or not membership:
            raise ValueError("membership evidence is invalid")
        if set(membership) != set(available_at):
            raise ValueError("membership availability must cover exact membership sessions")
        source = _strict_string(source, field="membership source")
        source_checksum = _checksum(source_checksum, field="membership source checksum")
        calendar = TradingCalendar()
        records: list[MembershipRecord] = []
        for session, members in membership.items():
            session = _strict_date(session, field="membership session")
            if not calendar.is_session(session) or not isinstance(members, set) or not members:
                raise ValueError("membership evidence must use nonempty exact XNYS membership")
            normalized = tuple(
                sorted(_ticker(member, field="membership ticker") for member in members)
            )
            if len(normalized) != len(set(normalized)):
                raise ValueError("membership tickers must be unique")
            observed = _aware_utc(available_at[session], field="membership available_at")
            if observed > _session_close_utc(calendar, session):
                raise ValueError("membership was not available by its formation close")
            records.append(MembershipRecord(session, normalized, observed))
        ordered = tuple(sorted(records, key=lambda item: item.session))
        content_checksum = canonical_checksum([record.to_json() for record in ordered])
        payload = {
            "authority_kind": "snapshot_repository",
            "source": source,
            "source_checksum": source_checksum,
            "basis": "historical_constituents_effective_session",
            "content_checksum": content_checksum,
        }
        return cls(
            source,
            source_checksum,
            "historical_constituents_effective_session",
            ordered,
            content_checksum,
            canonical_checksum(payload),
        )

    def __post_init__(self) -> None:
        if self.basis != "historical_constituents_effective_session":
            raise ValueError("membership evidence basis is invalid")
        if (
            canonical_checksum([record.to_json() for record in self.records])
            != self.content_checksum
        ):
            raise ValueError("membership evidence content checksum mismatch")
        payload = {
            "authority_kind": "snapshot_repository",
            "source": self.source,
            "source_checksum": self.source_checksum,
            "basis": self.basis,
            "content_checksum": self.content_checksum,
        }
        if canonical_checksum(payload) != self.checksum:
            raise ValueError("membership evidence checksum mismatch")

    def as_mapping(self) -> dict[date, set[str]]:
        return {record.session: set(record.members) for record in self.records}

    def record_on(self, session: date) -> MembershipRecord | None:
        return next((record for record in self.records if record.session == session), None)

    def to_json(self) -> dict[str, object]:
        return {
            "source": self.source,
            "source_checksum": self.source_checksum,
            "basis": self.basis,
            "content_checksum": self.content_checksum,
            "checksum": self.checksum,
        }


@dataclass(frozen=True, slots=True)
class BenchmarkLevel:
    session: date
    value: float | None
    available_at: datetime

    def to_json(self) -> dict[str, object]:
        return {
            "session": self.session,
            "value": self.value,
            "available_at": self.available_at,
        }


@dataclass(frozen=True, slots=True)
class BenchmarkInput:
    kind: str
    currency: str
    price_basis: str
    source: str
    source_checksum: str
    levels_data: tuple[BenchmarkLevel, ...]
    content_checksum: str
    checksum: str

    @classmethod
    def levels(
        cls,
        series: pd.Series,
        *,
        available_at: Mapping[date, datetime],
        source: str,
        source_checksum: str,
        price_basis: str,
    ) -> BenchmarkInput:
        if not isinstance(series, pd.Series):
            raise ValueError("benchmark levels must be a Series")
        if series.index.has_duplicates:
            raise ValueError("benchmark level index contains duplicates")
        source = _strict_string(source, field="benchmark source")
        source_checksum = _checksum(source_checksum, field="benchmark source checksum")
        if price_basis not in {"adjusted_close", "strategy_nav"}:
            raise ValueError("benchmark price basis is invalid")
        calendar = TradingCalendar()
        levels: list[BenchmarkLevel] = []
        sessions: set[date] = set()
        for index, raw in series.items():
            session = _strict_date(index, field="benchmark index")
            if not calendar.is_session(session):
                raise ValueError("benchmark index must use exact XNYS sessions")
            sessions.add(session)
            value = _optional_number(raw, field="benchmark level", positive=True)
            observed = _aware_utc(available_at.get(session), field="benchmark available_at")
            close_at = _session_close_utc(calendar, session)
            next_open = _aware_utc(
                calendar._calendar.session_open(  # noqa: SLF001
                    pd.Timestamp(calendar.next_session(session))
                ),
                field="next XNYS session open",
            )
            if not close_at <= observed < next_open:
                raise ValueError("benchmark availability is outside the exact XNYS session")
            levels.append(BenchmarkLevel(session, value, observed))
        if sessions != set(available_at) or not levels:
            raise ValueError("benchmark availability must cover the exact level index")
        ordered = tuple(sorted(levels, key=lambda item: item.session))
        content_checksum = canonical_checksum([level.to_json() for level in ordered])
        payload = {
            "authority_kind": "snapshot_repository",
            "kind": "level",
            "currency": "USD",
            "price_basis": price_basis,
            "source": source,
            "source_checksum": source_checksum,
            "content_checksum": content_checksum,
            "calendar": "XNYS",
            "availability": "official_close_until_next_session_open_utc",
        }
        return cls(
            "level",
            "USD",
            price_basis,
            source,
            source_checksum,
            ordered,
            content_checksum,
            canonical_checksum(payload),
        )

    def __post_init__(self) -> None:
        if self.kind != "level" or self.currency != "USD":
            raise ValueError("benchmark evidence must be USD levels")
        if (
            canonical_checksum([level.to_json() for level in self.levels_data])
            != self.content_checksum
        ):
            raise ValueError("benchmark content checksum mismatch")
        payload = {
            "authority_kind": "snapshot_repository",
            "kind": self.kind,
            "currency": self.currency,
            "price_basis": self.price_basis,
            "source": self.source,
            "source_checksum": self.source_checksum,
            "content_checksum": self.content_checksum,
            "calendar": "XNYS",
            "availability": "official_close_until_next_session_open_utc",
        }
        if canonical_checksum(payload) != self.checksum:
            raise ValueError("benchmark evidence checksum mismatch")

    def to_series(self) -> pd.Series:
        return pd.Series(
            [level.value for level in self.levels_data],
            index=pd.Index([level.session for level in self.levels_data], name="session"),
        )

    def to_json(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "currency": self.currency,
            "price_basis": self.price_basis,
            "source": self.source,
            "source_checksum": self.source_checksum,
            "content_checksum": self.content_checksum,
            "checksum": self.checksum,
        }


@dataclass(frozen=True, slots=True, init=False)
class PortfolioBacktestEvidenceBundle:
    """Immutable repository output accepted by the portfolio engine.

    The public initializer is intentionally disabled. Repository implementations
    build bundles through the module-private factory after validating their own
    persistence authority.
    """

    context_snapshot_id: str
    context_checksum: str
    mode: str
    bars: BarEvidence
    membership: MembershipEvidence
    benchmarks: tuple[tuple[str, BenchmarkInput], ...]
    calendar: CalendarEvidence
    status: ResultStatus
    reason_code: str | None
    checksum: str

    def _identity_payload(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "context_snapshot_id": self.context_snapshot_id,
            "context_checksum": self.context_checksum,
            "mode": self.mode,
            "bars": self.bars.to_json(),
            "membership": self.membership.to_json(),
            "benchmarks": {name: benchmark.to_json() for name, benchmark in self.benchmarks},
            "calendar": self.calendar.to_json(),
            "status": self.status,
            "reason_code": self.reason_code,
        }

    def validate(self) -> None:
        _strict_string(self.context_snapshot_id, field="context snapshot id")
        _checksum(self.context_checksum, field="context checksum")
        if self.mode not in {"live", "test"}:
            raise ValueError("backtest evidence mode is invalid")
        if not isinstance(self.bars, BarEvidence):
            raise ValueError("backtest evidence bars are invalid")
        if not isinstance(self.membership, MembershipEvidence):
            raise ValueError("backtest evidence membership is invalid")
        if not isinstance(self.calendar, CalendarEvidence):
            raise ValueError("backtest calendar evidence is invalid")
        self.bars.__post_init__()
        self.bars.corporate_actions.__post_init__()
        self.membership.__post_init__()
        names: list[str] = []
        for name, benchmark in self.benchmarks:
            names.append(_strict_string(name, field="benchmark name"))
            if not isinstance(benchmark, BenchmarkInput):
                raise ValueError("backtest benchmark evidence is invalid")
            benchmark.__post_init__()
        if names != sorted(names) or len(names) != len(set(names)):
            raise ValueError("backtest benchmark evidence names are invalid")
        if not set(names).issubset(_REQUIRED_BENCHMARKS):
            raise ValueError("backtest benchmark evidence names are invalid")
        if self.status == "completed":
            if self.reason_code is not None:
                raise ValueError("complete backtest evidence cannot have a reason")
            if set(names) != _REQUIRED_BENCHMARKS:
                raise ValueError("complete backtest evidence requires exact benchmarks")
            if self.bars.corporate_actions.status != "complete":
                raise ValueError("complete backtest evidence requires corporate actions")
        elif self.status == "unavailable":
            if self.reason_code == "corporate_action_evidence_unavailable":
                if self.bars.corporate_actions.status != "unavailable":
                    raise ValueError(
                        "unavailable backtest evidence disagrees with corporate actions"
                    )
            elif self.reason_code == "benchmark_evidence_unavailable":
                if (
                    self.bars.corporate_actions.status != "complete"
                    or set(names) == _REQUIRED_BENCHMARKS
                ):
                    raise ValueError(
                        "unavailable backtest evidence disagrees with benchmark evidence"
                    )
            else:
                raise ValueError("unavailable backtest evidence reason is invalid")
        else:
            raise ValueError("backtest evidence status is invalid")
        if canonical_checksum(self._identity_payload()) != self.checksum:
            raise ValueError("backtest evidence bundle checksum mismatch")

    def benchmark_mapping(self) -> dict[str, BenchmarkInput]:
        return dict(self.benchmarks)

    def to_json(self) -> dict[str, object]:
        return {**self._identity_payload(), "checksum": self.checksum}


def _repository_evidence_bundle(
    *,
    context_snapshot_id: str,
    context_checksum: str,
    mode: str,
    bars: BarEvidence,
    membership: MembershipEvidence,
    benchmarks: Mapping[str, BenchmarkInput],
    calendar: CalendarEvidence,
) -> PortfolioBacktestEvidenceBundle:
    """Build a bundle after a repository has established persistence authority."""

    ordered_benchmarks = tuple(sorted(benchmarks.items()))
    benchmark_names = {name for name, _ in ordered_benchmarks}
    status: ResultStatus = "completed"
    reason = None
    if bars.corporate_actions.status != "complete":
        status = "unavailable"
        reason = "corporate_action_evidence_unavailable"
    elif benchmark_names != _REQUIRED_BENCHMARKS:
        status = "unavailable"
        reason = "benchmark_evidence_unavailable"
    bundle = object.__new__(PortfolioBacktestEvidenceBundle)
    values = {
        "context_snapshot_id": context_snapshot_id,
        "context_checksum": context_checksum,
        "mode": mode,
        "bars": bars,
        "membership": membership,
        "benchmarks": ordered_benchmarks,
        "calendar": calendar,
        "status": status,
        "reason_code": reason,
    }
    for name, value in values.items():
        object.__setattr__(bundle, name, value)
    object.__setattr__(bundle, "checksum", canonical_checksum(bundle._identity_payload()))
    bundle.validate()
    return bundle


@dataclass(frozen=True, slots=True)
class ExecutionScenario:
    execution: ExecutionKind
    commission_bps: float
    half_spread_bps: float
    slippage_bps: float
    impact_coefficient: float
    maximum_adv_participation: float = 0.05
    whole_shares: bool = True

    def __post_init__(self) -> None:
        if self.execution not in _EXECUTIONS:
            raise ValueError("execution scenario execution is invalid")
        for field in (
            "commission_bps",
            "half_spread_bps",
            "slippage_bps",
            "impact_coefficient",
        ):
            object.__setattr__(self, field, _finite_number(getattr(self, field), field=field))
        participation = _finite_number(
            self.maximum_adv_participation,
            field="maximum_adv_participation",
            minimum=0.0,
        )
        if not 0 < participation <= 0.05:
            raise ValueError("maximum_adv_participation must be in (0, 0.05]")
        object.__setattr__(self, "maximum_adv_participation", participation)
        if type(self.whole_shares) is not bool:
            raise ValueError("whole_shares must be a boolean")

    @classmethod
    def next_open(
        cls,
        *,
        cost_bps: float,
        half_spread_bps: float = 0.0,
        slippage_bps: float = 0.0,
        impact_coefficient: float = 0.0,
        maximum_adv_participation: float = 0.05,
        whole_shares: bool = True,
    ) -> ExecutionScenario:
        return cls(
            "next_open",
            cost_bps,
            half_spread_bps,
            slippage_bps,
            impact_coefficient,
            maximum_adv_participation,
            whole_shares,
        )

    @classmethod
    def next_vwap(
        cls,
        *,
        cost_bps: float,
        half_spread_bps: float = 0.0,
        slippage_bps: float = 0.0,
        impact_coefficient: float = 0.0,
        maximum_adv_participation: float = 0.05,
        whole_shares: bool = True,
    ) -> ExecutionScenario:
        return cls(
            "next_vwap",
            cost_bps,
            half_spread_bps,
            slippage_bps,
            impact_coefficient,
            maximum_adv_participation,
            whole_shares,
        )

    @classmethod
    def delayed_open(
        cls,
        *,
        cost_bps: float,
        half_spread_bps: float = 0.0,
        slippage_bps: float = 0.0,
        impact_coefficient: float = 0.0,
        maximum_adv_participation: float = 0.05,
        whole_shares: bool = True,
    ) -> ExecutionScenario:
        return cls(
            "delayed_open",
            cost_bps,
            half_spread_bps,
            slippage_bps,
            impact_coefficient,
            maximum_adv_participation,
            whole_shares,
        )

    def to_json(self) -> dict[str, object]:
        return {
            "execution": self.execution,
            "commission_bps": self.commission_bps,
            "half_spread_bps": self.half_spread_bps,
            "slippage_bps": self.slippage_bps,
            "impact_coefficient": self.impact_coefficient,
            "maximum_adv_participation": self.maximum_adv_participation,
            "whole_shares": self.whole_shares,
        }


@dataclass(frozen=True, slots=True)
class PortfolioAccount:
    cash: float
    holdings: tuple[tuple[str, float], ...] = ()
    cost_basis_per_share: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        cash = _finite_number(self.cash, field="cash")
        normalized: list[tuple[str, float]] = []
        seen: set[str] = set()
        for ticker, shares in self.holdings:
            normalized_ticker = _ticker(ticker, field="holding ticker")
            if normalized_ticker in seen:
                raise ValueError("holding tickers must be unique")
            quantity = _finite_number(shares, field="holding shares")
            if quantity > 0:
                normalized.append((normalized_ticker, quantity))
            seen.add(normalized_ticker)
        object.__setattr__(self, "cash", cash)
        object.__setattr__(self, "holdings", tuple(sorted(normalized)))
        basis: list[tuple[str, float]] = []
        seen_basis: set[str] = set()
        held = {ticker for ticker, _ in normalized}
        for ticker, value in self.cost_basis_per_share:
            normalized_ticker = _ticker(ticker, field="cost basis ticker")
            if normalized_ticker in seen_basis or normalized_ticker not in held:
                raise ValueError("cost basis tickers must match holdings exactly")
            amount = _finite_number(value, field="cost basis per share", minimum=1e-12)
            basis.append((normalized_ticker, amount))
            seen_basis.add(normalized_ticker)
        if seen_basis != held:
            raise ValueError("cost basis is required for every holding")
        object.__setattr__(self, "cost_basis_per_share", tuple(sorted(basis)))

    @classmethod
    def create(cls, initial_cash: float) -> PortfolioAccount:
        return cls(initial_cash)

    def quantities(self) -> dict[str, float]:
        return dict(self.holdings)

    def cost_bases(self) -> dict[str, float]:
        return dict(self.cost_basis_per_share)


@dataclass(frozen=True, slots=True)
class DailyPortfolioPoint:
    session: date
    cash: float
    holdings: tuple[tuple[str, float], ...]
    market_value: float | None
    nav: float | None
    weights: tuple[tuple[str, float], ...]
    cash_weight: float | None
    traded_notional: float = 0.0
    turnover: float = 0.0
    commission_cost: float = 0.0
    spread_cost: float = 0.0
    slippage_cost: float = 0.0
    impact_cost: float = 0.0
    total_cost: float = 0.0
    status: PointStatus = "valued"
    reason_codes: tuple[str, ...] = ()
    cost_basis_per_share: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True, slots=True)
class StrategyTrade:
    signal_session: date
    session: date
    ticker: str
    shares: float
    shares_after: float
    reference_price: float
    execution_price: float
    gross_notional: float
    commission_cost: float
    spread_cost: float
    slippage_cost: float
    impact_cost: float
    total_cost: float
    adv_shares: float

    @property
    def price(self) -> float:
        return self.execution_price


@dataclass(frozen=True, slots=True)
class StrategyRejection:
    signal_session: date
    session: date
    ticker: str
    code: str
    requested_shares: float
    details: tuple[tuple[str, object], ...] = ()
    requested_notional: float | None = None
    adv_shares: float | None = None
    adv_notional: float | None = None
    participation: float | None = None

    def __post_init__(self) -> None:
        if self.code not in _REJECTION_CODES:
            raise ValueError("strategy rejection code is invalid")
        details = tuple(self.details)
        if tuple(sorted(details, key=lambda item: item[0])) != details or len(
            {key for key, _ in details}
        ) != len(details):
            raise ValueError("strategy rejection details must be canonical")
        expected = {
            "adv_participation_exceeded": {
                "maximum_adv_participation",
                "requested_adv_participation",
            },
            "insufficient_adv_history": {"requested_shares"},
            "insufficient_cash": {"available_cash", "required_cash"},
            "missing_execution_price": {"price_field"},
            "unknown_symbol": {"requested_shares"},
        }.get(self.code, set())
        if {key for key, _ in details} != expected:
            raise ValueError("strategy rejection details do not match their fixed schema")
        requested_shares = _finite_number(
            abs(self.requested_shares), field="rejection requested shares"
        )
        requested_notional = _optional_number(
            self.requested_notional,
            field="rejection requested notional",
            nonnegative=True,
        )
        adv_shares = _optional_number(
            self.adv_shares,
            field="rejection ADV shares",
            positive=True,
        )
        adv_notional = _optional_number(
            self.adv_notional,
            field="rejection ADV notional",
            positive=True,
        )
        participation = _optional_number(
            self.participation,
            field="rejection participation",
            nonnegative=True,
        )
        if participation is not None and participation > 1_000_000:
            raise ValueError("rejection participation is out of bounds")
        if (adv_shares is None) != (participation is None):
            raise ValueError("rejection participation requires ADV share evidence")
        if requested_notional is None and adv_notional is not None:
            raise ValueError("rejection ADV notional requires requested notional evidence")
        if (
            requested_notional is not None
            and adv_notional is not None
            and participation is not None
        ):
            notional_participation = requested_notional / adv_notional
            if not math.isclose(notional_participation, participation, rel_tol=1e-9, abs_tol=1e-12):
                raise ValueError("rejection notional and share participation disagree")
        object.__setattr__(
            self, "requested_shares", math.copysign(requested_shares, self.requested_shares)
        )
        object.__setattr__(self, "details", details)
        object.__setattr__(self, "requested_notional", requested_notional)
        object.__setattr__(self, "adv_shares", adv_shares)
        object.__setattr__(self, "adv_notional", adv_notional)
        object.__setattr__(self, "participation", participation)


@dataclass(frozen=True, slots=True)
class BenchmarkPoint:
    session: date
    value: float | None
    status: BenchmarkStatus
    reason: str | None

    def __post_init__(self) -> None:
        _strict_date(self.session, field="benchmark point session")
        value = _optional_number(self.value, field="benchmark point value", positive=True)
        if self.status == "valued":
            if value is None or self.reason is not None:
                raise ValueError("valued benchmark point cannot have a reason")
        elif self.status == "unavailable":
            if value is not None or self.reason not in _BENCHMARK_REASONS:
                raise ValueError("unavailable benchmark point requires a fixed reason")
        else:
            raise ValueError("benchmark point status is invalid")


@dataclass(frozen=True, slots=True)
class CorporateActionApplication:
    session: date
    ticker: str
    kind: CorporateActionKind
    shares_delta: float
    cash_delta: float
    cost_basis_after: float | None


@dataclass(frozen=True, slots=True)
class OrderIntent:
    signal_session: date
    session: date
    ticker: str
    shares: float
    target_shares: float


@dataclass(frozen=True, slots=True)
class ValidatedOrder:
    intent: OrderIntent
    reference_price: float
    adv_shares: float
    commission_cost: float
    spread_cost: float
    slippage_cost: float
    impact_cost: float

    @property
    def gross_notional(self) -> float:
        return abs(self.intent.shares * self.reference_price)

    @property
    def total_cost(self) -> float:
        return self.commission_cost + self.spread_cost + self.slippage_cost + self.impact_cost


@dataclass(frozen=True, slots=True)
class _PendingBatch:
    orders: tuple[OrderIntent, ...]
    sizing_nav: float


@dataclass(frozen=True, slots=True)
class StrategyBacktestResult:
    strategy_checksum: str
    scenario: ExecutionScenario
    daily: tuple[DailyPortfolioPoint, ...]
    trades: tuple[StrategyTrade, ...]
    rejections: tuple[StrategyRejection, ...]
    benchmarks: tuple[tuple[str, tuple[BenchmarkPoint, ...]], ...]
    total_costs: float
    turnover: float
    input_checksum: str
    status: ResultStatus
    reason_code: str | None
    corporate_actions: tuple[CorporateActionApplication, ...]
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        strategy: StrategyRecipe,
        scenario: ExecutionScenario,
        daily: tuple[DailyPortfolioPoint, ...],
        trades: tuple[StrategyTrade, ...],
        rejections: tuple[StrategyRejection, ...],
        benchmarks: tuple[tuple[str, tuple[BenchmarkPoint, ...]], ...],
        input_checksum: str,
        status: ResultStatus = "completed",
        reason_code: str | None = None,
        corporate_actions: tuple[CorporateActionApplication, ...] = (),
    ) -> StrategyBacktestResult:
        if status == "completed" and reason_code is not None:
            raise ValueError("completed strategy backtest cannot have a reason")
        if status == "unavailable" and reason_code not in _RESULT_REASONS:
            raise ValueError("unavailable strategy backtest requires a fixed reason")
        strategy_checksum = canonical_checksum(strategy.to_json())
        total_costs = sum(trade.total_cost for trade in trades)
        turnover = sum(point.turnover for point in daily)
        payload = {
            "input_checksum": input_checksum,
            "strategy_checksum": strategy_checksum,
            "scenario": scenario.to_json(),
            "status": status,
            "reason_code": reason_code,
            "daily": [
                {
                    field: getattr(point, field)
                    for field in point.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for point in daily
            ],
            "trades": [
                {
                    field: getattr(trade, field)
                    for field in trade.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for trade in trades
            ],
            "rejections": [
                {
                    field: getattr(rejection, field)
                    for field in rejection.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for rejection in rejections
            ],
            "benchmarks": [
                (
                    name,
                    [(point.session, point.value, point.status, point.reason) for point in points],
                )
                for name, points in benchmarks
            ],
            "corporate_actions": [
                {
                    field: getattr(application, field)
                    for field in application.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for application in corporate_actions
            ],
            "total_costs": total_costs,
            "turnover": turnover,
        }
        return cls(
            strategy_checksum,
            scenario,
            daily,
            trades,
            rejections,
            benchmarks,
            total_costs,
            turnover,
            input_checksum,
            status,
            reason_code,
            corporate_actions,
            canonical_checksum(payload),
        )


def rebalance_sessions(
    values: pd.DataFrame | Sequence[date],
    rule: str,
    *,
    calendar: TradingCalendar | None = None,
) -> tuple[date, ...]:
    if rule not in _REBALANCE_RULES:
        raise ValueError("rebalance rule is invalid")
    raw = values["session"].tolist() if isinstance(values, pd.DataFrame) else list(values)
    sessions = sorted({_strict_date(value, field="rebalance sessions") for value in raw})
    exchange = calendar or TradingCalendar()
    if any(not exchange.is_session(session) for session in sessions):
        raise ValueError("rebalance sessions must be XNYS sessions")
    weekly = [
        session
        for session in sessions
        if exchange.next_session(session).isocalendar()[:2] != session.isocalendar()[:2]
    ]
    if rule == "weekly":
        return tuple(weekly)
    if rule == "biweekly":
        return tuple(
            session
            for session in weekly
            if ((session - timedelta(days=session.weekday()) - _BIWEEKLY_POLICY_EPOCH).days // 7)
            % 2
            == 0
        )
    return tuple(
        session for session in sessions if exchange.next_session(session).month != session.month
    )


def execution_session_for(
    signal_session: date,
    execution: ExecutionKind,
    *,
    calendar: TradingCalendar | None = None,
) -> date:
    signal_session = _strict_date(signal_session, field="signal session")
    if execution not in _EXECUTIONS:
        raise ValueError("execution is invalid")
    exchange = calendar or TradingCalendar()
    if not exchange.is_session(signal_session):
        raise ValueError("signal session must be an XNYS session")
    first = exchange.next_session(signal_session)
    return exchange.next_session(first) if execution == "delayed_open" else first


def _score_plan(
    factor_scores: pd.DataFrame,
    membership: Mapping[date, set[str]],
    signal_session: date,
    strategy: StrategyRecipe,
    *,
    execution_session: date,
    calendar: TradingCalendar,
    calendar_evidence: CalendarEvidence | None = None,
) -> tuple[tuple[tuple[str, float], ...], tuple[StrategyRejection, ...]]:
    members = membership.get(signal_session)
    if members is None:
        return (), (
            StrategyRejection(
                signal_session,
                execution_session,
                "*",
                "missing_membership",
                0.0,
            ),
        )
    frame = factor_scores.loc[factor_scores["session"].eq(signal_session)].set_index(
        "ticker", verify_integrity=True
    )
    decision_at = (
        calendar_evidence.close_at(signal_session)
        if calendar_evidence is not None
        else _session_close_utc(calendar, signal_session)
    )
    scored: list[tuple[str, float]] = []
    rejected: list[StrategyRejection] = []
    for ticker in sorted(members):
        if ticker not in frame.index:
            rejected.append(
                StrategyRejection(
                    signal_session,
                    execution_session,
                    ticker,
                    "missing_factor_score",
                    0.0,
                )
            )
            continue
        row = frame.loc[ticker]
        available_at = row["available_at"]
        if available_at > decision_at:
            rejected.append(
                StrategyRejection(
                    signal_session,
                    execution_session,
                    ticker,
                    "factor_not_available",
                    0.0,
                )
            )
            continue
        composite = 0.0
        missing_score = False
        for factor in strategy.factors:
            raw = row[factor.factor_version_id]
            if _missing(raw):
                missing_score = True
                break
            composite += factor.weight * factor.direction * float(raw)
        if missing_score:
            rejected.append(
                StrategyRejection(
                    signal_session,
                    execution_session,
                    ticker,
                    "missing_factor_score",
                    0.0,
                )
            )
            continue
        scored.append((ticker, composite))
    selected = sorted(scored, key=lambda item: (-item[1], item[0]))[: strategy.target_size]
    if not selected:
        return (), tuple(rejected)
    weight = 1.0 / strategy.target_size
    return tuple((ticker, weight) for ticker, _ in selected), tuple(rejected)


def target_weights_on(
    factor_scores: pd.DataFrame,
    membership: Mapping[date, set[str]],
    signal_session: date,
    strategy: StrategyRecipe,
    *,
    calendar: TradingCalendar | None = None,
) -> tuple[tuple[str, float], ...]:
    if signal_session not in membership:
        raise ValueError("historical membership is required for every signal session")
    exchange = calendar or TradingCalendar()
    execution_session = execution_session_for(signal_session, "next_open", calendar=exchange)
    targets, _ = _score_plan(
        factor_scores,
        membership,
        signal_session,
        strategy,
        execution_session=execution_session,
        calendar=exchange,
    )
    return targets


def _bar_lookup(bars: pd.DataFrame) -> dict[tuple[date, str], pd.Series]:
    return {
        (row.session, str(row.ticker)): pd.Series(row._asdict())
        for row in bars.itertuples(index=False)
    }


def _execution_price_column(execution: ExecutionKind) -> str:
    return "vwap" if execution == "next_vwap" else "open"


def _valid_price(row: pd.Series | None, column: str) -> float | None:
    if row is None:
        return None
    return _optional_number(row.get(column), field=column, positive=True)


def _signal_pricing_failures(
    account: PortfolioAccount,
    targets: Sequence[tuple[str, float]],
    bars: pd.DataFrame,
    signal_session: date,
    execution_session: date,
) -> tuple[StrategyRejection, ...]:
    lookup = _bar_lookup(bars)
    required = set(account.quantities()) | {ticker for ticker, _ in targets}
    missing = [
        ticker
        for ticker in sorted(required)
        if _valid_price(lookup.get((signal_session, ticker)), "close") is None
    ]
    return tuple(
        StrategyRejection(
            signal_session,
            execution_session,
            ticker,
            "missing_signal_price",
            0.0,
        )
        for ticker in missing
    )


def whole_share_orders(
    account: PortfolioAccount,
    targets: Sequence[tuple[str, float]],
    bars: pd.DataFrame,
    execution_session: date,
    *,
    signal_session: date,
    execution: ExecutionKind,
    whole_shares: bool,
    scenario: ExecutionScenario | None = None,
) -> tuple[OrderIntent, ...]:
    del scenario
    if execution not in _EXECUTIONS:
        raise ValueError("execution is invalid")
    lookup = _bar_lookup(bars)
    current = account.quantities()
    signal_prices: dict[str, float] = {}
    for ticker in sorted(set(current) | {ticker for ticker, _ in targets}):
        price = _valid_price(lookup.get((signal_session, ticker)), "close")
        if price is None:
            raise ValueError("missing raw close at signal decision")
        signal_prices[ticker] = price
    nav = account.cash + sum(shares * signal_prices[ticker] for ticker, shares in current.items())
    target_map = dict(targets)
    result: list[OrderIntent] = []
    for ticker in sorted(set(current) | set(target_map)):
        desired = nav * target_map.get(ticker, 0.0) / signal_prices[ticker]
        if whole_shares:
            desired = float(math.floor(desired + 1e-12))
        delta = desired - current.get(ticker, 0.0)
        if abs(delta) > 1e-12:
            result.append(OrderIntent(signal_session, execution_session, ticker, delta, desired))
    return tuple(result)


def _actions_on(evidence: CorporateActionEvidence, session: date) -> tuple[CorporateAction, ...]:
    return tuple(action for action in evidence.actions if action.ex_session == session)


def _adjust_pending_for_splits(
    batch: _PendingBatch,
    actions: Sequence[CorporateAction],
    *,
    whole_shares: bool,
) -> tuple[_PendingBatch, str | None]:
    ratios = {
        action.ticker: float(action.ratio)
        for action in actions
        if action.kind == "split" and action.ratio is not None
    }
    if not ratios:
        return batch, None
    adjusted: list[OrderIntent] = []
    for order in batch.orders:
        ratio = ratios.get(order.ticker, 1.0)
        shares = order.shares * ratio
        target_shares = order.target_shares * ratio
        if whole_shares and (
            not math.isclose(shares, round(shares), abs_tol=1e-9)
            or not math.isclose(target_shares, round(target_shares), abs_tol=1e-9)
        ):
            return batch, "fractional_split_entitlement_unavailable"
        if whole_shares:
            shares = float(round(shares))
            target_shares = float(round(target_shares))
        adjusted.append(
            OrderIntent(
                order.signal_session,
                order.session,
                order.ticker,
                shares,
                target_shares,
            )
        )
    return _PendingBatch(tuple(adjusted), batch.sizing_nav), None


def _apply_corporate_actions(
    account: PortfolioAccount,
    actions: Sequence[CorporateAction],
    *,
    whole_shares: bool,
) -> tuple[
    PortfolioAccount,
    tuple[CorporateActionApplication, ...],
    str | None,
]:
    cash = account.cash
    holdings = account.quantities()
    cost_bases = account.cost_bases()
    applications: list[CorporateActionApplication] = []
    for action in actions:
        shares = holdings.get(action.ticker, 0.0)
        if shares <= 0:
            continue
        if action.kind == "split":
            ratio = float(action.ratio)  # validated by CorporateAction
            after = shares * ratio
            if whole_shares and not math.isclose(after, round(after), abs_tol=1e-9):
                return account, (), "fractional_split_entitlement_unavailable"
            if whole_shares:
                after = float(round(after))
            basis_after = cost_bases[action.ticker] / ratio
            holdings[action.ticker] = after
            cost_bases[action.ticker] = basis_after
            applications.append(
                CorporateActionApplication(
                    action.ex_session,
                    action.ticker,
                    action.kind,
                    after - shares,
                    0.0,
                    basis_after,
                )
            )
        else:
            credit = shares * float(action.cash_per_share)
            cash += credit
            applications.append(
                CorporateActionApplication(
                    action.ex_session,
                    action.ticker,
                    action.kind,
                    0.0,
                    credit,
                    cost_bases[action.ticker],
                )
            )
    return (
        PortfolioAccount(cash, tuple(holdings.items()), tuple(cost_bases.items())),
        tuple(applications),
        None,
    )


def _volume_on_execution_share_basis(
    value: float,
    *,
    ticker: str,
    observation_session: date,
    execution_session: date,
    actions: CorporateActionEvidence,
) -> float:
    result = value
    for action in actions.actions:
        if (
            action.kind == "split"
            and action.ticker == ticker
            and observation_session < action.ex_session <= execution_session
        ):
            result *= float(action.ratio)
    return result


def _twenty_day_adv(
    bars: pd.DataFrame,
    ticker: str,
    execution_session: date,
    *,
    calendar: TradingCalendar,
    corporate_actions: CorporateActionEvidence,
) -> float | None:
    frame = bars.loc[bars["ticker"].eq(ticker) & bars["session"].lt(execution_session)].sort_values(
        "session"
    )
    frame = frame.tail(20)
    if len(frame) != 20:
        return None
    expected_descending: list[date] = []
    candidate = execution_session
    for _ in range(20):
        candidate = calendar.previous_session(candidate)
        expected_descending.append(candidate)
    if tuple(frame["session"]) != tuple(reversed(expected_descending)):
        return None
    values = []
    for session, raw in frame[["session", "volume"]].itertuples(index=False, name=None):
        value = _optional_number(raw, field="volume", nonnegative=True)
        values.append(
            None
            if value is None
            else _volume_on_execution_share_basis(
                value,
                ticker=ticker,
                observation_session=session,
                execution_session=execution_session,
                actions=corporate_actions,
            )
        )
    if any(value is None or value <= 0 for value in values):
        return None
    return float(np.mean(values))


def validate_orders(
    orders: Sequence[OrderIntent],
    bars: pd.DataFrame,
    account: PortfolioAccount,
    scenario: ExecutionScenario,
    *,
    calendar: TradingCalendar | None = None,
    corporate_actions: CorporateActionEvidence,
) -> tuple[tuple[ValidatedOrder, ...], tuple[StrategyRejection, ...]]:
    exchange = calendar or TradingCalendar()
    lookup = _bar_lookup(bars)
    price_column = _execution_price_column(scenario.execution)
    accepted: list[ValidatedOrder] = []
    rejected: list[StrategyRejection] = []
    holdings = account.quantities()
    for order in orders:
        raw_price = _valid_price(lookup.get((order.session, order.ticker)), price_column)
        adv = _twenty_day_adv(
            bars,
            order.ticker,
            order.session,
            calendar=exchange,
            corporate_actions=corporate_actions,
        )
        requested_notional = None if raw_price is None else abs(order.shares * raw_price)
        participation = None if adv is None else abs(order.shares) / adv
        adv_notional = None if raw_price is None or adv is None else adv * raw_price
        if raw_price is None:
            rejected.append(
                StrategyRejection(
                    order.signal_session,
                    order.session,
                    order.ticker,
                    "missing_execution_price",
                    order.shares,
                    (("price_field", price_column),),
                    requested_notional=requested_notional,
                    adv_shares=adv,
                    adv_notional=adv_notional,
                    participation=participation,
                )
            )
            continue
        if order.shares < 0 and abs(order.shares) > holdings.get(order.ticker, 0.0) + 1e-12:
            rejected.append(
                StrategyRejection(
                    order.signal_session,
                    order.session,
                    order.ticker,
                    "unknown_symbol",
                    order.shares,
                    (("requested_shares", abs(order.shares)),),
                    requested_notional=requested_notional,
                    adv_shares=adv,
                    adv_notional=adv_notional,
                    participation=participation,
                )
            )
            continue
        if adv is None:
            rejected.append(
                StrategyRejection(
                    order.signal_session,
                    order.session,
                    order.ticker,
                    "insufficient_adv_history",
                    order.shares,
                    (("requested_shares", abs(order.shares)),),
                    requested_notional=requested_notional,
                )
            )
            continue
        assert participation is not None
        assert adv_notional is not None
        if participation > scenario.maximum_adv_participation + 1e-15:
            rejected.append(
                StrategyRejection(
                    order.signal_session,
                    order.session,
                    order.ticker,
                    "adv_participation_exceeded",
                    order.shares,
                    (
                        (
                            "maximum_adv_participation",
                            scenario.maximum_adv_participation,
                        ),
                        ("requested_adv_participation", participation),
                    ),
                    requested_notional=requested_notional,
                    adv_shares=adv,
                    adv_notional=adv_notional,
                    participation=participation,
                )
            )
            continue
        gross = abs(order.shares * raw_price)
        impact_bps = scenario.impact_coefficient * math.sqrt(participation)
        accepted.append(
            ValidatedOrder(
                order,
                raw_price,
                adv,
                gross * scenario.commission_bps / 10_000,
                gross * scenario.half_spread_bps / 10_000,
                gross * scenario.slippage_bps / 10_000,
                gross * impact_bps / 10_000,
            )
        )
    if rejected:
        return (), tuple(sorted(rejected, key=lambda item: (item.ticker, item.code)))
    sells = sorted(
        (order for order in accepted if order.intent.shares < 0),
        key=lambda item: item.intent.ticker,
    )
    buys = sorted(
        (order for order in accepted if order.intent.shares > 0),
        key=lambda item: item.intent.ticker,
    )
    projected_cash = account.cash
    for order in sells:
        projected_cash += order.gross_notional - order.total_cost
    for order in buys:
        projected_cash -= order.gross_notional + order.total_cost
    if projected_cash < -1e-8 and orders:
        first = orders[0]
        available_cash = account.cash + sum(
            order.gross_notional - order.total_cost for order in sells
        )
        required_cash = sum(order.gross_notional + order.total_cost for order in buys)
        requested_notional = sum(order.gross_notional for order in accepted)
        maximum_participation = max(
            (abs(order.intent.shares) / order.adv_shares for order in accepted),
            default=None,
        )
        return (), (
            StrategyRejection(
                first.signal_session,
                first.session,
                "*",
                "insufficient_cash",
                sum(max(0.0, order.shares) for order in orders),
                (
                    ("available_cash", available_cash),
                    ("required_cash", required_cash),
                ),
                requested_notional=requested_notional,
                adv_shares=(
                    None
                    if maximum_participation is None or maximum_participation == 0
                    else sum(max(0.0, order.shares) for order in orders) / maximum_participation
                ),
                adv_notional=(
                    None
                    if maximum_participation is None or maximum_participation == 0
                    else requested_notional / maximum_participation
                ),
                participation=maximum_participation,
            ),
        )
    return tuple((*sells, *buys)), ()


def execute_orders(
    account: PortfolioAccount,
    orders: Sequence[ValidatedOrder],
) -> tuple[PortfolioAccount, tuple[StrategyTrade, ...]]:
    cash = account.cash
    holdings = account.quantities()
    cost_bases = account.cost_bases()
    trades: list[StrategyTrade] = []
    for order in orders:
        intent = order.intent
        side = 1.0 if intent.shares > 0 else -1.0
        execution_adjustment = (order.spread_cost + order.slippage_cost + order.impact_cost) / max(
            order.gross_notional, 1e-12
        )
        execution_price = order.reference_price * (1.0 + side * execution_adjustment)
        cash -= intent.shares * order.reference_price + order.total_cost
        shares_before = holdings.get(intent.ticker, 0.0)
        shares_after = shares_before + intent.shares
        if shares_after < -1e-9:
            raise ValueError("simulation attempted a short position")
        if shares_after <= 1e-12:
            holdings.pop(intent.ticker, None)
            cost_bases.pop(intent.ticker, None)
            shares_after = 0.0
        else:
            holdings[intent.ticker] = shares_after
            if intent.shares > 0:
                previous_cost = shares_before * cost_bases.get(intent.ticker, 0.0)
                acquisition_cost = intent.shares * order.reference_price + order.total_cost
                cost_bases[intent.ticker] = (previous_cost + acquisition_cost) / shares_after
        trades.append(
            StrategyTrade(
                intent.signal_session,
                intent.session,
                intent.ticker,
                intent.shares,
                shares_after,
                order.reference_price,
                execution_price,
                order.gross_notional,
                order.commission_cost,
                order.spread_cost,
                order.slippage_cost,
                order.impact_cost,
                order.total_cost,
                order.adv_shares,
            )
        )
    if cash < -1e-8:
        raise ValueError("simulation cash became negative")
    return (
        PortfolioAccount(max(cash, 0.0), tuple(holdings.items()), tuple(cost_bases.items())),
        tuple(trades),
    )


def mark_to_market_until_next_rebalance(
    account: PortfolioAccount,
    bars: pd.DataFrame,
    sessions: Sequence[date],
    *,
    trades_by_session: Mapping[date, Sequence[StrategyTrade]] | None = None,
    turnover_denominators: Mapping[date, float] | None = None,
) -> tuple[DailyPortfolioPoint, ...]:
    lookup = _bar_lookup(bars)
    audit = trades_by_session or {}
    denominators = turnover_denominators or {}
    result: list[DailyPortfolioPoint] = []
    for session in sessions:
        session_trades = tuple(audit.get(session, ()))
        traded_notional = sum(item.gross_notional for item in session_trades)
        commission = sum(item.commission_cost for item in session_trades)
        spread = sum(item.spread_cost for item in session_trades)
        slippage = sum(item.slippage_cost for item in session_trades)
        impact = sum(item.impact_cost for item in session_trades)
        total_cost = commission + spread + slippage + impact
        denominator = denominators.get(session)
        turnover = traded_notional / denominator if denominator and denominator > 0 else 0.0
        values: dict[str, float] = {}
        reasons: list[str] = []
        for ticker, shares in account.holdings:
            price = _valid_price(lookup.get((session, ticker)), "close")
            if price is None:
                reasons.append(f"missing_mark_price:{ticker}")
            else:
                values[ticker] = shares * price
        if reasons:
            result.append(
                DailyPortfolioPoint(
                    session,
                    account.cash,
                    account.holdings,
                    None,
                    None,
                    (),
                    None,
                    traded_notional,
                    turnover,
                    commission,
                    spread,
                    slippage,
                    impact,
                    total_cost,
                    "unavailable",
                    tuple(reasons),
                    account.cost_basis_per_share,
                )
            )
            continue
        market_value = sum(values.values())
        nav = account.cash + market_value
        weights = tuple(
            (ticker, value / nav) for ticker, value in sorted(values.items()) if nav > 0
        )
        result.append(
            DailyPortfolioPoint(
                session,
                account.cash,
                account.holdings,
                market_value,
                nav,
                weights,
                account.cash / nav if nav > 0 else 1.0,
                traded_notional,
                turnover,
                commission,
                spread,
                slippage,
                impact,
                total_cost,
                "valued",
                (),
                account.cost_basis_per_share,
            )
        )
    return tuple(result)


def _equal_weight_path(
    sessions: Sequence[date],
    bars: pd.DataFrame,
    membership: MembershipEvidence,
    corporate_actions: CorporateActionEvidence,
) -> tuple[BenchmarkPoint, ...]:
    lookup = _bar_lookup(bars)
    level: float | None = None
    result: list[BenchmarkPoint] = []
    broken = False
    for index, session in enumerate(sessions):
        if broken:
            result.append(
                BenchmarkPoint(session, None, "unavailable", "benchmark_path_unavailable")
            )
            continue
        if corporate_actions.status != "complete":
            result.append(
                BenchmarkPoint(
                    session,
                    None,
                    "unavailable",
                    "corporate_action_evidence_unavailable",
                )
            )
            broken = True
            continue
        formation_session = session if index == 0 else sessions[index - 1]
        formation = membership.record_on(formation_session)
        if formation is None:
            result.append(BenchmarkPoint(session, None, "unavailable", "missing_membership"))
            broken = True
            continue
        current = {
            ticker: _valid_price(lookup.get((session, ticker)), "close")
            for ticker in formation.members
        }
        if index == 0:
            if any(value is None for value in current.values()):
                result.append(
                    BenchmarkPoint(session, None, "unavailable", "missing_constituent_close")
                )
                broken = True
                continue
            level = 1.0
            result.append(BenchmarkPoint(session, level, "valued", None))
            continue
        older = {
            ticker: _valid_price(lookup.get((formation_session, ticker)), "close")
            for ticker in formation.members
        }
        if any(value is None for value in (*current.values(), *older.values())):
            result.append(BenchmarkPoint(session, None, "unavailable", "missing_constituent_close"))
            broken = True
            continue
        daily_returns = []
        for ticker in formation.members:
            shares = 1.0
            cash = 0.0
            actions = (
                action
                for action in corporate_actions.actions
                if action.ticker == ticker and formation_session < action.ex_session <= session
            )
            for action in actions:
                if action.kind == "split":
                    shares *= float(action.ratio)
                else:
                    cash += shares * float(action.cash_per_share)
            terminal_value = shares * float(current[ticker]) + cash
            daily_returns.append(terminal_value / float(older[ticker]) - 1.0)
        assert level is not None
        level *= 1.0 + float(np.mean(daily_returns))
        result.append(BenchmarkPoint(session, level, "valued", None))
    return tuple(result)


def align_benchmarks(
    daily: Sequence[DailyPortfolioPoint],
    benchmarks: Mapping[str, BenchmarkInput],
    *,
    bars: pd.DataFrame,
    membership: MembershipEvidence,
    corporate_actions: CorporateActionEvidence,
) -> tuple[tuple[str, tuple[BenchmarkPoint, ...]], ...]:
    sessions = tuple(point.session for point in daily)
    aligned: dict[str, tuple[BenchmarkPoint, ...]] = {
        "equal_weight_universe": _equal_weight_path(sessions, bars, membership, corporate_actions)
    }
    for name in sorted(_REQUIRED_BENCHMARKS):
        benchmark = benchmarks[name]
        by_date = {level.session: level.value for level in benchmark.levels_data}
        base: float | None = None
        points: list[BenchmarkPoint] = []
        broken = False
        for session in sessions:
            if broken:
                points.append(
                    BenchmarkPoint(session, None, "unavailable", "benchmark_path_unavailable")
                )
                continue
            raw = by_date.get(session)
            value = _optional_number(raw, field=f"{name} benchmark", positive=True)
            if value is None:
                points.append(
                    BenchmarkPoint(session, None, "unavailable", "missing_benchmark_level")
                )
                broken = True
                continue
            if base is None:
                base = value
            points.append(BenchmarkPoint(session, value / base, "valued", None))
        aligned[name] = tuple(points)
    return tuple(sorted(aligned.items()))


def validate_backtest_inputs(
    *,
    strategy: StrategyRecipe,
    factor_scores: pd.DataFrame,
    bars: BarEvidence,
    membership: MembershipEvidence,
    benchmarks: Mapping[str, BenchmarkInput],
    initial_cash: float,
    calendar: TradingCalendar,
    calendar_evidence: CalendarEvidence,
    max_rows: int,
    scenario: ExecutionScenario | None = None,
    simulation_bounds: SimulationBounds | None = None,
    require_complete_benchmarks: bool = True,
) -> None:
    if not isinstance(strategy, StrategyRecipe):
        raise ValueError("strategy must be a StrategyRecipe")
    _finite_number(initial_cash, field="initial_cash", minimum=1e-12)
    if type(max_rows) is not int or max_rows <= 0:
        raise ValueError("resource limit must be a positive integer")
    if not isinstance(bars, BarEvidence):
        raise ValueError("bars must be authority-verified BarEvidence")
    if not isinstance(membership, MembershipEvidence):
        raise ValueError("membership must be authority-verified MembershipEvidence")
    if not isinstance(calendar_evidence, CalendarEvidence):
        raise ValueError("calendar evidence is invalid")
    if not isinstance(benchmarks, Mapping):
        raise ValueError("benchmarks must be a mapping of BenchmarkInput values")
    if not all(type(name) is str and name in _REQUIRED_BENCHMARKS for name in benchmarks):
        raise ValueError("benchmark names must be exact allowlisted strings")
    score_required = {"session", "ticker", "available_at"} | {
        factor.factor_version_id for factor in strategy.factors
    }
    score_columns = _strict_frame_columns(factor_scores, field="factor score frame")
    if score_columns != score_required:
        raise ValueError("factor score columns must match the exact strategy schema")
    if factor_scores.empty:
        raise ValueError("factor score frame cannot be empty")
    if factor_scores.attrs:
        raise ValueError("factor score frame attrs are not allowlisted")
    bar_frame = bars.to_frame()
    membership_map = membership.as_mapping()
    input_rows = (
        len(factor_scores)
        + len(bar_frame)
        + sum(
            len(item.levels_data) if isinstance(item, BenchmarkInput) else 0
            for item in benchmarks.values()
        )
        + sum(len(members) for members in membership_map.values())
    )
    if input_rows > max_rows:
        raise ValueError("backtest resource limit exceeded")
    if factor_scores.duplicated(["session", "ticker"]).any():
        raise ValueError("duplicate factor score rows are invalid")
    score_sessions = tuple(
        _strict_date(value, field="factor score session") for value in factor_scores["session"]
    )
    bar_sessions = tuple(_strict_date(value, field="bar session") for value in bar_frame["session"])
    if any(not calendar.is_session(session) for session in set((*score_sessions, *bar_sessions))):
        raise ValueError("all observations must use exact XNYS sessions")
    for observed in factor_scores["available_at"]:
        if (
            not isinstance(observed, datetime)
            or observed.tzinfo is None
            or observed.utcoffset() is None
        ):
            raise ValueError("factor score available_at must be a timezone-aware datetime")
    for factor in strategy.factors:
        for value in factor_scores[factor.factor_version_id]:
            _optional_number(value, field="factor scores")
    if (
        factor_scores["ticker"]
        .map(lambda value: _ticker(value, field="factor score ticker"))
        .isna()
        .any()
    ):
        raise AssertionError("unreachable")
    score_tickers = set(factor_scores["ticker"])
    bar_tickers = set(bar_frame["ticker"])
    if not score_tickers.issubset(bar_tickers):
        raise ValueError("factor scores contain unknown symbols")
    for members in membership_map.values():
        if not members.issubset(bar_tickers):
            raise ValueError("historical membership contains unknown symbols")
    if require_complete_benchmarks and set(benchmarks) != _REQUIRED_BENCHMARKS:
        raise ValueError("SPY, QQQ, and formal_strategy benchmarks are required exactly")
    for name, benchmark in benchmarks.items():
        if not isinstance(benchmark, BenchmarkInput):
            raise ValueError(f"{name} benchmark must be a BenchmarkInput")
    if scenario is not None and not isinstance(scenario, ExecutionScenario):
        raise ValueError("scenario must be an ExecutionScenario")
    if simulation_bounds is not None and not isinstance(simulation_bounds, SimulationBounds):
        raise ValueError("simulation bounds are invalid")
    if simulation_bounds is not None:
        _sessions_in_bounds(simulation_bounds, calendar)
    component_sessions = [
        *score_sessions,
        *bar_sessions,
        *(record.session for record in membership.records),
        *(level.session for benchmark in benchmarks.values() for level in benchmark.levels_data),
    ]
    if simulation_bounds is not None:
        component_sessions.extend((simulation_bounds.start_session, simulation_bounds.end_session))
    expected_calendar = CalendarEvidence.from_calendar(
        calendar,
        SimulationBounds(min(component_sessions), calendar.next_session(max(component_sessions))),
    )
    if calendar_evidence.checksum != expected_calendar.checksum:
        raise ValueError("repository calendar evidence does not match backtest inputs")
    _validate_materialized_availability(
        calendar_evidence,
        membership=membership,
        benchmarks=benchmarks,
        corporate_actions=bars.corporate_actions,
    )


def _resolve_bounds(
    factor_scores: pd.DataFrame,
    benchmarks: Mapping[str, BenchmarkInput],
    strategy: StrategyRecipe,
    scenario: ExecutionScenario,
    calendar: TradingCalendar,
    explicit: SimulationBounds | None,
) -> SimulationBounds:
    if explicit is not None:
        return explicit
    signals = rebalance_sessions(factor_scores, strategy.rebalance_rule, calendar=calendar)
    benchmark_sessions = [
        level.session for benchmark in benchmarks.values() for level in benchmark.levels_data
    ]
    if not benchmark_sessions:
        raise ValueError("benchmark paths cannot be empty")
    start = (
        min(
            execution_session_for(signal, scenario.execution, calendar=calendar)
            for signal in signals
        )
        if signals
        else min(benchmark_sessions)
    )
    end = max(benchmark_sessions)
    if end < start:
        raise ValueError("derived simulation bounds are empty")
    return SimulationBounds(start, end)


def _input_checksum(
    *,
    strategy: StrategyRecipe,
    factor_scores: pd.DataFrame,
    evidence: PortfolioBacktestEvidenceBundle,
    scenario: ExecutionScenario,
    initial_cash: float,
    bounds: SimulationBounds,
) -> str:
    payload = {
        "schema_version": 4,
        "strategy": strategy.to_json(),
        "scenario": scenario.to_json(),
        "initial_cash": initial_cash,
        "simulation_bounds": bounds.to_json(),
        "factor_scores": _frame_manifest(factor_scores),
        "evidence": evidence.to_json(),
    }
    return canonical_checksum(payload)


def _validate_materialized_availability(
    calendar_evidence: CalendarEvidence,
    *,
    membership: MembershipEvidence,
    benchmarks: Mapping[str, BenchmarkInput],
    corporate_actions: CorporateActionEvidence,
) -> None:
    closes = {record.session: record.close_at for record in calendar_evidence.sessions}
    opens = {record.session: record.open_at for record in calendar_evidence.sessions}
    ordered_sessions = tuple(record.session for record in calendar_evidence.sessions)
    next_open_by_session = {
        session: opens[ordered_sessions[index + 1]]
        for index, session in enumerate(ordered_sessions[:-1])
    }
    for record in membership.records:
        close_at = closes.get(record.session)
        if close_at is not None and record.available_at > close_at:
            raise ValueError("membership availability disagrees with calendar evidence")
    for benchmark in benchmarks.values():
        for level in benchmark.levels_data:
            close_at = closes.get(level.session)
            next_open = next_open_by_session.get(level.session)
            if close_at is not None and (
                next_open is None or not close_at <= level.available_at < next_open
            ):
                raise ValueError("benchmark availability disagrees with calendar evidence")
    for action in corporate_actions.actions:
        prior = [session for session in closes if session < action.ex_session]
        close_at = closes[max(prior)] if prior else None
        if close_at is not None and action.available_at > close_at:
            raise ValueError("corporate action availability disagrees with calendar evidence")


class PortfolioBacktester:
    def __init__(
        self,
        *,
        calendar: TradingCalendar | None = None,
        max_rows: int = 2_000_000,
    ) -> None:
        self._calendar = calendar or TradingCalendar()
        if type(max_rows) is not int or max_rows <= 0:
            raise ValueError("resource limit must be a positive integer")
        self._max_rows = max_rows

    def run(
        self,
        *,
        strategy: StrategyRecipe,
        factor_scores: pd.DataFrame,
        evidence: PortfolioBacktestEvidenceBundle,
        scenario: ExecutionScenario,
        initial_cash: float,
        simulation_bounds: SimulationBounds | None = None,
    ) -> StrategyBacktestResult:
        if not isinstance(evidence, PortfolioBacktestEvidenceBundle):
            raise ValueError("evidence must be a repository-produced bundle")
        evidence.validate()
        if not isinstance(strategy, StrategyRecipe):
            raise ValueError("strategy must be a StrategyRecipe")
        if not isinstance(scenario, ExecutionScenario):
            raise ValueError("scenario must be an ExecutionScenario")
        _finite_number(initial_cash, field="initial_cash", minimum=1e-12)
        bars = evidence.bars
        membership = evidence.membership
        benchmarks = evidence.benchmark_mapping()
        validate_backtest_inputs(
            strategy=strategy,
            factor_scores=factor_scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            initial_cash=initial_cash,
            calendar=self._calendar,
            calendar_evidence=evidence.calendar,
            max_rows=self._max_rows,
            scenario=scenario,
            simulation_bounds=simulation_bounds,
            require_complete_benchmarks=evidence.status == "completed",
        )
        if evidence.status == "unavailable":
            unavailable_checksum = canonical_checksum(
                {
                    "schema_version": 4,
                    "strategy": strategy.to_json(),
                    "factor_scores": _frame_manifest(factor_scores),
                    "evidence": evidence.to_json(),
                    "scenario": scenario.to_json(),
                    "initial_cash": float(initial_cash),
                    "simulation_bounds": (
                        None if simulation_bounds is None else simulation_bounds.to_json()
                    ),
                }
            )
            return StrategyBacktestResult.create(
                strategy=strategy,
                scenario=scenario,
                daily=(),
                trades=(),
                rejections=(),
                benchmarks=(),
                input_checksum=unavailable_checksum,
                status="unavailable",
                reason_code=evidence.reason_code,
            )
        bounds = _resolve_bounds(
            factor_scores,
            benchmarks,
            strategy,
            scenario,
            self._calendar,
            simulation_bounds,
        )
        axis = _sessions_in_bounds(bounds, self._calendar)
        ordered_bars = bars.to_frame().sort_values(["session", "ticker"], kind="stable")
        benchmark_sessions = tuple(
            level.session for benchmark in benchmarks.values() for level in benchmark.levels_data
        )
        membership_sessions = tuple(record.session for record in membership.records)
        calendar_end = max(
            bounds.end_session,
            max(ordered_bars["session"]),
            max(factor_scores["session"]),
            max(benchmark_sessions),
            max(membership_sessions),
        )
        calendar_bounds = SimulationBounds(
            min(
                bounds.start_session,
                min(ordered_bars["session"]),
                min(factor_scores["session"]),
                min(benchmark_sessions),
                min(membership_sessions),
            ),
            self._calendar.next_session(calendar_end),
        )
        expected_calendar = CalendarEvidence.from_calendar(self._calendar, calendar_bounds)
        if evidence.calendar.checksum != expected_calendar.checksum:
            raise ValueError("repository calendar evidence does not match backtest inputs")
        calendar_evidence = evidence.calendar
        _validate_materialized_availability(
            calendar_evidence,
            membership=membership,
            benchmarks=benchmarks,
            corporate_actions=bars.corporate_actions,
        )
        input_checksum = _input_checksum(
            strategy=strategy,
            factor_scores=factor_scores,
            evidence=evidence,
            scenario=scenario,
            initial_cash=float(initial_cash),
            bounds=bounds,
        )
        ordered_scores = factor_scores.sort_values(["session", "ticker"], kind="stable").copy()
        membership_map = membership.as_mapping()
        signals = tuple(
            signal
            for signal in rebalance_sessions(
                ordered_scores, strategy.rebalance_rule, calendar=self._calendar
            )
            if bounds.start_session
            <= execution_session_for(signal, scenario.execution, calendar=self._calendar)
            <= bounds.end_session
        )
        unavailable_reason: str | None = None
        if bars.corporate_actions.status != "complete":
            unavailable_reason = "corporate_action_evidence_unavailable"
        elif scenario.execution == "next_vwap" and not bars.has_vwap:
            unavailable_reason = "provider_vwap_unavailable"
        if unavailable_reason is not None:
            rejections = (
                tuple(
                    StrategyRejection(
                        signal,
                        execution_session_for(signal, scenario.execution, calendar=self._calendar),
                        "*",
                        "provider_vwap_unavailable",
                        0.0,
                    )
                    for signal in signals
                )
                if unavailable_reason == "provider_vwap_unavailable"
                else ()
            )
            account = PortfolioAccount.create(initial_cash)
            daily = mark_to_market_until_next_rebalance(account, ordered_bars, axis)
            aligned = align_benchmarks(
                daily,
                benchmarks,
                bars=ordered_bars,
                membership=membership,
                corporate_actions=bars.corporate_actions,
            )
            return StrategyBacktestResult.create(
                strategy=strategy,
                scenario=scenario,
                daily=daily,
                trades=(),
                rejections=rejections,
                benchmarks=aligned,
                input_checksum=input_checksum,
                status="unavailable",
                reason_code=unavailable_reason,
            )

        account = PortfolioAccount.create(initial_cash)
        pending: dict[date, _PendingBatch] = {}
        trades: list[StrategyTrade] = []
        rejections: list[StrategyRejection] = []
        daily: list[DailyPortfolioPoint] = []
        corporate_action_applications: list[CorporateActionApplication] = []
        signal_set = set(signals)
        first_event = min((*signals, bounds.start_session))
        event_axis = _sessions_in_bounds(
            SimulationBounds(first_event, bounds.end_session), self._calendar
        )
        for session in event_axis:
            session_trades: tuple[StrategyTrade, ...] = ()
            turnover_denominator: dict[date, float] = {}
            actions = _actions_on(bars.corporate_actions, session)
            batch = pending.pop(session, None)
            if batch is not None:
                batch, pending_error = _adjust_pending_for_splits(
                    batch,
                    actions,
                    whole_shares=scenario.whole_shares,
                )
                if pending_error is not None:
                    aligned = align_benchmarks(
                        daily,
                        benchmarks,
                        bars=ordered_bars,
                        membership=membership,
                        corporate_actions=bars.corporate_actions,
                    )
                    return StrategyBacktestResult.create(
                        strategy=strategy,
                        scenario=scenario,
                        daily=tuple(daily),
                        trades=tuple(trades),
                        rejections=tuple(rejections),
                        benchmarks=aligned,
                        input_checksum=input_checksum,
                        status="unavailable",
                        reason_code=pending_error,
                        corporate_actions=tuple(corporate_action_applications),
                    )
            account, applications, action_error = _apply_corporate_actions(
                account, actions, whole_shares=scenario.whole_shares
            )
            if action_error is not None:
                aligned = align_benchmarks(
                    daily,
                    benchmarks,
                    bars=ordered_bars,
                    membership=membership,
                    corporate_actions=bars.corporate_actions,
                )
                return StrategyBacktestResult.create(
                    strategy=strategy,
                    scenario=scenario,
                    daily=tuple(daily),
                    trades=tuple(trades),
                    rejections=tuple(rejections),
                    benchmarks=aligned,
                    input_checksum=input_checksum,
                    status="unavailable",
                    reason_code=action_error,
                    corporate_actions=tuple(corporate_action_applications),
                )
            corporate_action_applications.extend(applications)
            if batch is not None:
                accepted, rejected = validate_orders(
                    batch.orders,
                    ordered_bars,
                    account,
                    scenario,
                    calendar=self._calendar,
                    corporate_actions=bars.corporate_actions,
                )
                rejections.extend(rejected)
                if accepted:
                    account, session_trades = execute_orders(account, accepted)
                    trades.extend(session_trades)
                    turnover_denominator[session] = batch.sizing_nav
            if session >= bounds.start_session:
                daily.extend(
                    mark_to_market_until_next_rebalance(
                        account,
                        ordered_bars,
                        (session,),
                        trades_by_session={session: session_trades},
                        turnover_denominators=turnover_denominator,
                    )
                )
            if session not in signal_set:
                continue
            execution_session = execution_session_for(
                session, scenario.execution, calendar=self._calendar
            )
            targets, score_rejections = _score_plan(
                ordered_scores,
                membership_map,
                session,
                strategy,
                execution_session=execution_session,
                calendar=self._calendar,
                calendar_evidence=calendar_evidence,
            )
            rejections.extend(score_rejections)
            if not targets:
                continue
            price_rejections = _signal_pricing_failures(
                account, targets, ordered_bars, session, execution_session
            )
            rejections.extend(price_rejections)
            if price_rejections:
                continue
            orders = whole_share_orders(
                account,
                targets,
                ordered_bars,
                execution_session,
                signal_session=session,
                execution=scenario.execution,
                whole_shares=scenario.whole_shares,
                scenario=scenario,
            )
            lookup = _bar_lookup(ordered_bars)
            sizing_nav = account.cash + sum(
                shares * (_valid_price(lookup.get((session, ticker)), "close") or 0.0)
                for ticker, shares in account.holdings
            )
            pending[execution_session] = _PendingBatch(orders, sizing_nav)
        aligned = align_benchmarks(
            daily,
            benchmarks,
            bars=ordered_bars,
            membership=membership,
            corporate_actions=bars.corporate_actions,
        )
        return StrategyBacktestResult.create(
            strategy=strategy,
            scenario=scenario,
            daily=tuple(daily),
            trades=tuple(trades),
            rejections=tuple(
                sorted(
                    rejections,
                    key=lambda item: (
                        item.signal_session,
                        item.session,
                        item.ticker,
                        item.code,
                    ),
                )
            ),
            benchmarks=aligned,
            input_checksum=input_checksum,
            corporate_actions=tuple(corporate_action_applications),
        )
