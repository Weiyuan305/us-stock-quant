from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from types import MappingProxyType
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd
from sqlalchemy import select

from us_stock_quant.domain.market_evidence import EvidenceRequest
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.operations import OperationFailure
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.macos_notifications import OperationNotification
from us_stock_quant.infrastructure.operations_repository import (
    OperationsRepository,
    StoredOperationsRun,
)
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION

_NEW_YORK = ZoneInfo("America/New_York")
_SCHEDULE_POLICY = "northstar-local-operations-v2"


@dataclass(frozen=True, slots=True)
class DueOperation:
    target_session: date
    trigger_kind: str
    input_checksum: str


class OperationsSchedule:
    def __init__(self, *, close_grace: timedelta = timedelta(minutes=30)) -> None:
        if not timedelta() <= close_grace <= timedelta(hours=4):
            raise ValueError("operations close grace is invalid")
        self.close_grace = close_grace
        self.calendar = xcals.get_calendar("XNYS")

    @staticmethod
    def _aware(value: datetime) -> datetime:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("operations schedule time must be timezone-aware")
        return value.astimezone(UTC)

    def target_session(self, now: datetime) -> date:
        observed = self._aware(now)
        local_date = observed.astimezone(_NEW_YORK).date()
        timestamp = pd.Timestamp(local_date)
        if self.calendar.is_session(timestamp):
            close = self.calendar.session_close(timestamp).to_pydatetime().astimezone(UTC)
            if observed >= close + self.close_grace:
                return local_date
            return self.calendar.previous_session(timestamp).date()
        return self.calendar.date_to_session(timestamp, direction="previous").date()

    def due(
        self,
        now: datetime,
        *,
        last_completed_session: date | None = None,
    ) -> tuple[DueOperation, ...]:
        target = self.target_session(now)
        if last_completed_session is None:
            sessions = (target,)
        elif last_completed_session >= target:
            return ()
        else:
            axis = tuple(
                item.date()
                for item in self.calendar.sessions_in_range(last_completed_session, target)
                if item.date() > last_completed_session
            )
            if len(axis) > 32:
                raise RuntimeError("operations catch-up exceeds the fixed bound")
            sessions = axis
        return tuple(
            DueOperation(
                target_session=session,
                trigger_kind="scheduled" if session == target else "catch_up",
                input_checksum=canonical_checksum(
                    {
                        "policy": _SCHEDULE_POLICY,
                        "target_session": session.isoformat(),
                        "trigger_kind": "scheduled" if session == target else "catch_up",
                    }
                ),
            )
            for session in sessions
        )

    def next_due_at(self, now: datetime) -> datetime:
        observed = self._aware(now)
        target = self.target_session(observed)
        next_session = self.calendar.next_session(pd.Timestamp(target))
        return (
            self.calendar.session_close(next_session).to_pydatetime().astimezone(UTC)
            + self.close_grace
        )


@dataclass(frozen=True, slots=True)
class OperationPhaseOutcome:
    status: str
    output_checksum: str | None
    failure: OperationFailure | None

    def __post_init__(self) -> None:
        if self.status not in {"succeeded", "partial", "failed", "skipped"}:
            raise ValueError("operation phase outcome is invalid")
        if self.output_checksum is not None and (
            type(self.output_checksum) is not str
            or len(self.output_checksum) != 64
            or any(character not in "0123456789abcdef" for character in self.output_checksum)
        ):
            raise ValueError("operation phase outcome is invalid")
        if self.failure is not None and not isinstance(self.failure, OperationFailure):
            raise ValueError("operation phase outcome is invalid")
        if self.status == "succeeded" and (
            self.output_checksum is None or self.failure is not None
        ):
            raise ValueError("operation phase outcome is invalid")
        if self.status in {"partial", "failed"} and self.failure is None:
            raise ValueError("operation phase outcome is invalid")
        if self.status == "skipped" and self.failure is not None:
            raise ValueError("operation phase outcome is invalid")

    @classmethod
    def succeeded(cls, output_checksum: str) -> OperationPhaseOutcome:
        return cls("succeeded", output_checksum, None)

    @classmethod
    def partial(
        cls,
        failure: OperationFailure,
        output_checksum: str | None = None,
    ) -> OperationPhaseOutcome:
        return cls("partial", output_checksum, failure)

    @classmethod
    def failed(cls, failure: OperationFailure) -> OperationPhaseOutcome:
        return cls("failed", None, failure)

    @classmethod
    def skipped(cls, phase: str) -> OperationPhaseOutcome:
        return cls("skipped", canonical_checksum({"phase": phase, "status": "skipped"}), None)


