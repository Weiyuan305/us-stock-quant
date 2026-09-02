from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import asdict
from datetime import UTC, date, datetime
from typing import Any, Protocol
from uuid import uuid4

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.backtest import run_price_baseline_backtest
from us_stock_quant.domain.decision_risk import atr14_risk_exit
from us_stock_quant.domain.errors import ModeMismatchError, StaleDataError
from us_stock_quant.domain.factors import compute_price_factors
from us_stock_quant.domain.market_regime import (
    MarketRegimeInputs,
    realized_volatility_20,
    realized_volatility_percentile,
    score_regime,
)
from us_stock_quant.domain.models import DataMode, DataState, PortfolioAction, SnapshotRef
from us_stock_quant.domain.money import cents_to_usd, usd_to_cents
from us_stock_quant.domain.performance import build_equal_weight_benchmark, compute_performance
from us_stock_quant.domain.portfolio import (
    TARGET_POSITION_COUNT,
    PortfolioActionItem,
    PortfolioCandidate,
    build_target_portfolio,
)
from us_stock_quant.domain.research import analyze_factor
from us_stock_quant.domain.risk import analyze_return_risk
from us_stock_quant.domain.screening import run_screening
from us_stock_quant.domain.signals import (
    ExperimentManifest,
    canonical_checksum,
    canonical_json,
    signal_batch_key,
)
from us_stock_quant.domain.strategy_evidence import EvidenceCheck, StrategyEvidence
from us_stock_quant.domain.universe_history import (
    assess_membership_coverage,
    membership_by_session,
)
from us_stock_quant.infrastructure.data_authority_repositories import DataAuthorityRepository
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.demo_provider import DemoProvider
from us_stock_quant.infrastructure.orm import (
    BacktestEquityORM,
    BacktestORM,
    BacktestTradeORM,
    DataLicenseAttestationORM,
    ExperimentORM,
    FactorStudyORM,
    PortfolioORM,
    PositionORM,
    ResearchNoteORM,
    ScreeningORM,
    SignalBatchORM,
    SignalORM,
    SignalOutcomeORM,
    StrategyEvidenceORM,
    TodayDecisionORM,
)
from us_stock_quant.infrastructure.repositories import (
    ResearchUnitOfWork,
    ScreeningRecord,
    UnitOfWork,
)
from us_stock_quant.infrastructure.research_repositories import TodayDecisionRecord
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore

from .active_strategy import ActiveStrategyResolver, ResolvedStrategy
from .holding_analysis import HoldingAnalysisService, PortfolioDataNotReadyError
from .holding_decisions import HoldingDecisionBuilder


def jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        value = {str(key): jsonable(item) for key, item in value.items()}
    elif isinstance(value, (list, tuple)):
        value = [jsonable(item) for item in value]
    return json.loads(canonical_json(value))


class DataService:
    def __init__(
        self,
        database: Database,
        store: SnapshotStore,
        demo_provider: DemoProvider,
    ) -> None:
        self.database = database
        self.store = store
        self.demo_provider = demo_provider

    def ensure_demo(self) -> SnapshotRef:
        with UnitOfWork(self.database) as unit:
            active = unit.snapshots.get_active(DataMode.DEMO)
        if active is not None:
            return active

        payload = self.demo_provider.seed_payload
        dataset = self.demo_provider.generate(
            start=date.fromisoformat(payload["start_date"]),
            cutoff=date.fromisoformat(payload["cutoff_date"]),
        )
        checksum = dataset.checksum()
        snapshot_id = f"demo-{checksum[:16]}"
        staged = self.store.stage(
            snapshot_id,
            DataMode.DEMO,
            dataset.frames(),
            {
                **dataset.metadata,
                "dataset_checksum": checksum,
                "latest_session": dataset.latest_session,
                "exclusions": dataset.exclusions,
                "provider_version": "demo-v1",
            },
        )
        manifest = self.store.materialize(staged)
        snapshot = SnapshotRef(
            snapshot_id,
            DataMode.DEMO,
            dataset.latest_session,
            DataState.FRESH,
        )
        with UnitOfWork(self.database) as unit:
            if unit.snapshots.get(snapshot_id) is None:
                unit.snapshots.add(snapshot, manifest, checksum, active=True)
                unit.commit()
        return snapshot

    def live_refresh_lock(self):  # type: ignore[no-untyped-def]
        return self.store.live_refresh_lock()

    def active_snapshot(self, mode: DataMode | None = None) -> SnapshotRef:
        modes = [mode or DataMode.LIVE]
        with UnitOfWork(self.database) as unit:
            for candidate in modes:
                snapshot = unit.snapshots.get_active(candidate)
                if snapshot is not None:
                    return snapshot
        raise KeyError("active_snapshot")

    def manifest(self, mode: DataMode) -> dict[str, Any]:
        snapshot = self.active_snapshot(mode)
        return self.store.manifest_for(mode, snapshot.id)

    def manifest_for_snapshot(self, snapshot_id: str, mode: DataMode) -> dict[str, Any]:
        return self.store.manifest_for(mode, snapshot_id)

    def read_frame(self, name: str, mode: DataMode) -> pd.DataFrame:
        try:
            snapshot = self.active_snapshot(mode)
        except KeyError:
            other = DataMode.LIVE if mode is DataMode.DEMO else DataMode.DEMO
            try:
                other_snapshot = self.active_snapshot(other)
            except KeyError:
                other_snapshot = None
            if other_snapshot is not None:
                raise ModeMismatchError(
                    f"{mode.value} data requested while only {other.value} snapshot is active",
                    details={
                        "refs": [
                            {"id": other_snapshot.id, "mode": other.value},
                            {"id": "requested", "mode": mode.value},
                        ]
                    },
                ) from None
            raise KeyError(name) from None
        manifest = self.store.manifest_for(mode, snapshot.id)
        return self.store.read_frame(manifest, name)

    def read_frame_for_snapshot(self, name: str, snapshot_id: str, mode: DataMode) -> pd.DataFrame:
        manifest = self.store.manifest_for(mode, snapshot_id)
        return self.store.read_frame(manifest, name)

    def status(self, mode: DataMode | None = None) -> dict[str, Any]:
        snapshot = self.active_snapshot(mode)
        manifest = self.manifest(snapshot.mode)
        exclusions = manifest["metadata"].get("exclusions", [])
        return {
            "snapshot_id": snapshot.id,
            "mode": snapshot.mode.value,
            "state": snapshot.state.value,
            "latest_session": snapshot.latest_session,
            "created_at": manifest["created_at"],
            "provider": manifest["metadata"].get("provider"),
            "providers": manifest["metadata"].get("providers", {}),
            "crosscheck_status": manifest["metadata"].get("crosscheck_status"),
            "fundamental_coverage": manifest["metadata"].get("fundamental_coverage"),
            "macro_latest_date": manifest["metadata"].get("macro_latest_date"),
            "symbol_count": manifest["metadata"].get("symbol_count"),
            "partial_count": len(exclusions),
            "exclusions": exclusions,
            "can_generate": snapshot.state in {DataState.FRESH, DataState.PARTIAL},
        }