@dataclass(frozen=True, slots=True)
class OperationsExecutionResult:
    id: str
    target_session: date
    status: str
    phases: tuple[str, ...]
    safe_failure: OperationFailure | None
    output_checksum: str | None


@dataclass(frozen=True, slots=True)
class OperationsRuntimeStatus:
    runner: str
    last_completed_session: date | None
    current_run: OperationsExecutionResult | None
    next_due_at: datetime
    generated_at: datetime


class BackupPort(Protocol):
    def create(self, kind: str) -> object: ...


class _UnavailableBackupPort:
    def create(self, kind: str) -> object:
        del kind
        return None


class LocalResearchOperationHandlers:
    def __init__(
        self,
        *,
        database: Any,
        live_publication: Any,
        portfolios: Any,
        holding_sync: Any,
        news: Any,
        data: Any,
        market_evidence: Any | None,
        corporate_actions: Any | None,
        capital_reference: Any,
        health: Callable[[], bool],
        backup: BackupPort | None = None,
        backtests: Any | None = None,
        data_bootstrap: Any | None = None,
        research_universe: Any | None = None,
        data_authorities: Any | None = None,
    ) -> None:
        self.database = database
        self.live_publication = live_publication
        self.portfolios = portfolios
        self.holding_sync = holding_sync
        self.news = news
        self.data = data
        self.market_evidence = market_evidence
        self.corporate_actions = corporate_actions
        self.capital_reference = capital_reference
        self.backtests = backtests
        self.data_bootstrap = data_bootstrap
        self.research_universe = research_universe
        self.data_authorities = data_authorities
        self.health = health
        self.backup = backup or _UnavailableBackupPort()

    def mapping(self) -> dict[str, PhaseHandler]:
        return {
            "schema_audit": self.schema_audit,
            "pre_backup": lambda target, identity: self.backup_phase("daily", target, identity),
            "data_bootstrap": self.bootstrap_data,
            "live_publication": self.live_refresh,
            "strategy_validation": self.strategy_validation,
            "holding_overlay": self.holding_overlay,
            "news": self.news_refresh,
            "evidence": self.evidence,
            "capital_readiness": self.capital_readiness,
            "health": self.health_check,
            "post_backup": lambda target, identity: self.backup_phase("daily", target, identity),
        }

    def schema_audit(self, target: date, identity: str) -> OperationPhaseOutcome:
        del target, identity
        self.database.initialize()
        return OperationPhaseOutcome.succeeded(
            canonical_checksum({"schema_revision": CURRENT_SCHEMA_REVISION})
        )

    def backup_phase(self, kind: str, target: date, identity: str) -> OperationPhaseOutcome:
        del target, identity
        result = self.backup.create(kind)
        if result is None:
            return OperationPhaseOutcome.skipped("backup")
        checksum = getattr(result, "checksum", None) or getattr(result, "manifest_checksum", None)
        if type(checksum) is not str:
            raise RuntimeError("backup result is invalid")
        return OperationPhaseOutcome.succeeded(checksum)

    def live_refresh(self, target: date, identity: str) -> OperationPhaseOutcome:
        del identity
        if self.data is not None and self.data_authorities is not None:
            try:
                active = self.data.active_snapshot(DataMode.LIVE)
                authority = self.data_authorities.active_status()
            except (KeyError, RuntimeError, ValueError):
                active = None
                authority = None
            formal = (
                authority.get("formal_data_available") if isinstance(authority, Mapping) else None
            )
            if (
                active is not None
                and getattr(active, "mode", None) is DataMode.LIVE
                and getattr(active, "latest_session", None) == target
                and getattr(getattr(active, "state", None), "value", None) in {"fresh", "partial"}
                and isinstance(authority, Mapping)
                and authority.get("snapshot_id") == getattr(active, "id", None)
                and isinstance(formal, Mapping)
                and formal.get("historical_backtest") is True
                and formal.get("live_decision") is True
            ):
                return OperationPhaseOutcome.succeeded(
                    canonical_checksum(
                        {
                            "snapshot_id": active.id,
                            "session": active.latest_session.isoformat(),
                            "state": active.state.value,
                        }
                    )
                )
        snapshot = self.live_publication.run(years=10)
        if snapshot.mode is not DataMode.LIVE or snapshot.latest_session != target:
            raise RuntimeError("LIVE publication target session disagrees")
        return OperationPhaseOutcome.succeeded(
            canonical_checksum(
                {
                    "snapshot_id": snapshot.id,
                    "session": snapshot.latest_session.isoformat(),
                    "state": snapshot.state.value,
                }
            )
        )

    def bootstrap_data(self, target: date, identity: str) -> OperationPhaseOutcome:
        del identity
        if self.data_bootstrap is None or self.research_universe is None:
            return OperationPhaseOutcome.skipped("optional_twelve_split_check")
        rows = self.research_universe.symbols()
        research_symbols = tuple(
            sorted(
                {
                    str(item["ticker"]).strip().upper().replace(".", "-")
                    for item in rows
                    if isinstance(item, Mapping) and item.get("ticker")
                }
            )
        )
        portfolio = self.portfolios.default(DataMode.LIVE)
        holdings = tuple(
            sorted(
                {
                    str(item["ticker"]).strip().upper().replace(".", "-")
                    for item in (() if portfolio is None else portfolio.get("positions", ()))
                    if isinstance(item, Mapping) and item.get("ticker")
                }
            )
        )
        scope = tuple(sorted({*research_symbols, *holdings, "SPY", "QQQ"}))
        if not research_symbols or len(scope) > 100:
            return OperationPhaseOutcome.partial(
                OperationFailure("point_in_time_incomplete", False),
                canonical_checksum({"state": "point_in_time_incomplete", "session": target}),
            )
        start = target - timedelta(days=round(365.25 * 10))
        split_candidates: tuple[str, ...] = ()
        corporate_failure: OperationFailure | None = None
        if self.corporate_actions is not None:
            try:
                coverage = self.corporate_actions.refresh(
                    symbols=scope,
                    start=start,
                    end=target,
                )
                failures = tuple(getattr(coverage, "provider_failures", ()))
                if failures:
                    corporate_failure = OperationFailure(
                        failures[0].code,
                        any(item.retryable for item in failures),
                    )
                split_candidates = tuple(
                    sorted(
                        {
                            str(item.ticker)
                            for item in getattr(coverage, "records", ())
                            if getattr(item, "action_type", None) == "split"
                            and str(getattr(item, "ticker", "")) in scope
                        }
                    )
                )
            except EvidenceProviderError as error:
                corporate_failure = self._evidence_failure(error)
        if not split_candidates:
            return OperationPhaseOutcome.skipped("no_split_candidates")
        self.data_bootstrap.enqueue_scope(
            split_candidates,
            start,
            target,
            split_candidates=split_candidates,
        )
        progress = self.data_bootstrap.run_once(limit=100)
        checksum = getattr(progress, "checksum", None) or canonical_checksum(
            {
                "completed": progress.completed,
                "total": progress.total,
                "next_retry_at": progress.next_retry_at,
                "blocking_reasons": list(progress.blocking_reasons),
            }
        )
        if progress.completed == progress.total and not progress.blocking_reasons:
            if corporate_failure is not None:
                return OperationPhaseOutcome.partial(corporate_failure, checksum)
            return OperationPhaseOutcome.succeeded(checksum)
        if (
            progress.completed > 0
            and progress.completed < progress.total
            and progress.next_retry_at is None
            and set(progress.blocking_reasons) == {"schema_changed"}
        ):
            return OperationPhaseOutcome.succeeded(checksum)
        if set(progress.blocking_reasons) == {"license_missing"}:
            return OperationPhaseOutcome.skipped("optional_twelve_split_check")
        priority = {
            "license_missing": 0,
            "reauthorization_required": 1,
            "rate_limited": 2,
            "bootstrap_in_progress": 3,
            "provider_unavailable": 4,
            "schema_changed": 5,
            "evidence_mismatch": 6,
            "point_in_time_incomplete": 7,
        }
        reason = (
            min(progress.blocking_reasons, key=priority.__getitem__)
            if (progress.blocking_reasons)
            else "bootstrap_in_progress"
        )
        return OperationPhaseOutcome.partial(
            OperationFailure(
                reason,
                reason in {"rate_limited", "bootstrap_in_progress", "provider_unavailable"},
            ),
            checksum,
        )

    def holding_overlay(self, target: date, identity: str) -> OperationPhaseOutcome:
        del target, identity
        portfolio = self.portfolios.default(DataMode.LIVE)
        if portfolio is None or not portfolio.get("positions"):
            return OperationPhaseOutcome.skipped("holding_overlay")
        portfolio_id = self.holding_sync.sync(portfolio["id"])
        status = self.holding_sync.status(portfolio_id)
        if not isinstance(status, Mapping):
            return OperationPhaseOutcome.partial(
                OperationFailure("holding_sync_partial", True),
                canonical_checksum({"portfolio_id": portfolio_id, "state": "missing"}),
            )
        items = status.get("items")
        ready = (
            status.get("state") == "ready"
            and isinstance(items, list)
            and bool(items)
            and all(isinstance(item, Mapping) and item.get("state") == "ready" for item in items)
        )
        checksum = canonical_checksum(status)
        if ready:
            return OperationPhaseOutcome.succeeded(checksum)
        return OperationPhaseOutcome.partial(
            OperationFailure("holding_sync_partial", True), checksum
        )

    def strategy_validation(self, target: date, identity: str) -> OperationPhaseOutcome:
        del target, identity
        if self.backtests is None:
            return OperationPhaseOutcome.skipped("strategy_validation")
        snapshot = self.data.active_snapshot(DataMode.LIVE)
        backtest_id = self.backtests.create(DataMode.LIVE)
        stored = self.backtests.get(backtest_id)
        if (
            not isinstance(stored, Mapping)
            or stored.get("snapshot_id") != snapshot.id
            or stored.get("mode") != DataMode.LIVE.value
        ):
            raise RuntimeError("strategy validation did not bind the active LIVE snapshot")
        return OperationPhaseOutcome.succeeded(
            canonical_checksum({"backtest_id": backtest_id, "snapshot_id": snapshot.id})
        )

    def news_refresh(self, target: date, identity: str) -> OperationPhaseOutcome:
        del identity
        result = self.news.refresh(
            mode=DataMode.LIVE,
            slot="operations-daily",
            since=datetime.combine(target, datetime.min.time(), tzinfo=UTC),
        )
        checksum = canonical_checksum(
            {
                "run_id": result.run_id,
                "status": result.status.value,
                "sources": result.source_count,
                "events": result.event_count,
            }
        )
        if result.status.value == "partial" and result.source_count > 0 and result.event_count > 0:
            return OperationPhaseOutcome.succeeded(checksum)
        if result.status.value in {"failed", "partial"}:
            return OperationPhaseOutcome.partial(
                OperationFailure("news_refresh_partial", True), checksum
            )
        return OperationPhaseOutcome.succeeded(checksum)

    def _symbols(self) -> tuple[str, ...]:
        bars = self.data.read_frame("bars", DataMode.LIVE)
        symbols = set(bars["ticker"].astype(str).str.upper())
        portfolio = self.portfolios.default(DataMode.LIVE)
        if portfolio is not None:
            symbols.update(item["ticker"] for item in portfolio.get("positions", ()))
        symbols.update({"SPY", "QQQ"})
        result = tuple(sorted(symbols))
        if not result or len(result) > 100:
            raise RuntimeError("public evidence universe is out of bounds")
        return result

    def refresh_evidence(
        self,
        symbols: tuple[str, ...],
        start: date,
        end: date,
    ) -> OperationPhaseOutcome:
        if self.market_evidence is None and self.corporate_actions is None:
            return OperationPhaseOutcome.partial(
                OperationFailure("evidence_entitlement_unavailable", False)
            )
        receipt = None
        sip_failure = None
        if self.market_evidence is not None:
            try:
                receipt = self.market_evidence.capture(
                    EvidenceRequest.sip_daily_bars(symbols, start, end)
                )
            except EvidenceProviderError as error:
                sip_failure = self._evidence_failure(error)
        coverage = None
        corporate_failure = None
        if self.corporate_actions is not None:
            try:
                coverage = self.corporate_actions.refresh(symbols=symbols, start=start, end=end)
            except EvidenceProviderError as error:
                corporate_failure = self._evidence_failure(error)
        provider_failures = () if coverage is None else coverage.provider_failures
        checksum = canonical_checksum(
            {
                "sip_receipt": None if receipt is None else receipt.id,
                "sip_failure": None if sip_failure is None else sip_failure.code,
                "corporate_receipts": [] if coverage is None else list(coverage.receipt_ids),
                "matches": [] if coverage is None else [item.checksum for item in coverage.matches],
                "corporate_failures": [
                    {"provider": item.provider, "code": item.code} for item in provider_failures
                ],
            }
        )
        if sip_failure is not None:
            return OperationPhaseOutcome.partial(sip_failure, checksum)
        if corporate_failure is not None:
            return OperationPhaseOutcome.partial(corporate_failure, checksum)
        if provider_failures:
            failure = OperationFailure(
                provider_failures[0].code,
                any(item.retryable for item in provider_failures),
            )
            return OperationPhaseOutcome.partial(failure, checksum)
        if receipt is None or coverage is None:
            return OperationPhaseOutcome.partial(
                OperationFailure("evidence_entitlement_unavailable", False), checksum
            )
        if not coverage.formal_available:
            return OperationPhaseOutcome.partial(
                OperationFailure("evidence_conflict", False), checksum
            )
        return OperationPhaseOutcome.succeeded(checksum)

    @staticmethod
    def _evidence_failure(error: EvidenceProviderError) -> OperationFailure:
        code = error.code
        if code not in {
            "evidence_authentication_failed",
            "evidence_entitlement_unavailable",
            "evidence_rate_limited",
            "evidence_provider_unavailable",
            "evidence_invalid_response",
        }:
            code = "evidence_invalid_response"
        return OperationFailure(code, error.retryable)

    def evidence(self, target: date, identity: str) -> OperationPhaseOutcome:
        del identity
        if self.data_authorities is not None:
            snapshot = self.data.active_snapshot(DataMode.LIVE)
            status = self.data_authorities.active_status()
            formal = status.get("formal_data_available", {})
            required_sources = {
                "alpaca_sip/us_equity_daily_bars",
                "massive_bars/us_equity_daily_bars",
                "alpaca_corporate_actions/us_equity_corporate_actions",
                "massive_corporate_actions/us_equity_corporate_actions",
                "nasdaq_trader/us_equity_listings",
                "sec_edgar/company_facts",
                "wikimedia_sp500/historical_membership",
                "us_treasury/daily_rates",
            }
            if (
                snapshot.latest_session != target
                or status.get("snapshot_id") != snapshot.id
                or formal != {"historical_backtest": True, "live_decision": True}
                or set(status.get("sources", ())) != required_sources
            ):
                return OperationPhaseOutcome.partial(
                    OperationFailure("evidence_conflict", False),
                    canonical_checksum(status),
                )
            return OperationPhaseOutcome.succeeded(canonical_checksum(status))
        return self.refresh_evidence(self._symbols(), target, target)

    def capital_readiness(self, target: date, identity: str) -> OperationPhaseOutcome:
        del target, identity
        with self.database.session_factory() as session:
            active = session.get(ActiveStrategyORM, DataMode.LIVE.value)
            context = session.scalar(
                select(ResearchContextSnapshotORM)
                .join(
                    QuantResearchRunORM, QuantResearchRunORM.id == ResearchContextSnapshotORM.run_id
                )
                .where(QuantResearchRunORM.state == "succeeded")
                .order_by(ResearchContextSnapshotORM.created_at.desc())
                .limit(1)
            )
        if active is None or context is None:
            return OperationPhaseOutcome.skipped("capital_readiness")
        result = self.capital_reference.assess(active.strategy_version_id, context.id)
        return OperationPhaseOutcome.succeeded(canonical_checksum(result))

    def health_check(self, target: date, identity: str) -> OperationPhaseOutcome:
        del target, identity
        if not self.health():
            return OperationPhaseOutcome.partial(OperationFailure("health_check_failed", True))
        return OperationPhaseOutcome.succeeded(canonical_checksum({"live_consistency": True}))


PhaseHandler = Callable[[date, str], OperationPhaseOutcome]


class OperationsOrchestrator:
    PHASES = (
        "schema_audit",
        "pre_backup",
        "data_bootstrap",
        "live_publication",
        "strategy_validation",
        "holding_overlay",
        "news",
        "evidence",
        "capital_readiness",
        "health",
        "post_backup",
    )
    _FATAL = frozenset({"schema_audit", "pre_backup", "live_publication"})
    _BLOCKING: frozenset[str] = frozenset()
    _FAILURES = MappingProxyType(
        {
            "schema_audit": OperationFailure("schema_audit_failed", False),
            "pre_backup": OperationFailure("backup_failed", True),
            "data_bootstrap": OperationFailure("provider_unavailable", True),
            "live_publication": OperationFailure("live_refresh_failed", True),
            "strategy_validation": OperationFailure("strategy_validation_failed", True),
            "holding_overlay": OperationFailure("holding_sync_partial", True),
            "news": OperationFailure("news_refresh_partial", True),
            "evidence": OperationFailure("evidence_conflict", False),
            "capital_readiness": OperationFailure("capital_readiness_failed", False),
            "health": OperationFailure("health_check_failed", True),
            "post_backup": OperationFailure("backup_failed", True),
        }
    )

    def __init__(
        self,
        repository: OperationsRepository,
        *,
        schedule: OperationsSchedule,
        handlers: Mapping[str, PhaseHandler],
        owner: str,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        lease: timedelta = timedelta(hours=2),
        evidence_refresher: (
            Callable[[tuple[str, ...], date, date], OperationPhaseOutcome] | None
        ) = None,
        notifier: Callable[[OperationNotification], str | None] | None = None,
    ) -> None:
        if set(handlers) != set(self.PHASES):
            raise ValueError("operations phase handlers do not match the fixed policy")
        if type(owner) is not str or not owner or len(owner) > 64:
            raise ValueError("operations owner is invalid")
        self.repository = repository
        self.schedule = schedule
        self.handlers = dict(handlers)
        self.owner = owner
        self.clock = clock
        self.lease = lease
        self.evidence_refresher = evidence_refresher
        self.notifier = notifier

    def status(self, now: datetime | None = None) -> OperationsRuntimeStatus:
        observed = self.clock() if now is None else now
        if observed.tzinfo is None or observed.utcoffset() is None:
            raise ValueError("operations status time must be timezone-aware")
        stored = self.repository.latest()
        current = None if stored is None else self._result(stored)
        runner = (
            "idle"
            if stored is None or stored.status in {"succeeded", "partial", "skipped"}
            else stored.status
        )
        return OperationsRuntimeStatus(
            runner=runner,
            last_completed_session=self.repository.latest_completed_session(),
            current_run=current,
            next_due_at=self.schedule.next_due_at(observed),
            generated_at=observed.astimezone(UTC),
        )

    def evidence_refresh(
        self,
        symbols: tuple[str, ...],
        start: date,
        end: date,
    ) -> OperationPhaseOutcome:
        normalized = tuple(sorted({symbol.strip().upper().replace(".", "-") for symbol in symbols}))
        if (
            self.evidence_refresher is None
            or not normalized
            or len(normalized) > 100
            or any(not symbol or len(symbol) > 16 for symbol in normalized)
            or type(start) is not date
            or type(end) is not date
            or start > end
            or end - start > timedelta(days=3660)
        ):
            raise ValueError("operations evidence refresh scope is invalid")
        return self.evidence_refresher(normalized, start, end)

    def run_due(self, now: datetime | None = None) -> OperationsExecutionResult:
        observed = self.clock() if now is None else now
        due = self.schedule.due(
            observed,
            last_completed_session=self.repository.latest_completed_session(),
        )
        if not due:
            latest = self.repository.latest_completed_session()
            assert latest is not None
            current = self.schedule.due(observed)[0]
            stored = self.repository.get(
                canonical_checksum(
                    {
                        "target_session": latest.isoformat(),
                        "trigger_kind": current.trigger_kind,
                        "input_checksum": canonical_checksum(
                            {
                                "policy": _SCHEDULE_POLICY,
                                "target_session": latest.isoformat(),
                                "trigger_kind": current.trigger_kind,
                            }
                        ),
                    }
                )
            )
            if stored is None:
                raise RuntimeError("completed operations identity is unavailable")
            return self._result(stored)
        result: OperationsExecutionResult | None = None
        for operation in due:
            result = self._run(operation, observed)
            if result.safe_failure is not None and result.safe_failure.code == "backup_failed":
                # All catch-up sessions share the same runtime and backup
                # destination. Retrying every date cannot repair that failure.
                break
        assert result is not None
        self._notify(result)
        return result

    def _run(self, operation: DueOperation, observed: datetime) -> OperationsExecutionResult:
        reservation = self.repository.reserve(
            target_session=operation.target_session,
            trigger_kind=operation.trigger_kind,
            input_checksum=operation.input_checksum,
            owner=self.owner,
            now=observed,
            lease=self.lease,
        )
        if not reservation.acquired:
            stored = self.repository.get(reservation.run_id)
            if stored is None:
                raise RuntimeError("reserved operations run is unavailable")
            return self._result(stored)
        previous = operation.input_checksum
        fatal = False
        blocked = False
        first_failure: OperationFailure | None = None
        fatal_failure: OperationFailure | None = None
        saw_partial = False
        for sequence, phase in enumerate(self.PHASES, start=1):
            step_input = canonical_checksum(
                {"run": operation.input_checksum, "phase": phase, "previous": previous}
            )
            step = self.repository.start_step(
                reservation.run_id,
                sequence=sequence,
                phase=phase,
                input_checksum=step_input,
                owner=self.owner,
                fence=reservation.fence,
                now=self.clock(),
            )
            if step.terminal_status is not None:
                stored = self.repository.get(reservation.run_id)
                assert stored is not None
                existing = max(
                    (item for item in stored.steps if item.sequence == sequence),
                    key=lambda item: item.attempt,
                )
                previous = existing.output_checksum or existing.checksum
                fatal = fatal or (phase in self._FATAL and existing.status == "failed")
                if phase in self._FATAL and existing.status in {"partial", "failed"}:
                    fatal_failure = fatal_failure or existing.failure
                blocked = blocked or (
                    phase in self._BLOCKING and existing.status in {"partial", "failed"}
                )
                saw_partial = saw_partial or existing.status in {"partial", "failed"}
                first_failure = first_failure or existing.failure
                continue
            if fatal or blocked:
                outcome = OperationPhaseOutcome.skipped(phase)
            else:
                try:
                    outcome = self.handlers[phase](operation.target_session, step_input)
                    if not isinstance(outcome, OperationPhaseOutcome):
                        raise TypeError("operation handler returned an invalid outcome")
                except BaseException:
                    outcome = OperationPhaseOutcome.failed(self._FAILURES[phase])
            self.repository.finish_step(
                step.id,
                status=outcome.status,
                output_checksum=outcome.output_checksum,
                failure=outcome.failure,
                owner=self.owner,
                fence=reservation.fence,
                now=self.clock(),
            )
            previous = outcome.output_checksum or canonical_checksum(
                {"phase": phase, "status": outcome.status}
            )
            first_failure = first_failure or outcome.failure
            if phase in self._FATAL and outcome.status in {"partial", "failed"}:
                fatal_failure = fatal_failure or outcome.failure
            saw_partial = saw_partial or outcome.status in {"partial", "failed"}
            fatal = fatal or (phase in self._FATAL and outcome.status in {"partial", "failed"})
            blocked = blocked or (
                phase in self._BLOCKING and outcome.status in {"partial", "failed"}
            )
        status = "failed" if fatal else "partial" if saw_partial else "succeeded"
        stored = self.repository.get(reservation.run_id)
        assert stored is not None
        output_checksum = canonical_checksum(
            {"run": operation.input_checksum, "steps": [item.checksum for item in stored.steps]}
        )
        self.repository.finish_run(
            reservation.run_id,
            status=status,
            output_checksum=output_checksum,
            failure=fatal_failure or first_failure,
            owner=self.owner,
            fence=reservation.fence,
            now=self.clock(),
        )
        completed = self.repository.get(reservation.run_id)
        assert completed is not None
        result = self._result(completed)
        return result

    def _notify(self, result: OperationsExecutionResult) -> None:
        if self.notifier is None or result.status not in {"succeeded", "partial", "failed"}:
            return
        if result.safe_failure is None and result.status != "succeeded":
            return
        code = "refresh_succeeded"
        if result.safe_failure is not None:
            if result.safe_failure.code == "evidence_entitlement_unavailable":
                code = "sip_unavailable"
            elif result.safe_failure.code == "backup_failed":
                code = "backup_failed"
            else:
                return
        try:
            self.notifier(OperationNotification(code, session=result.target_session))  # type: ignore[arg-type]
        except BaseException:
            return

    @classmethod
    def _result(cls, stored: StoredOperationsRun) -> OperationsExecutionResult:
        latest: dict[int, object] = {}
        for step in stored.steps:
            prior = latest.get(step.sequence)
            if prior is None or step.attempt > prior.attempt:  # type: ignore[attr-defined]
                latest[step.sequence] = step
        ordered = tuple(latest[index] for index in sorted(latest))
        failure = stored.failure or next(
            (step.failure for step in ordered if step.failure is not None),  # type: ignore[attr-defined]
            None,
        )
        return OperationsExecutionResult(
            id=stored.id,
            target_session=stored.target_session,
            status=stored.status,
            phases=tuple(step.phase for step in ordered),  # type: ignore[attr-defined]
            safe_failure=failure,
            output_checksum=stored.output_checksum,
        )


__all__ = [
    "DueOperation",
    "OperationPhaseOutcome",
    "OperationsExecutionResult",
    "OperationsOrchestrator",
    "OperationsRuntimeStatus",
    "OperationsSchedule",
]