class DataAuthorityStatusService:
    _SOURCE_ROLES = {
        ("alpaca_sip", "us_equity_daily_bars"): "primary_bars",
        ("twelve_data_bars", "us_equity_daily_bars"): "secondary_bars",
        ("alpaca_corporate_actions", "us_equity_corporate_actions"): ("corporate_actions"),
        ("nasdaq_trader", "us_equity_listings"): "listings",
        ("sec_edgar", "company_facts"): "fundamentals",
        ("wikimedia_sp500", "historical_membership"): "historical_universe",
        ("us_treasury", "daily_rates"): "macro",
    }
    _REASON_PRIORITY = {
        "license_missing": 0,
        "reauthorization_required": 1,
        "rate_limited": 2,
        "bootstrap_in_progress": 3,
        "provider_unavailable": 4,
        "schema_changed": 5,
        "evidence_mismatch": 6,
        "point_in_time_incomplete": 7,
    }

    def __init__(
        self,
        database: Database,
        data: DataService,
        *,
        bootstrap_repository: object | None = None,
        onboarding: object | None = None,
        usage_authority: object | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.database = database
        self.data = data
        self.repository = DataAuthorityRepository()
        self.bootstrap_repository = bootstrap_repository
        self.onboarding = onboarding
        self.usage_authority = usage_authority
        self.clock = clock

    def for_snapshot(self, snapshot_id: str):  # type: ignore[no-untyped-def]
        with self.database.session_factory() as session:
            return tuple(
                manifest
                for purpose in ("historical_backtest", "live_decision")
                if (
                    manifest := self.repository.for_snapshot(
                        session,
                        snapshot_id=snapshot_id,
                        purpose=purpose,
                    )
                )
                is not None
            )

    def active_status(self) -> dict[str, Any]:
        snapshot = self.data.active_snapshot(DataMode.LIVE)
        snapshot_manifest = self.data.manifest_for_snapshot(snapshot.id, DataMode.LIVE)
        expected = snapshot_manifest.get("metadata", {}).get("authority_manifest_checksums", {})
        authorities = {item.purpose: item for item in self.for_snapshot(snapshot.id)}
        checksums = {purpose: item.checksum for purpose, item in authorities.items()}
        formal = {
            purpose: purpose in authorities and expected.get(purpose) == checksums.get(purpose)
            for purpose in ("live_decision", "historical_backtest")
        }
        as_of = max((item.as_of for item in authorities.values()), default=None)
        sources = sorted(
            {
                f"{source.grant.provider}/{source.grant.dataset}"
                for authority in authorities.values()
                for source in authority.sources
            }
        )
        exclusions = sorted(
            {
                (ticker, code)
                for authority in authorities.values()
                for ticker, code in authority.exclusions
            }
        )
        return {
            "snapshot_id": snapshot.id,
            "authority_manifest_checksums": checksums,
            "formal_data_available": formal,
            "as_of": as_of,
            "sources": sources,
            "exclusions": [{"ticker": ticker, "code": code} for ticker, code in exclusions],
        }

    def status(self) -> dict[str, Any]:
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("data authority status clock must be timezone-aware")
        now = now.astimezone(UTC)
        try:
            snapshot = self.data.active_snapshot(DataMode.LIVE)
        except KeyError:
            snapshot = None

        authorities = () if snapshot is None else self.for_snapshot(snapshot.id)
        source_evidence: dict[tuple[str, str], datetime] = {}
        exclusions: list[dict[str, object]] = []
        for authority in authorities:
            for source in authority.sources:
                key = (source.grant.provider, source.grant.dataset)
                current = source_evidence.get(key)
                if current is None or source.latest_available_at > current:
                    source_evidence[key] = source.latest_available_at
            for ticker, code in authority.exclusions:
                exclusions.append(
                    {
                        "code": self._formal_reason(code),
                        "provider": None,
                        "dataset": None,
                        "ticker": ticker,
                    }
                )

        requirements = self._requirements()
        blockers = self._authorization_blockers(requirements, now)
        progress = self._bootstrap_progress(now)
        authorized_keys = {
            (item["provider"], item["dataset"])
            for item in blockers
            if item["code"] in {"license_missing", "reauthorization_required"}
        }
        for reason in progress.blocking_reasons:
            key = ("twelve_data_bars", "us_equity_daily_bars")
            if key not in authorized_keys:
                blockers.append(
                    {
                        "code": reason,
                        "provider": key[0],
                        "dataset": key[1],
                        "ticker": None,
                    }
                )
        blockers.extend(exclusions)
        blockers = self._ordered_blockers(blockers)

        sources = []
        for requirement in requirements:
            key = (str(requirement["provider"]), str(requirement["dataset"]))
            matching_blocker = next(
                (item for item in blockers if (item["provider"], item["dataset"]) == key),
                None,
            )
            latest = source_evidence.get(key)
            sources.append(
                {
                    "provider": key[0],
                    "dataset": key[1],
                    "role": self._SOURCE_ROLES[key],
                    "state": (
                        "ready"
                        if latest is not None
                        else "blocked"
                        if matching_blocker is not None
                        else "awaiting"
                    ),
                    "latest_available_at": latest,
                }
            )

        as_of = max((item.as_of for item in authorities), default=None)
        snapshot_age = None
        if as_of is not None:
            snapshot_age = max(0, int((now - as_of.astimezone(UTC)).total_seconds()))
        if snapshot is not None and blockers:
            state = "using_last_qualified"
        elif snapshot is not None and (
            snapshot.state is not DataState.FRESH or any(item.exclusions for item in authorities)
        ):
            state = "partial"
        elif snapshot is not None:
            state = "ready"
        elif blockers:
            state = str(blockers[0]["code"])
        else:
            state = "bootstrap_in_progress"

        return {
            "state": state,
            "active_snapshot_id": None if snapshot is None else snapshot.id,
            "as_of": as_of,
            "latest_session": (None if snapshot is None else str(snapshot.latest_session)),
            "snapshot_age_seconds": snapshot_age,
            "progress": {
                "completed": progress.completed,
                "total": progress.total,
                "next_retry_at": progress.next_retry_at,
            },
            "blockers": blockers,
            "sources": sources,
        }

    def _requirements(self) -> tuple[dict[str, object], ...]:
        if self.onboarding is not None:
            return tuple(self.onboarding.status())  # type: ignore[attr-defined]
        from us_stock_quant.application.data_authority_onboarding import REQUIREMENTS

        return tuple(
            {
                "provider": item.provider,
                "dataset": item.dataset,
                "document_checksum": None,
            }
            for item in REQUIREMENTS
        )

    def _authorization_blockers(
        self,
        requirements: tuple[dict[str, object], ...],
        now: datetime,
    ) -> list[dict[str, object]]:
        if self.usage_authority is None:
            return []
        blockers: list[dict[str, object]] = []
        for requirement in requirements:
            provider = str(requirement["provider"])
            dataset = str(requirement["dataset"])
            reason = None
            try:
                grant = self.usage_authority.resolve(  # type: ignore[attr-defined]
                    provider=provider,
                    dataset=dataset,
                    purpose="live_decision",
                    now=now,
                )
            except LookupError:
                reason = self._missing_authority_reason(provider, now)
            else:
                checksum = requirement.get("document_checksum")
                if checksum is None or not self._grant_matches_capture(
                    grant.license_attestation_id,
                    str(checksum),
                ):
                    reason = "reauthorization_required"
            if reason is not None:
                blockers.append(
                    {
                        "code": reason,
                        "provider": provider,
                        "dataset": dataset,
                        "ticker": None,
                    }
                )
        return blockers

    def _missing_authority_reason(self, provider: str, now: datetime) -> str:
        try:
            with self.database.session_factory() as session:
                previous = session.scalar(
                    select(DataLicenseAttestationORM)
                    .where(DataLicenseAttestationORM.provider == provider)
                    .order_by(DataLicenseAttestationORM.expires_at.desc())
                    .limit(1)
                )
        except AttributeError:
            previous = None
        if previous is not None and previous.expires_at is not None:
            expiry = previous.expires_at
            if expiry.tzinfo is None or expiry.utcoffset() is None:
                expiry = expiry.replace(tzinfo=UTC)
            if expiry <= now:
                return "reauthorization_required"
        return "license_missing"

    def _grant_matches_capture(self, attestation_id: str, checksum: str) -> bool:
        try:
            with self.database.session_factory() as session:
                attestation = session.get(DataLicenseAttestationORM, attestation_id)
        except AttributeError:
            return True
        return attestation is not None and attestation.document_checksum == checksum

    def _bootstrap_progress(self, now: datetime):  # type: ignore[no-untyped-def]
        from us_stock_quant.domain.data_bootstrap import BootstrapProgress

        if self.bootstrap_repository is None:
            return BootstrapProgress.create(
                completed=0,
                total=0,
                next_retry_at=None,
                blocking_reasons=(),
            )
        return self.bootstrap_repository.progress(now)  # type: ignore[attr-defined,no-any-return]

    @classmethod
    def _ordered_blockers(
        cls,
        blockers: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        deduplicated = {
            (
                item["code"],
                item["provider"],
                item["dataset"],
                item["ticker"],
            ): item
            for item in blockers
        }
        return sorted(
            deduplicated.values(),
            key=lambda item: (
                cls._REASON_PRIORITY[str(item["code"])],
                str(item["provider"] or ""),
                str(item["dataset"] or ""),
                str(item["ticker"] or ""),
            ),
        )

    @staticmethod
    def _formal_reason(code: str) -> str:
        if code in DataAuthorityStatusService._REASON_PRIORITY:
            return code
        if code in {"historical_price_coverage_incomplete", "corporate_action_unconfirmed"}:
            return "point_in_time_incomplete"
        if code in {"secondary_market_data_missing", "secondary_close_missing"}:
            return "bootstrap_in_progress"
        return "provider_unavailable"


class MarketService:
    def __init__(self, data: DataService) -> None:
        self.data = data

    def overview(self, mode: DataMode | None = None) -> dict[str, Any]:
        snapshot = self.data.active_snapshot(mode)
        bars = self.data.read_frame("bars", snapshot.mode)
        market = self.data.read_frame("market", snapshot.mode)
        spy = market[market["series"] == "SPY"].sort_values("session")["value"].astype(float)
        qqq = market[market["series"] == "QQQ"].sort_values("session")["value"].astype(float)
        ten_year = float(market[market["series"] == "TNX"].sort_values("session").iloc[-1]["value"])
        spy_rv20 = realized_volatility_20(spy)
        spy_rv20_percentile = realized_volatility_percentile(spy, lookback=252)
        breadth_values = []
        for _, history in bars.groupby("ticker"):
            closes = history.sort_values("session")["adjusted_close"].astype(float)
            if len(closes) >= 200:
                breadth_values.append(float(closes.iloc[-1] > closes.iloc[-200:].mean()))
        breadth = float(np.mean(breadth_values)) if breadth_values else 0.0
        relative = float(qqq.iloc[-1] / qqq.iloc[-61] - spy.iloc[-1] / spy.iloc[-61])
        regime = score_regime(
            MarketRegimeInputs(
                spy_close=float(spy.iloc[-1]),
                spy_ma50=float(spy.iloc[-50:].mean()),
                spy_ma200=float(spy.iloc[-200:].mean()),
                breadth_above_ma200=breadth,
                spy_rv20=spy_rv20,
                spy_rv20_percentile=spy_rv20_percentile,
                ndx_spy_relative_return_60d=relative,
                ten_year_yield=ten_year,
            )
        )
        return {
            "snapshot_id": snapshot.id,
            "session": snapshot.latest_session,
            "regime": jsonable(asdict(regime)),
            "indices": {
                "SPY": float(spy.iloc[-1]),
                "QQQ": float(qqq.iloc[-1]),
                "SPY_RV20": spy_rv20,
                "SPY_RV20_PERCENTILE": spy_rv20_percentile,
                "TNX": ten_year,
            },
            "breadth": breadth,
        }


class ScreeningService:
    def __init__(
        self,
        database: Database,
        data: DataService,
        *,
        active_strategies: ActiveStrategyResolver | None = None,
    ) -> None:
        self.database = database
        self.data = data
        self.active_strategies = active_strategies or ActiveStrategyResolver(database)

    def _build_frame(self, mode: DataMode) -> pd.DataFrame:
        bars = self.data.read_frame("bars", mode)
        fundamentals = self.data.read_frame("fundamentals", mode).set_index("ticker")
        market = self.data.read_frame("market", mode)
        benchmark = (
            market[market["series"] == "SPY"].sort_values("session")["value"].reset_index(drop=True)
        )
        manifest = self.data.manifest(mode)
        blocked = {
            item["ticker"]
            for item in manifest["metadata"].get("exclusions", [])
            if "ticker" in item
        }
        rows: list[dict[str, Any]] = []
        for ticker, history in bars.groupby("ticker", sort=True):
            if ticker not in fundamentals.index:
                continue
            history = history.sort_values("session").reset_index(drop=True)
            closes = history["adjusted_close"].astype(float)
            if len(closes) < 253:
                continue
            factors = compute_price_factors(
                closes, benchmark.iloc[-len(closes) :].reset_index(drop=True)
            )
            fundamental = fundamentals.loc[ticker]
            risk_exit = atr14_risk_exit(history.iloc[-15:])
            rows.append(
                {
                    "ticker": ticker,
                    "sector": str(history.iloc[-1]["sector"]),
                    "price": float(closes.iloc[-1]),
                    "risk_exit": None if risk_exit is None else float(risk_exit),
                    "median_dollar_volume_20d": float(
                        (history["close"].astype(float) * history["volume"].astype(float))
                        .iloc[-20:]
                        .median()
                    ),
                    "valid_sessions": len(history),
                    "price_coverage": len(history) / len(benchmark),
                    "price_state": "blocked" if ticker in blocked else "fresh",
                    "momentum_12_1": factors.momentum_12_1,
                    "momentum_6_1": factors.momentum_6_1,
                    "roe": fundamental["return_on_equity"],
                    "net_margin": fundamental["net_margin"],
                    "fcf_margin": fundamental["free_cash_flow_margin"],
                    "debt_to_equity": fundamental["debt_to_equity"],
                    "earnings_yield": fundamental["earnings_yield"],
                    "fcf_yield": fundamental["free_cash_flow_yield"],
                    "volatility_63d": factors.volatility_63d,
                    "max_drawdown_252d": factors.max_drawdown_252d,
                    "beta_252d": factors.beta_252d,
                }
            )
        return pd.DataFrame(rows)

    def reference_frame(self, mode: DataMode) -> pd.DataFrame:
        """Return an isolated factor input for sample-out holding scoring."""
        return self._build_frame(mode).copy(deep=True)

    def build_record(
        self,
        snapshot: SnapshotRef,
        resolved: ResolvedStrategy | None,
        *,
        created_at: datetime | None = None,
    ) -> tuple[dict[str, Any], ScreeningRecord]:
        mode = snapshot.mode
        if snapshot.state not in {DataState.FRESH, DataState.PARTIAL}:
            raise StaleDataError(
                "Latest snapshot is not fresh enough to generate signals.",
                details={
                    "snapshot_id": snapshot.id,
                    "latest_session": snapshot.latest_session.isoformat(),
                },
            )
        if (mode is DataMode.LIVE) != (resolved is not None):
            raise ModeMismatchError("LIVE screening requires one formal strategy")
        strategy = "formal-versioned-v1" if resolved is not None else "current-multifactor-v1"
        strategy_version_id = None if resolved is None else resolved.version_id
        key = canonical_checksum(
            {
                "snapshot_id": snapshot.id,
                "strategy": strategy,
                "strategy_version_id": strategy_version_id,
                "session": snapshot.latest_session,
            }
        )
        screening = run_screening(self._build_frame(mode), resolved)
        screening_id = f"screen-{key[:16]}"
        now = created_at or datetime.now(UTC)
        payload = jsonable(
            {
                "id": screening_id,
                "snapshot_id": snapshot.id,
                "mode": mode.value,
                "session": snapshot.latest_session,
                "strategy": strategy,
                "strategy_version_id": strategy_version_id,
                "eligible_count": screening.eligible_count,
                "excluded_count": screening.excluded_count,
                "rows": [row.to_dict() for row in screening.rows],
                "created_at": now,
            }
        )
        return payload, ScreeningRecord(
            screening_id,
            snapshot.id,
            mode,
            snapshot.latest_session,
            strategy,
            payload,
            key,
            now,
            strategy_version_id,
        )

    def create(self, mode: DataMode) -> dict[str, Any]:
        snapshot = self.data.active_snapshot(mode)
        resolved = self.active_strategies.resolve(mode) if mode is DataMode.LIVE else None
        strategy = "formal-versioned-v1" if resolved is not None else "current-multifactor-v1"
        strategy_version_id = None if resolved is None else resolved.version_id
        key = canonical_checksum(
            {
                "snapshot_id": snapshot.id,
                "strategy": strategy,
                "strategy_version_id": strategy_version_id,
                "session": snapshot.latest_session,
            }
        )
        with self.database.session_factory() as session:
            existing = session.scalar(
                select(ScreeningORM).where(ScreeningORM.idempotency_key == key)
            )
            if existing is not None:
                return dict(existing.payload_json)

        payload, record = self.build_record(snapshot, resolved)
        if resolved is not None and self.active_strategies.resolve(mode) != resolved:
            raise StaleDataError(
                "The active strategy changed while building the screening.",
                details={"snapshot_id": snapshot.id},
            )
        try:
            with UnitOfWork(self.database) as unit:
                unit.screenings.add(record)
                unit.commit()
        except IntegrityError:
            with self.database.session_factory() as session:
                existing = session.scalar(
                    select(ScreeningORM).where(ScreeningORM.idempotency_key == key)
                )
                if existing is None:
                    raise
                return dict(existing.payload_json)
        return payload

    def get(self, screening_id: str) -> dict[str, Any] | None:
        with self.database.session_factory() as session:
            row = session.get(ScreeningORM, screening_id)
            return dict(row.payload_json) if row else None

    def latest(self, mode: DataMode | None = None) -> dict[str, Any]:
        snapshot = self.data.active_snapshot(mode)
        strategy_version_id = (
            self.active_strategies.resolve(DataMode.LIVE).version_id
            if snapshot.mode is DataMode.LIVE
            else None
        )
        with self.database.session_factory() as session:
            statement = select(ScreeningORM).where(ScreeningORM.mode == snapshot.mode.value)
            statement = (
                statement.where(ScreeningORM.strategy_version_id == strategy_version_id)
                if strategy_version_id is not None
                else statement.where(ScreeningORM.strategy_version_id.is_(None))
            )
            row = session.scalar(
                statement.order_by(ScreeningORM.created_at.desc(), ScreeningORM.id.desc()).limit(1)
            )
            if row is not None and row.snapshot_id == snapshot.id:
                return dict(row.payload_json)
        return self.create(snapshot.mode)

    def latest_existing(self, mode: DataMode) -> dict[str, Any] | None:
        """Read the active snapshot's latest screening without generating one."""
        snapshot = self.data.active_snapshot(mode)
        strategy_version_id = (
            self.active_strategies.resolve(DataMode.LIVE).version_id
            if mode is DataMode.LIVE
            else None
        )
        with self.database.session_factory() as session:
            statement = select(ScreeningORM).where(
                ScreeningORM.mode == snapshot.mode.value,
                ScreeningORM.snapshot_id == snapshot.id,
            )
            statement = (
                statement.where(ScreeningORM.strategy_version_id == strategy_version_id)
                if strategy_version_id is not None
                else statement.where(ScreeningORM.strategy_version_id.is_(None))
            )
            row = session.scalar(
                statement.order_by(ScreeningORM.created_at.desc(), ScreeningORM.id.desc()).limit(1)
            )
            return dict(row.payload_json) if row is not None else None


class StockService:
    def __init__(
        self,
        data: DataService,
        screenings: ScreeningService,
        *,
        portfolios: PortfolioService | None = None,
        holding_repository: Any | None = None,
    ) -> None:
        self.data = data
        self.screenings = screenings
        self.portfolios = portfolios
        self.holding_repository = holding_repository

    def _ticker_data(
        self, ticker: str, mode: DataMode | None = None
    ) -> tuple[DataMode, pd.DataFrame, pd.Series]:
        snapshot = self.data.active_snapshot(mode)
        ticker = ticker.upper()
        bars = self.data.read_frame("bars", snapshot.mode)
        history = bars[bars["ticker"] == ticker].sort_values("session")
        universe = self.data.read_frame("universe", snapshot.mode)
        match = universe[universe["ticker"] == ticker]
        if history.empty or match.empty:
            raise KeyError(ticker)
        return snapshot.mode, history, match.iloc[0]

    def detail(self, ticker: str, mode: DataMode | None = None) -> dict[str, Any]:
        mode, history, member = self._ticker_data(ticker, mode)
        latest = history.iloc[-1]
        previous = history.iloc[-2]
        screening = self.screenings.latest(mode)
        factor = next((row for row in screening["rows"] if row["ticker"] == ticker.upper()), None)
        return {
            "ticker": ticker.upper(),
            "name": member["name"],
            "sector": member["sector"],
            "session": latest["session"],
            "price": float(latest["adjusted_close"]),
            "change": float(latest["adjusted_close"] / previous["adjusted_close"] - 1),
            "screening": factor,
        }

    def bars(self, ticker: str, range_name: str, mode: DataMode | None = None) -> dict[str, Any]:
        try:
            _, history, _ = self._ticker_data(ticker, mode)
        except KeyError:
            history = self._holding_history(ticker, mode)
        lengths = {"1m": 21, "3m": 63, "6m": 126, "1y": 252, "5y": 1260, "max": len(history)}
        length = lengths.get(range_name, 252)
        selected = history.iloc[-length:]
        columns = ["session", "open", "high", "low", "close", "adjusted_close", "volume"]
        return {
            "ticker": ticker.upper(),
            "range": range_name,
            "bars": jsonable(selected[columns].to_dict("records")),
        }

    def _holding_history(self, ticker: str, mode: DataMode | None) -> pd.DataFrame:
        snapshot = self.data.active_snapshot(mode)
        normalized = ticker.upper()
        if (
            snapshot.mode is not DataMode.LIVE
            or self.portfolios is None
            or self.holding_repository is None
        ):
            raise KeyError(normalized)
        portfolio = self.portfolios.default(DataMode.LIVE)
        positions = [] if portfolio is None else portfolio.get("positions", [])
        if normalized not in {
            str(position.get("ticker", "")).upper()
            for position in positions
            if isinstance(position, Mapping)
        }:
            raise KeyError(normalized)
        holding_snapshot = self.holding_repository.latest_ticker_snapshot(normalized)
        if holding_snapshot is None:
            raise KeyError(normalized)
        return pd.DataFrame(
            [
                {
                    "session": bar.session,
                    "open": bar.adjusted_open,
                    "high": bar.adjusted_high,
                    "low": bar.adjusted_low,
                    "close": bar.adjusted_close,
                    "adjusted_close": bar.adjusted_close,
                    "volume": bar.volume,
                }
                for bar in holding_snapshot.bars
            ]
        ).sort_values("session")

    def factors(self, ticker: str, mode: DataMode | None = None) -> dict[str, Any]:
        mode, _, _ = self._ticker_data(ticker, mode)
        row = next(
            (
                item
                for item in self.screenings.latest(mode)["rows"]
                if item["ticker"] == ticker.upper()
            ),
            None,
        )
        if row is None:
            raise KeyError(ticker)
        return row


class PortfolioService:
    def __init__(
        self,
        database: Database,
        data: DataService,
        screenings: ScreeningService,
        *,
        holding_repository=None,  # type: ignore[no-untyped-def]
        holding_sync_submit=None,  # type: ignore[no-untyped-def]
        active_strategies: ActiveStrategyResolver | None = None,
    ) -> None:
        self.database = database
        self.data = data
        self.screenings = screenings
        self.holding_analysis = HoldingAnalysisService(data, holding_repository)
        self.holding_sync_submit = holding_sync_submit
        self.active_strategies = active_strategies

    @staticmethod
    def _portfolio_ticker(value: object) -> str | None:
        if type(value) is not str:
            return None
        ticker = value.strip().upper().replace(".", "-")
        if (
            not ticker
            or len(ticker) > 16
            or not all(part and part.isascii() and part.isalnum() for part in ticker.split("-"))
        ):
            return None
        return ticker

    def import_portfolio(
        self,
        name: str,
        positions: list[dict[str, Any]],
        *,
        mode: DataMode | None = None,
        cash_balance_usd: object | None = None,
    ) -> dict[str, Any]:
        cash_balance_cents = usd_to_cents(cash_balance_usd)
        snapshot = self.data.active_snapshot(mode)
        universe = set(self.data.read_frame("universe", snapshot.mode)["ticker"].astype(str))
        valid: list[dict[str, Any]] = []
        invalid: set[str] = set()
        seen: set[str] = set()
        for item in positions:
            ticker = self._portfolio_ticker(item.get("ticker"))
            if ticker is None or (snapshot.mode is DataMode.DEMO and ticker not in universe):
                invalid.add(str(item.get("ticker", "")).strip().upper())
                continue
            if ticker in seen:
                raise ValueError(f"portfolio contains duplicate ticker {ticker}")
            seen.add(ticker)
            valid.append({**item, "ticker": ticker})
        if not valid:
            raise ValueError("portfolio contains no valid tickers")
        portfolio_id = f"portfolio-{uuid4().hex[:16]}"
        now = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            session.add(
                PortfolioORM(
                    id=portfolio_id,
                    name=name,
                    mode=snapshot.mode.value,
                    cash_balance_cents=cash_balance_cents,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add_all(
                [
                    PositionORM(
                        portfolio_id=portfolio_id,
                        ticker=item["ticker"],
                        shares=float(item["shares"]),
                        cost_basis=item.get("cost_basis"),
                    )
                    for item in valid
                ]
            )
        overlay_tickers = tuple(
            sorted(item["ticker"] for item in valid if item["ticker"] not in universe)
        )
        sync_run_id = None
        if (
            snapshot.mode is DataMode.LIVE
            and overlay_tickers
            and self.holding_sync_submit is not None
        ):
            sync_run_id = self.holding_sync_submit(portfolio_id, overlay_tickers)
        sync_state = "queued" if overlay_tickers else "not_required"
        return {
            "id": portfolio_id,
            "name": name,
            "mode": snapshot.mode.value,
            "cash_balance_usd": cents_to_usd(cash_balance_cents),
            "invalid_tickers": sorted(invalid),
            "sync_run_id": sync_run_id,
            "sync_state": sync_state,
            "position_statuses": [
                {
                    "ticker": item["ticker"],
                    "sync_state": (
                        "queued" if item["ticker"] in overlay_tickers else "not_required"
                    ),
                    "analysis_origin": (
                        "holding_overlay"
                        if item["ticker"] in overlay_tickers
                        else "screening_universe"
                    ),
                }
                for item in valid
            ],
        }

    def default(self, mode: DataMode | None = None) -> dict[str, Any] | None:
        with self.database.session_factory() as session:
            statement = select(PortfolioORM)
            if mode is not None:
                statement = statement.where(PortfolioORM.mode == mode.value)
            portfolio = session.scalar(statement.order_by(PortfolioORM.updated_at.desc()).limit(1))
            if portfolio is None:
                return None
            positions = session.scalars(
                select(PositionORM).where(PositionORM.portfolio_id == portfolio.id)
            ).all()
            return {
                "id": portfolio.id,
                "name": portfolio.name,
                "mode": portfolio.mode,
                "cash_balance_usd": cents_to_usd(portfolio.cash_balance_cents),
                "positions": [
                    {"ticker": item.ticker, "shares": item.shares, "cost_basis": item.cost_basis}
                    for item in positions
                ],
            }

    def analysis(self, portfolio_id: str, *, mode: DataMode | None = None) -> dict[str, Any] | None:
        with self.database.session_factory() as session:
            portfolio = session.get(PortfolioORM, portfolio_id)
            if portfolio is None:
                return None
            positions = session.scalars(
                select(PositionORM).where(PositionORM.portfolio_id == portfolio_id)
            ).all()
        analysis_mode = mode or DataMode(portfolio.mode)
        inputs = self.holding_analysis.inputs(
            portfolio_id,
            [position.ticker for position in positions],
            analysis_mode,
        )
        histories = dict(inputs.histories)
        if not histories:
            raise PortfolioDataNotReadyError(
                "Portfolio holdings are waiting for market data.",
                details={"tickers": [item.ticker for item in inputs.unavailable]},
            )
        analyzable_positions = [position for position in positions if position.ticker in histories]
        values = {
            position.ticker: position.shares
            * float(histories[position.ticker].iloc[-1]["adjusted_close"])
            for position in analyzable_positions
        }
        total = sum(values.values())
        weights = {ticker: value / total for ticker, value in values.items()}
        returns = (
            pd.DataFrame(
                {
                    ticker: history.set_index("session")["adjusted_close"]
                    .astype(float)
                    .pct_change(fill_method=None)
                    for ticker, history in histories.items()
                    if ticker in weights
                }
            )
            .dropna()
            .iloc[-252:]
        )
        market = self.data.read_frame("market", analysis_mode)
        benchmark = (
            market[market["series"] == "SPY"]
            .sort_values("session")
            .set_index("session")["value"]
            .astype(float)
            .pct_change(fill_method=None)
            .reindex(returns.index)
        )
        sectors = dict(inputs.sectors)
        screening = self.screenings.latest(analysis_mode)
        resolved = (
            self.active_strategies.resolve(DataMode.LIVE)
            if analysis_mode is DataMode.LIVE and self.active_strategies is not None
            else None
        )
        if resolved is not None and screening.get("strategy_version_id") != resolved.version_id:
            raise StaleDataError(
                "The screening does not match the active strategy.",
                details={"snapshot_id": screening.get("snapshot_id")},
            )
        target_size = TARGET_POSITION_COUNT if resolved is None else resolved.recipe.target_size
        position_weight = 1.0 / target_size
        sector_limit = max(1, int(target_size * 0.25))
        candidates = [
            PortfolioCandidate(row["ticker"], row["sector"], row["rank"], row["total_score"])
            for row in screening["rows"]
            if row["eligible"]
        ]
        for ticker in sorted(weights):
            if inputs.origins[ticker] != "holding_overlay":
                continue
            factor = inputs.factor_evidence.get(ticker)
            candidate = factor.get("candidate") if factor is not None else None
            if isinstance(candidate, Mapping):
                candidates.append(
                    PortfolioCandidate(
                        ticker,
                        str(candidate["sector"]),
                        int(candidate["rank"]),
                        float(candidate["score"]),
                    )
                )
        plan = build_target_portfolio(
            candidates,
            set(weights),
            target_size=target_size,
            position_weight=position_weight,
            sector_limit=sector_limit,
        )
        cash_balance_usd = cents_to_usd(portfolio.cash_balance_cents)
        account_value = total + (0.0 if cash_balance_usd is None else cash_balance_usd)
        account_weights = {ticker: value / account_value for ticker, value in values.items()}
        target_positions = plan.positions
        for target_count in range(len(plan.positions), -1, -1):
            selected = {position.ticker for position in plan.positions[:target_count]}
            protected_tickers = {
                ticker
                for ticker in weights
                if inputs.origins[ticker] == "holding_overlay" and ticker not in selected
            }
            protected_weight = sum(account_weights[ticker] for ticker in protected_tickers)
            if target_count * position_weight + protected_weight <= 1.0 + 1e-12:
                target_positions = plan.positions[:target_count]
                break
        selected_tickers = {position.ticker for position in target_positions}
        protected_tickers = {
            ticker
            for ticker in weights
            if inputs.origins[ticker] == "holding_overlay" and ticker not in selected_tickers
        }
        protected_weight = sum(account_weights[ticker] for ticker in protected_tickers)
        cash_weight = max(
            0.0,
            round(
                1.0 - sum(position.weight for position in target_positions) - protected_weight,
                12,
            ),
        )
        actions = [
            PortfolioActionItem(
                position.ticker,
                position.action,
                "rank and sector constraints satisfied",
            )
            for position in target_positions
        ]
        actions.extend(
            PortfolioActionItem(
                ticker,
                PortfolioAction.REVIEW,
                "not included in the constrained target portfolio",
            )
            for ticker in sorted(set(weights) - selected_tickers)
        )
        if cash_weight > 1e-12:
            actions.append(
                PortfolioActionItem(
                    "CASH",
                    PortfolioAction.CASH,
                    "candidate or sector constraints left capacity unfilled",
                )
            )
        target_weights = {position.ticker: position.weight for position in target_positions}
        target_weights.update({ticker: account_weights[ticker] for ticker in protected_tickers})
        risk = analyze_return_risk(
            weights,
            returns,
            benchmark,
            sectors,
            target_weights=target_weights or None,
        )
        return {
            "portfolio_id": portfolio_id,
            "cash_balance_usd": cash_balance_usd,
            "snapshot_id": screening["snapshot_id"],
            "mode": analysis_mode.value,
            "strategy_version_id": None if resolved is None else resolved.version_id,
            "session": screening["session"],
            "positions": [
                {
                    "ticker": position.ticker,
                    "company_name": inputs.names[position.ticker],
                    "shares": position.shares,
                    "cost_basis": position.cost_basis,
                    "reference_price": float(histories[position.ticker].iloc[-1]["adjusted_close"]),
                    "sector": inputs.sectors[position.ticker],
                    "analysis_origin": inputs.origins[position.ticker],
                    "sync_state": inputs.sync_states[position.ticker],
                    "factor_evidence": (
                        None
                        if inputs.factor_evidence[position.ticker] is None
                        else jsonable(dict(inputs.factor_evidence[position.ticker] or {}))
                    ),
                    "data_coverage": {
                        "sessions": len(histories[position.ticker]),
                        "first_session": str(histories[position.ticker].iloc[0]["session"]),
                        "last_session": str(histories[position.ticker].iloc[-1]["session"]),
                    },
                }
                for position in analyzable_positions
            ],
            "weights": risk.weights,
            "volatility": risk.volatility,
            "beta": risk.beta,
            "maximum_drawdown": risk.maximum_drawdown,
            "position_concentration": risk.position_concentration,
            "sector_weights": risk.sector_weights,
            "correlation": jsonable(risk.correlation.to_dict()),
            "risk_contributions": risk.risk_contributions,
            "turnover": risk.turnover,
            "actions": [jsonable(asdict(item)) for item in actions],
            "target_positions": [jsonable(asdict(item)) for item in target_positions],
            "cash_weight": cash_weight,
            "review_weight": protected_weight,
            "unavailable_positions": [item.to_dict() for item in inputs.unavailable],
            "target_model": {
                "strategy_version_id": None if resolved is None else resolved.version_id,
                "target_size": target_size,
                "position_weight": position_weight,
                "sector_limit": sector_limit,
                "hard_risk_policy_id": (
                    "northstar-hard-risk-v1"
                    if resolved is None
                    else resolved.recipe.hard_risk_policy_id
                ),
            },
        }


class TodayDecisionService:
    WEIGHT_TOLERANCE = 0.005
    ACTION_PRIORITY = {
        "exit": 0,
        "reduce": 1,
        "review": 2,
        "increase": 3,
        "initiate": 4,
    }

    def __init__(
        self,
        data: DataService,
        market: MarketService,
        screenings: ScreeningService,
        portfolios: PortfolioService,
        *,
        news_repository=None,  # type: ignore[no-untyped-def]
        database: Database | None = None,
        active_strategies: ActiveStrategyResolver | None = None,
        capital_reference=None,  # type: ignore[no-untyped-def]
    ) -> None:
        self.data = data
        self.market = market
        self.screenings = screenings
        self.portfolios = portfolios
        self.holding_decisions = HoldingDecisionBuilder(news_repository)
        self.database = database
        self.active_strategies = active_strategies
        self.capital_reference = capital_reference

    def bind_capital_reference(self, capital_reference) -> None:  # type: ignore[no-untyped-def]
        if self.capital_reference is not None and self.capital_reference is not capital_reference:
            raise ValueError("capital reference service is already bound")
        self.capital_reference = capital_reference

    @staticmethod
    def _portfolio_checksum(portfolio: Mapping[str, object]) -> str:
        positions = portfolio.get("positions")
        if not isinstance(positions, list):
            raise ValueError("portfolio positions are unavailable")
        normalized_positions: list[dict[str, object]] = []
        for position in positions:
            if not isinstance(position, Mapping):
                raise ValueError("portfolio position is invalid")
            ticker = str(position.get("ticker", "")).strip().upper().replace(".", "-")
            shares = position.get("shares")
            cost_basis = position.get("cost_basis")
            if (
                not ticker
                or isinstance(shares, bool)
                or type(shares) not in {int, float}
                or not np.isfinite(float(shares))
                or float(shares) <= 0
            ):
                raise ValueError("portfolio position is invalid")
            if cost_basis is not None and (
                isinstance(cost_basis, bool)
                or type(cost_basis) not in {int, float}
                or not np.isfinite(float(cost_basis))
                or float(cost_basis) <= 0
            ):
                raise ValueError("portfolio cost basis is invalid")
            normalized_positions.append(
                {
                    "ticker": ticker,
                    "shares": float(shares),
                    "cost_basis": None if cost_basis is None else float(cost_basis),
                }
            )
        normalized_positions.sort(key=lambda item: str(item["ticker"]))
        if len({item["ticker"] for item in normalized_positions}) != len(normalized_positions):
            raise ValueError("portfolio position tickers must be unique")
        cash = portfolio.get("cash_balance_usd")
        if cash is not None and (
            isinstance(cash, bool)
            or type(cash) not in {int, float}
            or not np.isfinite(float(cash))
            or float(cash) < 0
        ):
            raise ValueError("portfolio cash balance is invalid")
        return canonical_checksum(
            {
                "authority": "portfolio-decision-input-v1",
                "id": str(portfolio["id"]),
                "mode": str(portfolio["mode"]),
                "cash_balance_usd": None if cash is None else float(cash),
                "positions": normalized_positions,
            }
        )

    def _capital_evidence(self, strategy_version_id: str) -> dict[str, object]:
        assessment = (
            None
            if self.capital_reference is None
            else self.capital_reference.latest(strategy_version_id)
        )
        if assessment is None:
            checksum = canonical_checksum(
                {
                    "authority": "missing-capital-reference-v1",
                    "strategy_version_id": strategy_version_id,
                }
            )
            return {
                "state": "unavailable",
                "ready": False,
                "checksum": checksum,
                "limitations": ["capital_evidence_missing"],
            }
        state = assessment.get("state")
        checksum = assessment.get("checksum")
        ready = assessment.get("ready")
        if (
            state
            not in {
                "blocked",
                "historically_qualified",
                "shadow_observing",
                "capital_reference_ready",
            }
            or type(ready) is not bool
            or type(checksum) is not str
            or len(checksum) != 64
            or any(character not in "0123456789abcdef" for character in checksum)
        ):
            raise ValueError("capital reference evidence is invalid")
        if ready is not (state == "capital_reference_ready"):
            raise ValueError("capital reference state is inconsistent")
        inputs = assessment.get("inputs")
        risk_sizing = inputs.get("risk_sizing") if isinstance(inputs, Mapping) else None
        raw_kelly = risk_sizing.get("kelly_cap") if isinstance(risk_sizing, Mapping) else None
        kelly_cap = None if raw_kelly is None else float(raw_kelly)
        if kelly_cap is not None and (not np.isfinite(kelly_cap) or not 0 <= kelly_cap <= 1):
            raise ValueError("capital reference Kelly evidence is invalid")
        return {
            "state": state,
            "ready": ready,
            "checksum": checksum,
            "limitations": [] if ready else ["capital_reference_not_ready"],
            "kelly_cap": kelly_cap,
        }

    @staticmethod
    def _is_consistent(
        before: SnapshotRef,
        after: SnapshotRef,
        status: dict[str, Any],
        market: dict[str, Any],
        screening: dict[str, Any],
        portfolio: dict[str, Any] | None,
        analysis: dict[str, Any] | None,
    ) -> bool:
        snapshot_ids: list[object] = [
            before.id,
            after.id,
            status.get("snapshot_id"),
            market.get("snapshot_id"),
            screening.get("snapshot_id"),
        ]
        sessions: list[object] = [
            str(before.latest_session),
            str(after.latest_session),
            str(status.get("latest_session")),
            str(market.get("session")),
            str(screening.get("session")),
        ]
        modes: list[object] = [
            before.mode.value,
            after.mode.value,
            status.get("mode"),
            screening.get("mode"),
        ]
        if portfolio is not None:
            modes.append(portfolio.get("mode"))
        if analysis is not None:
            snapshot_ids.append(analysis.get("snapshot_id"))
            sessions.append(str(analysis.get("session")))
            modes.append(analysis.get("mode"))
        return len(set(snapshot_ids)) == 1 and len(set(sessions)) == 1 and len(set(modes)) == 1

    @staticmethod
    def _allocation_basis(analysis: dict[str, Any]) -> tuple[float, float, float]:
        holdings_value = sum(
            float(position["shares"]) * float(position["reference_price"])
            for position in analysis["positions"]
        )
        provided_cash = analysis.get("cash_balance_usd")
        planning_cash = 0.0 if provided_cash is None else float(provided_cash)
        return holdings_value, planning_cash, holdings_value + planning_cash

    @staticmethod
    def _actions(
        screening: dict[str, Any],
        analysis: dict[str, Any],
        holding_decisions: HoldingDecisionBuilder | None = None,
    ) -> list[dict[str, Any]]:
        overlay_builder = holding_decisions or HoldingDecisionBuilder()
        mode = DataMode(str(analysis.get("mode", DataMode.LIVE.value)))
        positions = {
            str(position["ticker"]): position for position in analysis.get("positions", [])
        }
        current = set(positions)
        rows = {str(row["ticker"]): row for row in screening.get("rows", [])}
        targets = {
            str(position["ticker"]): position for position in analysis.get("target_positions", [])
        }
        current_values = {
            ticker: float(position["shares"]) * float(position["reference_price"])
            for ticker, position in positions.items()
        }
        _, _, account_value = TodayDecisionService._allocation_basis(analysis)
        volatility = float(analysis["volatility"])
        risk_contributions = analysis.get("risk_contributions", {})
        news_by_ticker = overlay_builder.recent_news_batch(
            [
                str(item["ticker"])
                for item in analysis.get("actions", [])
                if item.get("ticker") != "CASH"
            ],
            mode,
        )
        actions: list[dict[str, Any]] = []
        for item in analysis.get("actions", []):
            ticker = str(item["ticker"])
            if ticker == "CASH":
                actions.append(
                    {
                        "ticker": ticker,
                        "action": "cash",
                        "side": "cash",
                        "reason": "目标组合未用满 100%，保留未配置资金。",
                        "rank": None,
                        "score": None,
                        "current_holding": False,
                        "sector": None,
                        "current_shares": None,
                        "target_shares": None,
                        "share_delta": None,
                        "current_price": None,
                        "current_value": None,
                        "target_value": account_value * float(analysis["cash_weight"]),
                        "dollar_delta": None,
                        "current_weight": None,
                        "target_weight": float(analysis["cash_weight"]),
                        "weight_delta": None,
                        "cost_basis": None,
                        "unrealized_return": None,
                        "risk_share": None,
                        "factor_contributions": [],
                        "positive_drivers": [],
                        "risk_driver": None,
                    }
                )
                continue
            target = targets.get(ticker)
            row = rows.get(ticker)
            evidence = target or row or {}
            position = positions.get(ticker)
            current_shares = float(position["shares"]) if position is not None else 0.0
            current_price = float(
                position["reference_price"] if position is not None else row["reference_price"]
            )
            current_value = current_values.get(ticker, 0.0)
            current_weight = current_value / account_value if account_value > 0 else 0.0
            overlay_position = (
                position is not None and position.get("analysis_origin") == "holding_overlay"
            )
            if overlay_position:
                overlay_action = overlay_builder.build(
                    position,
                    target=target,
                    account_value=account_value,
                    volatility=volatility,
                    risk_contribution=risk_contributions.get(ticker),
                    news=news_by_ticker.get(ticker),
                    weight_tolerance=TodayDecisionService.WEIGHT_TOLERANCE,
                )
                overlay_action["factor_contributions"] = list(
                    row.get("factor_contributions", []) if row else []
                )
                actions.append(overlay_action)
                continue
            target_weight = float(target["weight"]) if target is not None else 0.0
            target_value = account_value * target_weight
            target_shares = target_value / current_price
            share_delta = target_shares - current_shares
            dollar_delta = target_value - current_value
            weight_delta = target_weight - current_weight
            if ticker not in current and target_weight > 0:
                recommendation = "initiate"
                reason = f"进入受约束目标组合，建议建立 {target_weight:.1%} 目标仓位。"
            elif ticker in current and target_weight == 0:
                recommendation = "exit"
                reason = "未进入受约束目标组合，模型目标权重为 0%，建议复核退出。"
            elif weight_delta < -TodayDecisionService.WEIGHT_TOLERANCE:
                recommendation = "reduce"
                reason = (
                    f"当前权重 {current_weight:.1%} 高于模型目标 {target_weight:.1%}，"
                    f"建议降低 {abs(weight_delta):.1%}。"
                )
            elif weight_delta > TodayDecisionService.WEIGHT_TOLERANCE:
                recommendation = "increase"
                reason = (
                    f"当前权重 {current_weight:.1%} 低于模型目标 {target_weight:.1%}，"
                    f"建议增加 {weight_delta:.1%}。"
                )
            else:
                recommendation = "hold"
                reason = "当前权重已接近模型目标，保持仓位。"
            side = (
                "buy"
                if recommendation in {"increase", "initiate"}
                else "sell"
                if recommendation in {"exit", "reduce"}
                else "hold"
            )
            cost_basis = position.get("cost_basis") if position is not None else None
            unrealized_return = (
                current_price / float(cost_basis) - 1
                if cost_basis is not None and float(cost_basis) > 0
                else None
            )
            raw_risk = risk_contributions.get(ticker)
            news = news_by_ticker.get(ticker)
            actions.append(
                {
                    "ticker": ticker,
                    "action": recommendation,
                    "side": side,
                    "reason": reason,
                    "rank": evidence.get("rank"),
                    "score": evidence.get("score", evidence.get("total_score")),
                    "current_holding": ticker in current,
                    "sector": evidence.get("sector", row.get("sector") if row else None),
                    "current_shares": current_shares,
                    "target_shares": target_shares,
                    "share_delta": share_delta,
                    "current_price": current_price,
                    "current_value": current_value,
                    "target_value": target_value,
                    "dollar_delta": dollar_delta,
                    "current_weight": current_weight,
                    "target_weight": target_weight,
                    "weight_delta": weight_delta,
                    "cost_basis": float(cost_basis) if cost_basis is not None else None,
                    "unrealized_return": unrealized_return,
                    "risk_share": (
                        float(raw_risk) / volatility
                        if raw_risk is not None and volatility > 0
                        else None
                    ),
                    "positive_drivers": list(row.get("positive_drivers", [])) if row else [],
                    "risk_driver": row.get("risk_driver") if row else None,
                    "factor_contributions": list(
                        row.get("factor_contributions", []) if row else []
                    ),
                    "news_evidence_state": "unavailable" if news is None else "available",
                }
            )
        priority = {
            "exit": 0,
            "reduce": 1,
            "increase": 2,
            "review": 3,
            "hold": 4,
            "initiate": 5,
            "cash": 6,
        }
        return sorted(
            actions,
            key=lambda action: (
                priority[str(action["action"])],
                action["rank"] or 9999,
                action["ticker"],
            ),
        )

    @staticmethod
    def _rebalance(analysis: dict[str, Any], actions: list[dict[str, Any]]) -> dict[str, Any]:
        holdings_value, planning_cash, account_value = TodayDecisionService._allocation_basis(
            analysis
        )
        target_weights = [
            float(position["weight"]) for position in analysis.get("target_positions", [])
        ]
        cash_weight = float(analysis["cash_weight"])
        if any(not np.isfinite(weight) or weight < 0 for weight in [*target_weights, cash_weight]):
            raise ValueError("target portfolio weights are invalid")
        if sum(target_weights) + cash_weight > 1.0 + 1e-9:
            raise ValueError("target portfolio weights exceed 100%")
        model = analysis["target_model"]
        recommended_buy_value = sum(
            (
                max(float(action["dollar_delta"]), 0.0)
                for action in actions
                if action["dollar_delta"] is not None and action["side"] == "buy"
            ),
            0.0,
        )
        recommended_sell_value = sum(
            (
                max(-float(action["dollar_delta"]), 0.0)
                for action in actions
                if action["dollar_delta"] is not None and action["side"] == "sell"
            ),
            0.0,
        )
        target_cash_value = account_value * cash_weight
        projected_cash_after = planning_cash + recommended_sell_value - recommended_buy_value
        if abs(projected_cash_after) < 0.005:
            projected_cash_after = 0.0
        available_buying_power = planning_cash + recommended_sell_value - target_cash_value
        if recommended_buy_value > available_buying_power + 0.01:
            raise ValueError("target portfolio exceeds available funding")
        provided_cash = analysis.get("cash_balance_usd")
        return {
            "portfolio_value": holdings_value,
            "holdings_value": holdings_value,
            "cash_balance_usd": None if provided_cash is None else float(provided_cash),
            "cash_used_for_planning": planning_cash,
            "account_value": account_value,
            "target_cash_value": target_cash_value,
            "projected_cash_after": projected_cash_after,
            "balance_basis": "holdings_only" if provided_cash is None else "provided_cash",
            "price_session": str(analysis["session"]),
            "price_basis": "latest_adjusted_close",
            "fractional_shares": True,
            "weight_tolerance": TodayDecisionService.WEIGHT_TOLERANCE,
            "target_position_count": int(model["target_size"]),
            "target_position_weight": float(model["position_weight"]),
            "sector_position_limit": int(model["sector_limit"]),
            "recommended_buy_value": recommended_buy_value,
            "recommended_sell_value": recommended_sell_value,
        }

    @staticmethod
    def _portfolio_summary(analysis: dict[str, Any]) -> dict[str, Any]:
        holdings_value, _, account_value = TodayDecisionService._allocation_basis(analysis)
        return {
            "portfolio_id": str(analysis["portfolio_id"]),
            "position_count": len(analysis["positions"]),
            "cash_balance_usd": (
                None
                if analysis.get("cash_balance_usd") is None
                else float(analysis["cash_balance_usd"])
            ),
            "holdings_value": holdings_value,
            "account_value": account_value,
            "volatility": analysis["volatility"],
            "beta": analysis["beta"],
            "maximum_drawdown": analysis["maximum_drawdown"],
            "position_concentration": analysis["position_concentration"],
            "turnover": analysis["turnover"],
            "cash_weight": analysis["cash_weight"],
        }

    @staticmethod
    def _record_rebalance(rebalance: Mapping[str, object]) -> dict[str, object]:
        return {
            key: rebalance[key]
            for key in (
                "price_session",
                "price_basis",
                "fractional_shares",
                "weight_tolerance",
                "target_position_count",
                "target_position_weight",
                "sector_position_limit",
                "recommended_buy_value",
                "recommended_sell_value",
                "target_cash_value",
                "projected_cash_after",
                "balance_basis",
            )
        }

    @classmethod
    def _v2_actions(
        cls,
        snapshot: SnapshotRef,
        strategy_version_id: str,
        screening: Mapping[str, object],
        actions: list[dict[str, Any]],
        capital_evidence: Mapping[str, object],
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        screening_rows = screening.get("rows")
        rows = (
            {str(row["ticker"]): row for row in screening_rows if isinstance(row, Mapping)}
            if isinstance(screening_rows, list)
            else {}
        )
        normalized: list[dict[str, object]] = []
        for original in actions:
            if original["ticker"] == "CASH":
                continue
            item = dict(original)
            action_type = str(item["action"])
            if action_type not in {"review", "hold", "initiate", "increase", "reduce", "exit"}:
                action_type = "review"
            row = rows.get(str(item["ticker"]), {})
            reason_code = (
                "holding_review"
                if action_type == "review"
                else "candidate_rank"
                if action_type == "initiate" and not bool(item.get("current_holding"))
                else "target_rebalance"
            )
            factor_details = item.get("factor_details") or (
                {
                    "group_scores": {
                        "momentum": row.get("momentum_score"),
                        "quality": row.get("quality_score"),
                        "value": row.get("value_score"),
                        "risk": row.get("risk_score"),
                    },
                    "reason_codes": [],
                }
                if row
                and all(
                    key in row
                    for key in (
                        "momentum_score",
                        "quality_score",
                        "value_score",
                        "risk_score",
                    )
                )
                else None
            )
            normalized.append(
                {
                    "ticker": str(item["ticker"]),
                    "company_name": str(
                        row.get("company_name")
                        or row.get("name")
                        or item.get("company_name")
                        or item["ticker"]
                    ),
                    "action": action_type,
                    "side": str(item["side"]),
                    "reason_code": reason_code,
                    "reason": str(item["reason"]),
                    "rank": item.get("rank"),
                    "score": item.get("score"),
                    "coverage": item.get("factor_coverage", row.get("factor_coverage")),
                    "current_holding": bool(item.get("current_holding", False)),
                    "sector": item.get("sector"),
                    "current_shares": item.get("current_shares"),
                    "target_shares": item.get("target_shares"),
                    "share_delta": item.get("share_delta"),
                    "current_price": item.get("current_price"),
                    "current_value": item.get("current_value"),
                    "target_value": item.get("target_value"),
                    "dollar_delta": item.get("dollar_delta"),
                    "current_weight": item.get("current_weight"),
                    "target_weight": item.get("target_weight"),
                    "weight_delta": item.get("weight_delta"),
                    "cost_basis": item.get("cost_basis"),
                    "unrealized_return": item.get("unrealized_return"),
                    "risk_share": item.get("risk_share"),
                    "price_session": snapshot.latest_session.isoformat(),
                    "price_source": "latest_adjusted_close",
                    "positive_drivers": list(item.get("positive_drivers", [])),
                    "risk_driver": item.get("risk_driver"),
                    "risk_exit": item.get("risk_exit", row.get("risk_exit")),
                    "factor_contributions": list(
                        item.get("factor_contributions", row.get("factor_contributions", []))
                    ),
                    **({"factor_details": factor_details} if factor_details is not None else {}),
                    "overlay_state": (
                        "holding_overlay"
                        if item.get("analysis_origin") == "holding_overlay"
                        else "base"
                    ),
                    "evidence": {
                        "snapshot_id": snapshot.id,
                        "strategy_version_id": strategy_version_id,
                        "capital_evidence_checksum": str(capital_evidence["checksum"]),
                        "news_state": str(item.get("news_evidence_state", "unavailable")),
                        "ai_state": "unavailable",
                    },
                }
            )

        def key(action: Mapping[str, object]) -> tuple[object, ...]:
            dollar_delta = action["dollar_delta"]
            risk_share = action["risk_share"]
            return (
                cls.ACTION_PRIORITY.get(str(action["action"]), 99),
                -abs(float(dollar_delta)) if dollar_delta is not None else 0.0,
                -abs(float(risk_share)) if risk_share is not None else 0.0,
                str(action["ticker"]),
            )

        official = sorted((item for item in normalized if item["action"] != "hold"), key=key)
        holds = sorted(
            (item for item in normalized if item["action"] == "hold"),
            key=lambda item: (
                item["rank"] is None,
                int(item["rank"]) if item["rank"] is not None else 10_001,
                str(item["ticker"]),
            ),
        )
        return official, holds

    @staticmethod
    def build_personalized_decision_record(
        snapshot: SnapshotRef,
        strategy_version_id: str,
        portfolio_id: str,
        portfolio_checksum: str,
        capital_evidence_checksum: str,
        portfolio_summary: Mapping[str, object],
        rebalance: Mapping[str, object],
        actions: list[dict[str, object]],
        holds: list[dict[str, object]],
        *,
        created_at: datetime | None = None,
    ) -> TodayDecisionRecord:
        decision_json = {
            "schema_version": 2,
            "portfolio_summary": dict(portfolio_summary),
            "rebalance": dict(rebalance),
            "actions": [*actions, *holds],
            "manual_execution": True,
        }
        payload = {
            "schema_version": 2,
            "snapshot_id": snapshot.id,
            "strategy_version_id": strategy_version_id,
            "portfolio_id": portfolio_id,
            "portfolio_checksum": portfolio_checksum,
            "capital_evidence_checksum": capital_evidence_checksum,
            "session": snapshot.latest_session,
            "decision_json": decision_json,
        }
        checksum = canonical_checksum(payload)
        return TodayDecisionRecord(
            id=f"today-v2-{checksum[:24]}",
            snapshot_id=snapshot.id,
            strategy_version_id=strategy_version_id,
            mode=DataMode.LIVE,
            session=snapshot.latest_session,
            decision_json=decision_json,
            checksum=checksum,
            created_at=created_at or datetime.now(UTC),
            schema_version=2,
            portfolio_id=portfolio_id,
            portfolio_checksum=portfolio_checksum,
            capital_evidence_checksum=capital_evidence_checksum,
        )

    def _get_consistent(self, mode: DataMode) -> dict[str, Any]:
        for _attempt in range(2):
            before = self.data.active_snapshot(mode)
            resolved = (
                self.active_strategies.resolve(DataMode.LIVE)
                if mode is DataMode.LIVE and self.active_strategies is not None
                else None
            )
            status = self.data.status(mode)
            market = self.market.overview(mode)
            screening = self.screenings.latest(mode)
            portfolio = self.portfolios.default(mode)
            analysis = (
                self.portfolios.analysis(str(portfolio["id"]), mode=mode)
                if portfolio is not None
                else None
            )
            if portfolio is not None and analysis is None:
                raise KeyError("portfolio_analysis")
            if resolved is not None and (
                screening.get("strategy_version_id") != resolved.version_id
                or (
                    analysis is not None
                    and analysis.get("strategy_version_id") != resolved.version_id
                )
            ):
                continue
            after = self.data.active_snapshot(mode)
            resolved_after = (
                self.active_strategies.resolve(DataMode.LIVE)
                if mode is DataMode.LIVE and self.active_strategies is not None
                else None
            )
            if (
                not self._is_consistent(
                    before,
                    after,
                    status,
                    market,
                    screening,
                    portfolio,
                    analysis,
                )
                or resolved_after != resolved
            ):
                continue
            calculated_actions = (
                self._actions(screening, analysis, self.holding_decisions)
                if analysis is not None
                else []
            )
            portfolio_checksum = (
                self._portfolio_checksum(portfolio) if portfolio is not None else None
            )
            capital_evidence = (
                self._capital_evidence(resolved.version_id) if resolved is not None else None
            )
            portfolio_summary = self._portfolio_summary(analysis) if analysis is not None else None
            rebalance = (
                self._rebalance(analysis, calculated_actions) if analysis is not None else None
            )
            actions = [
                action for action in calculated_actions if action["action"] not in {"cash", "hold"}
            ]
            holds = [action for action in calculated_actions if action["action"] == "hold"]
            decision_id: str | None = None
            generated_at = datetime.now(UTC).isoformat()
            if (
                resolved is not None
                and self.database is not None
                and portfolio is not None
                and analysis is not None
                and portfolio_checksum is not None
                and capital_evidence is not None
                and portfolio_summary is not None
                and rebalance is not None
            ):
                actions, holds = self._v2_actions(
                    before,
                    resolved.version_id,
                    screening,
                    calculated_actions,
                    capital_evidence,
                )
                current_portfolio = self.portfolios.default(mode)
                current_capital = self._capital_evidence(resolved.version_id)
                if (
                    current_portfolio is None
                    or str(current_portfolio.get("id")) != str(portfolio["id"])
                    or self._portfolio_checksum(current_portfolio) != portfolio_checksum
                    or current_capital["checksum"] != capital_evidence["checksum"]
                ):
                    continue
                record = self.build_personalized_decision_record(
                    before,
                    resolved.version_id,
                    str(portfolio["id"]),
                    portfolio_checksum,
                    str(capital_evidence["checksum"]),
                    portfolio_summary,
                    self._record_rebalance(rebalance),
                    actions,
                    holds,
                )
                persisted = self._persist_personalized_decision(record)
                decision_id = persisted.id
                generated_at = persisted.created_at.isoformat()
                stored = jsonable(dict(persisted.decision_json))
                stored_actions = list(stored["actions"])
                actions = [item for item in stored_actions if item["action"] != "hold"]
                holds = [item for item in stored_actions if item["action"] == "hold"]
                portfolio_summary = stored["portfolio_summary"]
                rebalance = {
                    **rebalance,
                    **stored["rebalance"],
                }
            result = {
                "snapshot_id": before.id,
                "strategy_version_id": None if resolved is None else resolved.version_id,
                "mode": before.mode.value,
                "session": str(before.latest_session),
                "generated_at": generated_at,
                "status": status,
                "market": market,
                "screening": screening,
                "portfolio": portfolio,
                "portfolio_summary": portfolio_summary,
                "rebalance": rebalance,
                "actions": actions,
                "holds": holds,
                "decision_id": decision_id,
                "portfolio_checksum": portfolio_checksum,
                "capital_evidence": (
                    None
                    if capital_evidence is None
                    else {
                        "state": capital_evidence["state"],
                        "checksum": capital_evidence["checksum"],
                        "limitations": capital_evidence["limitations"],
                        "kelly_cap": capital_evidence.get("kelly_cap"),
                    }
                ),
                "unavailable_positions": (
                    list(analysis.get("unavailable_positions", [])) if analysis is not None else []
                ),
            }
            return result
        raise StaleDataError(
            "The active snapshot changed while building today's decision.",
            details={"mode": mode.value},
        )

    def _find_personalized_decision(
        self,
        record: TodayDecisionRecord,
    ) -> TodayDecisionRecord | None:
        if self.database is None:
            raise AssertionError("today decision database is unavailable")
        with self.database.session_factory() as session:
            existing_id = session.scalar(
                select(TodayDecisionORM.id).where(
                    TodayDecisionORM.schema_version == 2,
                    TodayDecisionORM.snapshot_id == record.snapshot_id,
                    TodayDecisionORM.strategy_version_id == record.strategy_version_id,
                    TodayDecisionORM.portfolio_id == record.portfolio_id,
                    TodayDecisionORM.portfolio_checksum == record.portfolio_checksum,
                    TodayDecisionORM.capital_evidence_checksum == record.capital_evidence_checksum,
                )
            )
        if existing_id is None:
            return None
        with ResearchUnitOfWork(self.database) as unit:
            return unit.today_decisions.get(existing_id)

    def _persist_personalized_decision(
        self,
        record: TodayDecisionRecord,
    ) -> TodayDecisionRecord:
        if self.database is None:
            raise AssertionError("today decision database is unavailable")
        existing = self._find_personalized_decision(record)
        if existing is not None:
            if existing.id != record.id or existing.checksum != record.checksum:
                if self._is_factor_evidence_upgrade(existing, record):
                    return existing
                raise StaleDataError(
                    "The persisted personalized decision conflicts with the current inputs.",
                    details={"snapshot_id": record.snapshot_id},
                )
            return existing
        try:
            with ResearchUnitOfWork(self.database) as unit:
                unit.today_decisions.add(record)
                unit.commit()
            return record
        except IntegrityError:
            existing = self._find_personalized_decision(record)
            if existing is None or existing.id != record.id or existing.checksum != record.checksum:
                raise
            return existing

    @staticmethod
    def _is_factor_evidence_upgrade(
        existing: TodayDecisionRecord,
        candidate: TodayDecisionRecord,
    ) -> bool:
        existing_decision = jsonable(existing.decision_json)
        candidate_decision = jsonable(candidate.decision_json)
        existing_actions = existing_decision.get("actions")
        candidate_actions = candidate_decision.get("actions")
        if (
            not isinstance(existing_actions, list)
            or not isinstance(candidate_actions, list)
            or len(existing_actions) != len(candidate_actions)
            or not existing_actions
            or any(not isinstance(action, dict) for action in existing_actions)
            or any(not isinstance(action, dict) for action in candidate_actions)
        ):
            return False
        for existing_action, candidate_action in zip(
            existing_actions,
            candidate_actions,
            strict=True,
        ):
            if "factor_details" not in existing_action and "factor_details" in candidate_action:
                candidate_action.pop("factor_details")
            existing_evidence = existing_action.get("evidence")
            candidate_evidence = candidate_action.get("evidence")
            if (
                isinstance(existing_evidence, dict)
                and isinstance(candidate_evidence, dict)
                and existing_evidence.get("news_state") == "unavailable"
                and candidate_evidence.get("news_state") == "available"
            ):
                candidate_evidence["news_state"] = "unavailable"
        return existing_decision == candidate_decision

    def _persist_decision(
        self,
        snapshot: SnapshotRef,
        strategy_version_id: str,
        actions: list[dict[str, Any]],
    ) -> str:
        if self.database is None:
            raise AssertionError("today decision database is unavailable")
        record = self.build_decision_record(snapshot, strategy_version_id, actions)
        checksum = record.checksum
        decision_id = record.id
        with self.database.session_factory() as session:
            existing = session.scalar(
                select(TodayDecisionORM).where(
                    TodayDecisionORM.schema_version == 1,
                    TodayDecisionORM.snapshot_id == snapshot.id,
                    TodayDecisionORM.strategy_version_id == strategy_version_id,
                )
            )
            if existing is not None:
                if existing.checksum != checksum or existing.id != decision_id:
                    raise StaleDataError(
                        "The persisted Today decision conflicts with the current inputs.",
                        details={"snapshot_id": snapshot.id},
                    )
                return existing.id
        try:
            with ResearchUnitOfWork(self.database) as unit:
                unit.today_decisions.add(record)
                unit.commit()
        except IntegrityError:
            with self.database.session_factory() as session:
                existing = session.scalar(
                    select(TodayDecisionORM).where(
                        TodayDecisionORM.schema_version == 1,
                        TodayDecisionORM.snapshot_id == snapshot.id,
                        TodayDecisionORM.strategy_version_id == strategy_version_id,
                    )
                )
                if existing is None or existing.id != decision_id or existing.checksum != checksum:
                    raise
        return decision_id

    @staticmethod
    def build_decision_record(
        snapshot: SnapshotRef,
        strategy_version_id: str,
        actions: list[dict[str, Any]],
        *,
        created_at: datetime | None = None,
    ) -> TodayDecisionRecord:
        action_types = {
            "increase": "initiate",
            "retain": "hold",
            "add": "initiate",
        }
        decision_actions: list[dict[str, object]] = []
        for action in actions:
            action_type = action_types.get(str(action["action"]), str(action["action"]))
            if action_type not in {"review", "hold", "initiate", "reduce", "exit", "cash"}:
                action_type = "review"
            current_holding = bool(action.get("current_holding", False))
            reason_code = (
                "cash_reserve"
                if action_type == "cash"
                else "holding_review"
                if action_type in {"review", "exit", "reduce"}
                else "target_rebalance"
                if current_holding
                else "candidate_rank"
            )
            rank = action.get("rank")
            score = action.get("score")
            target_weight = action.get("target_weight")
            decision_actions.append(
                {
                    "ticker": str(action["ticker"]),
                    "action": action_type,
                    "rank": 0 if rank is None else int(rank),
                    "score": 0.0 if score is None else float(score),
                    "current_holding": current_holding,
                    "target_weight": 0.0 if target_weight is None else float(target_weight),
                    "reason_code": reason_code,
                }
            )
        decision_json = {"actions": decision_actions, "manual_execution": True}
        checksum = canonical_checksum(
            {
                "snapshot_id": snapshot.id,
                "strategy_version_id": strategy_version_id,
                "session": snapshot.latest_session,
                "decision_json": decision_json,
            }
        )
        return TodayDecisionRecord(
            id=f"today-{checksum[:16]}",
            snapshot_id=snapshot.id,
            strategy_version_id=strategy_version_id,
            mode=DataMode.LIVE,
            session=snapshot.latest_session,
            decision_json=decision_json,
            checksum=checksum,
            created_at=created_at or datetime.now(UTC),
        )

    def historical(self, decision_id: str) -> dict[str, Any] | None:
        if self.database is None:
            return None
        with ResearchUnitOfWork(self.database) as unit:
            record = unit.today_decisions.get(decision_id)
        if record is None:
            return None
        return {
            "id": record.id,
            "decision_id": record.id,
            "schema_version": record.schema_version,
            "snapshot_id": record.snapshot_id,
            "strategy_version_id": record.strategy_version_id,
            "portfolio_id": record.portfolio_id,
            "portfolio_checksum": record.portfolio_checksum,
            "capital_evidence_checksum": record.capital_evidence_checksum,
            "mode": record.mode.value,
            "session": record.session.isoformat(),
            "decision": jsonable(dict(record.decision_json)),
            "checksum": record.checksum,
            "created_at": record.created_at.isoformat(),
        }

    def get(self, mode: DataMode = DataMode.LIVE) -> dict[str, Any]:
        read_guard = self.data.live_refresh_lock() if mode is DataMode.LIVE else nullcontext()
        with read_guard:
            return self._get_consistent(mode)


class _VersionedBacktestRunner(Protocol):
    def run(
        self,
        strategy_version_id: str,
        context_snapshot_id: str,
        *,
        protocol: str,
    ) -> object: ...


class BacktestService:
    def __init__(
        self,
        database: Database,
        data: DataService,
        versioned_runner: _VersionedBacktestRunner | None = None,
    ) -> None:
        self.database = database
        self.data = data
        self._versioned_runner = versioned_runner

    def bind_versioned_runner(self, runner: _VersionedBacktestRunner) -> None:
        if self._versioned_runner is not None and self._versioned_runner is not runner:
            raise ValueError("versioned backtest runner is already bound")
        self._versioned_runner = runner

    def create_versioned(
        self,
        strategy_version_id: str,
        context_snapshot_id: str,
        *,
        protocol: str,
    ) -> object:
        if self._versioned_runner is None:
            raise RuntimeError("versioned backtest runner is unavailable")
        return self._versioned_runner.run(
            strategy_version_id,
            context_snapshot_id,
            protocol=protocol,
        )

    def _mature_signal_batches(self, mode: DataMode) -> int:
        with self.database.session_factory() as session:
            signal_counts = (
                select(
                    SignalORM.batch_id.label("batch_id"),
                    func.count(SignalORM.id).label("signal_count"),
                )
                .group_by(SignalORM.batch_id)
                .subquery()
            )
            outcome_counts = (
                select(
                    SignalORM.batch_id.label("batch_id"),
                    func.count(SignalOutcomeORM.id).label("outcome_count"),
                )
                .join(SignalOutcomeORM, SignalOutcomeORM.signal_id == SignalORM.id)
                .where(
                    SignalOutcomeORM.horizon == 20,
                    SignalORM.reference_price.is_not(None),
                    SignalOutcomeORM.reference_price.is_not(None),
                    SignalOutcomeORM.benchmark_return.is_not(None),
                    SignalOutcomeORM.snapshot_id.is_not(None),
                )
                .group_by(SignalORM.batch_id)
                .subquery()
            )
            statement = (
                select(func.count(func.distinct(SignalBatchORM.session)))
                .join(signal_counts, signal_counts.c.batch_id == SignalBatchORM.id)
                .join(outcome_counts, outcome_counts.c.batch_id == SignalBatchORM.id)
                .where(
                    SignalBatchORM.mode == mode.value,
                    SignalBatchORM.strategy == "price-baseline-v2",
                    signal_counts.c.signal_count == outcome_counts.c.outcome_count,
                )
            )
            return int(session.scalar(statement) or 0)

    def _evidence(
        self,
        *,
        mode: DataMode,
        snapshot: SnapshotRef,
        backtest_id: str,
        bars: pd.DataFrame,
        membership: dict[date, set[str]],
        metrics: dict[str, Any],
        created_at: datetime,
    ) -> StrategyEvidence:
        checks: list[EvidenceCheck] = []
        adjusted_columns = {
            "adjustment_factor",
            "adjusted_open",
            "adjusted_high",
            "adjusted_low",
            "adjusted_close",
        }
        normalization_ok = adjusted_columns.issubset(bars.columns)
        if normalization_ok:
            factors = pd.to_numeric(bars["adjustment_factor"], errors="coerce")
            normalization_ok = bool(np.isfinite(factors).all() and (factors > 0).all())
        checks.append(
            EvidenceCheck(
                "price_normalization",
                "passed" if normalization_ok else "failed",
                (
                    "复权 OHLC 已使用同一正有限调整因子。"
                    if normalization_ok
                    else "价格复权口径校验失败。"
                ),
            )
        )

        manifest = self.data.manifest(mode)
        history_state = str(manifest["metadata"].get("historical_universe_state", "unavailable"))
        if history_state == "available":
            history_check = EvidenceCheck(
                "historical_universe", "passed", "历史股票池已固定来源版本与内容校验和。"
            )
        elif history_state == "synthetic_point_in_time":
            history_check = EvidenceCheck(
                "historical_universe",
                "limited",
                "演示股票池仅用于确定性流程验证，不代表真实历史成分。",
            )
        else:
            history_check = EvidenceCheck(
                "historical_universe", "failed", "历史股票池不可用，策略回测被阻断。"
            )
        checks.append(history_check)

        bar_sessions = pd.to_datetime(bars["session"]).dt.date
        coverage = assess_membership_coverage(
            membership,
            set(map(str, bars["ticker"].unique())),
            min(bar_sessions),
            max(bar_sessions),
        )
        if coverage.missing_tickers:
            checks.append(
                EvidenceCheck(
                    "universe_coverage",
                    "limited",
                    f"历史成分中有 {len(coverage.missing_tickers)} 只证券缺少价格历史。",
                )
            )
        else:
            checks.append(
                EvidenceCheck("universe_coverage", "passed", "历史股票池中的证券均有对应价格记录。")
            )
        checks.append(
            EvidenceCheck("matching_backtest", "passed", "当前快照已有价格策略 V2 回测。")
        )
        checks.append(
            EvidenceCheck(
                "holdout",
                "passed" if metrics.get("holdout") is not None else "failed",
                (
                    "开发区间与留出区间均已生成。"
                    if metrics.get("holdout") is not None
                    else "留出区间不足，不能完成历史验证。"
                ),
            )
        )
        checks.append(
            EvidenceCheck(
                "future_leakage",
                "passed",
                "月末信号仅使用当日及此前数据，并在下一交易日开盘成交。",
            )
        )
        cost_sensitivity_ok = set(metrics.get("cost_sensitivity", {})) >= {"15", "30", "50"}
        checks.append(
            EvidenceCheck(
                "cost_sensitivity",
                "passed" if cost_sensitivity_ok else "failed",
                (
                    "已生成 15、30、50 bps 成本敏感性。"
                    if cost_sensitivity_ok
                    else "成本敏感性结果不完整。"
                ),
            )
        )
        benchmarks_ok = set(metrics.get("benchmarks", {})) >= {"spy", "equal_weight"}
        checks.append(
            EvidenceCheck(
                "benchmarks",
                "passed" if benchmarks_ok else "failed",
                (
                    "已同时生成 SPY 与同期等权股票池基准。"
                    if benchmarks_ok
                    else "双基准结果不完整。"
                ),
            )
        )
        mature_batches = self._mature_signal_batches(mode)
        checks.append(
            EvidenceCheck(
                "signal_outcomes",
                "passed" if mode is DataMode.LIVE and mature_batches >= 20 else "limited",
                (
                    "已完成至少 20 个独立 LIVE 信号批次的 20 日结果。"
                    if mode is DataMode.LIVE and mature_batches >= 20
                    else f"仅有 {mature_batches} 个成熟 LIVE 信号批次；至少需要 20 个。"
                ),
            )
        )
        return StrategyEvidence.create(
            strategy="price-baseline-v2",
            mode=mode.value,
            backtest_id=backtest_id,
            snapshot_id=snapshot.id,
            checks=checks,
            created_at=created_at,
        )

    def create(self, mode: DataMode, parameters: dict[str, Any] | None = None) -> str:
        snapshot = self.data.active_snapshot(mode)
        parameters = {
            "cost_bps": 15.0,
            "target_size": 20,
            "cost_scenarios_bps": [15, 30, 50],
            **(parameters or {}),
        }
        checksum = canonical_checksum(
            {"snapshot_id": snapshot.id, "strategy": "price-baseline-v2", "parameters": parameters}
        )
        with self.database.session_factory() as session:
            existing = session.scalar(select(BacktestORM).where(BacktestORM.checksum == checksum))
            if existing is not None:
                return existing.id

        bars = self.data.read_frame("bars", mode)
        membership = membership_by_session(self.data.read_frame("universe_history", mode))
        market = self.data.read_frame("market", mode)
        spy = market[market["series"] == "SPY"].sort_values("session")
        spy_history = pd.Series(
            spy["value"].astype(float).to_numpy(),
            index=pd.to_datetime(spy["session"]).dt.date,
            name="SPY",
        )
        scenario_costs = {
            15.0,
            30.0,
            50.0,
            float(parameters["cost_bps"]),
        }
        scenario_results = {
            cost: run_price_baseline_backtest(
                bars,
                spy_history,
                universe_by_session=membership,
                cost_bps=cost,
                target_size=int(parameters["target_size"]),
            )
            for cost in sorted(scenario_costs)
        }
        result = scenario_results[float(parameters["cost_bps"])]
        nav = pd.Series(
            [point.nav for point in result.daily],
            index=pd.to_datetime([point.session for point in result.daily]),
        )
        benchmark = (
            pd.Series(spy["value"].astype(float).to_numpy(), index=pd.to_datetime(spy["session"]))
            .reindex(nav.index)
            .ffill()
        )
        benchmark = benchmark / benchmark.iloc[0] * nav.iloc[0]
        performance = compute_performance(
            nav, benchmark, turnover=result.turnover, costs=result.total_costs
        )
        sessions = [point.session for point in result.daily]
        equal_weight = build_equal_weight_benchmark(
            bars,
            membership,
            sessions,
            float(nav.iloc[0]),
        )
        equal_weight_performance = compute_performance(
            nav,
            equal_weight,
            turnover=result.turnover,
            costs=result.total_costs,
        )
        backtest_id = f"backtest-{checksum[:16]}"
        metrics = jsonable(asdict(performance))
        metrics["benchmarks"] = {
            "spy": jsonable(asdict(performance.benchmark)),
            "equal_weight": jsonable(asdict(equal_weight_performance.benchmark)),
        }
        metrics["cost_sensitivity"] = {}
        for cost, scenario in scenario_results.items():
            scenario_nav = pd.Series(
                [point.nav for point in scenario.daily],
                index=pd.to_datetime([point.session for point in scenario.daily]),
            )
            scenario_performance = compute_performance(
                scenario_nav,
                benchmark,
                turnover=scenario.turnover,
                costs=scenario.total_costs,
            )
            metrics["cost_sensitivity"][str(int(cost))] = jsonable(
                asdict(scenario_performance.full)
            )
        metrics["rejections"] = [jsonable(asdict(item)) for item in result.rejections]
        drawdown = nav / nav.cummax() - 1.0
        created_at = datetime.now(UTC)
        evidence = self._evidence(
            mode=mode,
            snapshot=snapshot,
            backtest_id=backtest_id,
            bars=bars,
            membership=membership,
            metrics=metrics,
            created_at=created_at,
        )
        evidence_payload = evidence.stored_payload()
        evidence_checksum = canonical_checksum(
            {
                "strategy": evidence.strategy,
                "mode": evidence.mode,
                "status": evidence.status,
                "backtest_id": evidence.backtest_id,
                **evidence_payload,
            }
        )
        with self.database.session_factory.begin() as session:
            session.add(
                BacktestORM(
                    id=backtest_id,
                    snapshot_id=snapshot.id,
                    mode=mode.value,
                    strategy="price-baseline-v2",
                    strategy_version_id=(
                        "strategy-price-baseline-v2" if mode is DataMode.LIVE else None
                    ),
                    parameters_json=parameters,
                    metrics_json=metrics,
                    checksum=checksum,
                    created_at=created_at,
                )
            )
            session.flush()
            session.add(
                StrategyEvidenceORM(
                    backtest_id=backtest_id,
                    mode=mode.value,
                    strategy=evidence.strategy,
                    status=evidence.status,
                    evidence_json=jsonable(evidence_payload),
                    checksum=evidence_checksum,
                    created_at=created_at,
                )
            )
            session.add_all(
                [
                    BacktestEquityORM(
                        backtest_id=backtest_id,
                        session=point.session,
                        nav=point.nav,
                        benchmark_nav=float(benchmark.loc[pd.Timestamp(point.session)]),
                        drawdown=float(drawdown.loc[pd.Timestamp(point.session)]),
                    )
                    for point in result.daily
                ]
            )
            session.add_all(
                [
                    BacktestTradeORM(
                        backtest_id=backtest_id,
                        signal_session=trade.signal_session,
                        session=trade.session,
                        ticker=trade.ticker,
                        shares=trade.shares,
                        price=trade.price,
                        cost=trade.cost,
                    )
                    for trade in result.trades
                ]
            )
        return backtest_id

    def get(self, backtest_id: str) -> dict[str, Any] | None:
        with self.database.session_factory() as session:
            row = session.get(BacktestORM, backtest_id)
            if row is None:
                return None
            return {
                "id": row.id,
                "snapshot_id": row.snapshot_id,
                "mode": row.mode,
                "strategy": row.strategy,
                "strategy_version_id": row.strategy_version_id,
                "parameters": row.parameters_json,
                "metrics": row.metrics_json,
                "checksum": row.checksum,
                "created_at": row.created_at,
            }

    def list(self, mode: DataMode | None = None) -> list[dict[str, Any]]:
        with self.database.session_factory() as session:
            statement = select(BacktestORM)
            if mode is not None:
                statement = statement.where(BacktestORM.mode == mode.value)
            rows = session.scalars(statement.order_by(BacktestORM.created_at.desc())).all()
            return [self.get(row.id) for row in rows if self.get(row.id) is not None]  # type: ignore[misc]

    def equity(self, backtest_id: str) -> list[dict[str, Any]] | None:
        with self.database.session_factory() as session:
            if session.get(BacktestORM, backtest_id) is None:
                return None
            rows = session.scalars(
                select(BacktestEquityORM)
                .where(BacktestEquityORM.backtest_id == backtest_id)
                .order_by(BacktestEquityORM.session)
            ).all()
            return [
                {
                    "session": row.session,
                    "nav": row.nav,
                    "benchmark_nav": row.benchmark_nav,
                    "drawdown": row.drawdown,
                }
                for row in rows
            ]

    def trades(self, backtest_id: str) -> list[dict[str, Any]] | None:
        with self.database.session_factory() as session:
            if session.get(BacktestORM, backtest_id) is None:
                return None
            rows = session.scalars(
                select(BacktestTradeORM)
                .where(BacktestTradeORM.backtest_id == backtest_id)
                .order_by(BacktestTradeORM.session, BacktestTradeORM.id)
            ).all()
            return [
                {
                    "signal_session": row.signal_session,
                    "session": row.session,
                    "ticker": row.ticker,
                    "shares": row.shares,
                    "price": row.price,
                    "cost": row.cost,
                }
                for row in rows
            ]


class ResearchService:
    def __init__(
        self,
        database: Database,
        data: DataService,
        screenings: ScreeningService,
        backtests: BacktestService,
    ) -> None:
        self.database = database
        self.data = data
        self.screenings = screenings
        self.backtests = backtests

    def strategy_evidence(self, mode: DataMode = DataMode.LIVE) -> dict[str, Any]:
        snapshot = self.data.active_snapshot(mode)
        with self.database.session_factory() as session:
            row = session.scalar(
                select(StrategyEvidenceORM)
                .join(BacktestORM, BacktestORM.id == StrategyEvidenceORM.backtest_id)
                .where(
                    StrategyEvidenceORM.mode == mode.value,
                    StrategyEvidenceORM.strategy == "price-baseline-v2",
                    BacktestORM.snapshot_id == snapshot.id,
                )
                .order_by(StrategyEvidenceORM.created_at.desc())
            )
        if row is not None:
            payload = row.evidence_json
            return {
                "strategy": row.strategy,
                "mode": row.mode,
                "status": row.status,
                "backtest_id": row.backtest_id,
                "snapshot_id": payload["snapshot_id"],
                "checks": payload["checks"],
                "limitations": payload["limitations"],
                "created_at": row.created_at,
            }

        manifest = self.data.manifest(mode)
        history_state = str(manifest["metadata"].get("historical_universe_state", "unavailable"))
        if history_state not in {"available", "synthetic_point_in_time"}:
            return {
                "strategy": "price-baseline-v2",
                "mode": mode.value,
                "status": "blocked",
                "backtest_id": None,
                "snapshot_id": snapshot.id,
                "checks": [
                    {
                        "code": "historical_universe",
                        "state": "failed",
                        "message": "历史股票池不可用，策略回测被阻断。",
                    }
                ],
                "limitations": ["需要先刷新并验证版本化历史股票池。"],
                "created_at": None,
            }
        return {
            "strategy": "price-baseline-v2",
            "mode": mode.value,
            "status": "unvalidated",
            "backtest_id": None,
            "snapshot_id": snapshot.id,
            "checks": [
                {
                    "code": "matching_backtest",
                    "state": "failed",
                    "message": "尚无匹配当前快照的价格策略 V2 回测。",
                }
            ],
            "limitations": ["需要先运行价格策略 V2 回测。"],
            "created_at": None,
        }

    def strategy_benchmark(self, mode: DataMode = DataMode.LIVE) -> dict[str, Any] | None:
        evidence = self.strategy_evidence(mode)
        backtest_id = evidence.get("backtest_id")
        if (
            evidence.get("status") not in {"research_only", "paper_ready"}
            or type(backtest_id) is not str
        ):
            return None
        backtest = self.backtests.get(backtest_id)
        points = self.backtests.equity(backtest_id)
        snapshot = self.data.active_snapshot(mode)
        if (
            backtest is None
            or points is None
            or backtest["snapshot_id"] != snapshot.id
            or backtest.get("strategy_version_id") is None
        ):
            return None
        return {
            "backtest_id": backtest_id,
            "snapshot_id": snapshot.id,
            "strategy_version_id": backtest["strategy_version_id"],
            "points": points,
        }

    def create_factor_study(
        self,
        factor: str = "momentum",
        *,
        mode: DataMode | None = None,
    ) -> str:
        snapshot = self.data.active_snapshot(mode)
        bars = self.data.read_frame("bars", snapshot.mode)
        pivot = bars.pivot(index="session", columns="ticker", values="adjusted_close").sort_index()
        month_ends = pivot.groupby(pd.to_datetime(pivot.index).to_period("M")).tail(1).index
        selected_dates = list(month_ends[-15:-1])
        rows: list[dict[str, Any]] = []
        for as_of in selected_dates:
            location = pivot.index.get_loc(as_of)
            if (
                not isinstance(location, (int, np.integer))
                or location < 126
                or location + 20 >= len(pivot)
            ):
                continue
            for ticker in pivot.columns:
                values = pivot[ticker]
                current = values.iloc[location]
                prior = values.iloc[location - 126]
                if pd.isna(current) or pd.isna(prior):
                    continue
                rows.append(
                    {
                        "as_of": as_of,
                        "ticker": ticker,
                        "factor": float(current / prior - 1.0),
                        "feature_observed_at": as_of,
                        "future_return_1d": float(values.iloc[location + 1] / current - 1.0),
                        "future_return_5d": float(values.iloc[location + 5] / current - 1.0),
                        "future_return_20d": float(values.iloc[location + 20] / current - 1.0),
                    }
                )
        study = analyze_factor(pd.DataFrame(rows))
        metrics = jsonable(asdict(study))
        checksum = canonical_checksum(
            {"snapshot_id": snapshot.id, "factor": factor, "metrics": metrics}
        )
        study_id = f"factor-{checksum[:16]}"
        with self.database.session_factory.begin() as session:
            existing = session.scalar(
                select(FactorStudyORM).where(FactorStudyORM.checksum == checksum)
            )
            if existing is not None:
                return existing.id
            session.add(
                FactorStudyORM(
                    id=study_id,
                    snapshot_id=snapshot.id,
                    mode=snapshot.mode.value,
                    factor=factor,
                    metrics_json=metrics,
                    checksum=checksum,
                    created_at=datetime.now(UTC),
                )
            )
        return study_id

    def factor_studies(self, mode: DataMode | None = None) -> list[dict[str, Any]]:
        with self.database.session_factory() as session:
            statement = select(FactorStudyORM)
            if mode is not None:
                statement = statement.where(FactorStudyORM.mode == mode.value)
            rows = session.scalars(statement.order_by(FactorStudyORM.created_at.desc())).all()
            return [
                {
                    "id": row.id,
                    "snapshot_id": row.snapshot_id,
                    "mode": row.mode,
                    "factor": row.factor,
                    "metrics": row.metrics_json,
                    "checksum": row.checksum,
                    "created_at": row.created_at,
                }
                for row in rows
            ]

    def create_experiment(self, name: str, *, mode: DataMode | None = None) -> str:
        snapshot = self.data.active_snapshot(mode)
        backtests = [
            item
            for item in self.backtests.list(snapshot.mode)
            if item["strategy"] == "price-baseline-v2" and item["snapshot_id"] == snapshot.id
        ]
        backtest_id = backtests[0]["id"] if backtests else self.backtests.create(snapshot.mode)
        backtest = self.backtests.get(str(backtest_id))
        assert backtest is not None
        experiment_id = f"experiment-{uuid4().hex[:16]}"
        manifest = ExperimentManifest.create(
            id=experiment_id,
            name=name,
            git_commit="local-worktree",
            snapshot_id=snapshot.id,
            mode=snapshot.mode,
            parameters=backtest["parameters"],
            metrics=backtest["metrics"],
            created_at=datetime.now(UTC),
        )
        with UnitOfWork(self.database) as unit:
            unit.research.add_experiment(manifest)
            unit.commit()
        return experiment_id

    def experiments(self, mode: DataMode | None = None) -> list[dict[str, Any]]:
        with self.database.session_factory() as session:
            statement = select(ExperimentORM)
            if mode is not None:
                statement = statement.where(ExperimentORM.mode == mode.value)
            rows = session.scalars(statement.order_by(ExperimentORM.created_at.desc())).all()
            return [
                {
                    "id": row.id,
                    "name": row.name,
                    "git_commit": row.git_commit,
                    "snapshot_id": row.snapshot_id,
                    "mode": row.mode,
                    "parameters": row.parameters_json,
                    "metrics": row.metrics_json,
                    "checksum": row.checksum,
                    "created_at": row.created_at,
                }
                for row in rows
            ]

    def add_note(self, experiment_id: str, content: str) -> dict[str, Any] | None:
        with self.database.session_factory.begin() as session:
            if session.get(ExperimentORM, experiment_id) is None:
                return None
            row = ResearchNoteORM(
                id=f"note-{uuid4().hex[:16]}",
                experiment_id=experiment_id,
                content=content.strip(),
                created_at=datetime.now(UTC),
            )
            session.add(row)
        return {
            "id": row.id,
            "experiment_id": row.experiment_id,
            "content": row.content,
            "created_at": row.created_at,
        }

    def notes(self, experiment_id: str) -> list[dict[str, Any]] | None:
        with self.database.session_factory() as session:
            if session.get(ExperimentORM, experiment_id) is None:
                return None
            rows = session.scalars(
                select(ResearchNoteORM)
                .where(ResearchNoteORM.experiment_id == experiment_id)
                .order_by(ResearchNoteORM.created_at)
            ).all()
            return [
                {
                    "id": row.id,
                    "experiment_id": row.experiment_id,
                    "content": row.content,
                    "created_at": row.created_at,
                }
                for row in rows
            ]

    def create_signals(self, mode: DataMode) -> str:
        snapshot = self.data.active_snapshot(mode)
        if snapshot.state not in {DataState.FRESH, DataState.PARTIAL}:
            raise StaleDataError("Latest snapshot is not fresh enough to generate signals.")
        screening = self.screenings.latest(mode)
        parameters = {"screening_id": screening["id"], "target_size": 20}
        batch_key = signal_batch_key(
            "current-multifactor-v1",
            snapshot.latest_session,
            snapshot.id,
            parameters,
        )
        with self.database.session_factory() as session:
            existing = session.scalar(
                select(SignalBatchORM).where(SignalBatchORM.batch_key == batch_key)
            )
            if existing is not None:
                return existing.id
        batch_id = f"signals-{batch_key[:16]}"
        rows = [row for row in screening["rows"] if row["status"] == "candidate"]
        with self.database.session_factory.begin() as session:
            session.add(
                SignalBatchORM(
                    id=batch_id,
                    batch_key=batch_key,
                    strategy="current-multifactor-v1",
                    session=snapshot.latest_session,
                    snapshot_id=snapshot.id,
                    mode=mode.value,
                    parameters_checksum=canonical_checksum(parameters),
                    created_at=datetime.now(UTC),
                )
            )
            session.add_all(
                [
                    SignalORM(
                        id=f"signal-{batch_key[:10]}-{row['ticker']}",
                        batch_id=batch_id,
                        ticker=row["ticker"],
                        rank=row["rank"],
                        score=row["total_score"],
                        action=PortfolioAction.ADD.value,
                        reasons_json=row["positive_drivers"],
                    )
                    for row in rows
                ]
            )
        return batch_id

    def signals(self, mode: DataMode | None = None) -> list[dict[str, Any]]:
        with self.database.session_factory() as session:
            statement = select(SignalBatchORM)
            if mode is not None:
                statement = statement.where(SignalBatchORM.mode == mode.value)
            batches = session.scalars(statement.order_by(SignalBatchORM.created_at.desc())).all()
            result = []
            for batch in batches:
                signals = session.scalars(
                    select(SignalORM).where(SignalORM.batch_id == batch.id).order_by(SignalORM.rank)
                ).all()
                ids = [signal.id for signal in signals]
                outcomes = (
                    session.scalars(
                        select(SignalOutcomeORM).where(SignalOutcomeORM.signal_id.in_(ids))
                    ).all()
                    if ids
                    else []
                )
                by_signal: dict[str, list[dict[str, Any]]] = {}
                for outcome in outcomes:
                    by_signal.setdefault(outcome.signal_id, []).append(
                        {
                            "horizon": outcome.horizon,
                            "outcome_session": outcome.outcome_session,
                            "return_value": outcome.return_value,
                            "reference_price": outcome.reference_price,
                            "benchmark_return": outcome.benchmark_return,
                            "snapshot_id": outcome.snapshot_id,
                        }
                    )
                result.append(
                    {
                        "id": batch.id,
                        "key": batch.batch_key,
                        "strategy": batch.strategy,
                        "session": batch.session,
                        "snapshot_id": batch.snapshot_id,
                        "mode": batch.mode,
                        "parameters_checksum": batch.parameters_checksum,
                        "created_at": batch.created_at,
                        "signals": [
                            {
                                "id": signal.id,
                                "ticker": signal.ticker,
                                "rank": signal.rank,
                                "score": signal.score,
                                "action": signal.action,
                                "reasons": signal.reasons_json,
                                "reference_price": signal.reference_price,
                                "outcomes": by_signal.get(signal.id, []),
                            }
                            for signal in signals
                        ],
                    }
                )
            return result
