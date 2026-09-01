from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pandas as pd

from us_stock_quant.domain.factors import compute_price_factors
from us_stock_quant.domain.holding_overlay import (
    HoldingFactorEvidence,
    HoldingSyncStage,
    HoldingSyncState,
    score_holding_against_reference,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.holding_data_provider import HoldingDataBundle
from us_stock_quant.infrastructure.holding_repositories import (
    HoldingBarRecord,
    HoldingFactorSnapshotRecord,
    HoldingFundamentalRecord,
    HoldingIdentityRecord,
    HoldingRepository,
    HoldingTickerSnapshotRecord,
    SafeHoldingError,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("holding sync clock must be timezone-aware")
    return value.astimezone(UTC)


def _datetime(value: object, field: str) -> datetime:
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if not isinstance(value, datetime):
        raise ValueError(f"holding {field} must be a datetime")
    return _aware(value)


def _optional_number(value: object) -> float | None:
    if value is None or pd.isna(value) or isinstance(value, bool):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


class HoldingSyncService:
    def __init__(
        self,
        repository: HoldingRepository,
        provider: Any,
        data: Any,
        screenings: Any,
        portfolios: Any,
        *,
        runs: Any | None = None,
        bootstrap: Any | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        on_portfolio_ready: Callable[[str], None] | None = None,
    ) -> None:
        self.repository = repository
        self.provider = provider
        self.data = data
        self.screenings = screenings
        self.portfolios = portfolios
        self.runs = runs
        self.bootstrap = bootstrap
        self.clock = clock
        self.on_portfolio_ready = on_portfolio_ready

    def submit(self, portfolio_id: str, tickers: tuple[str, ...] | None = None) -> str:
        if self.runs is None:
            raise RuntimeError("holding sync run manager is not configured")
        existing = self.repository.sync_status(portfolio_id)
        if (
            existing is not None
            and existing.run_id is not None
            and existing.state in {HoldingSyncState.QUEUED, HoldingSyncState.RUNNING}
        ):
            return existing.run_id
        queued_tickers = tickers or self.repository.portfolio_tickers(portfolio_id)
        if not queued_tickers:
            raise ValueError("portfolio contains no holdings")
        run_id = f"run-holding-{uuid4().hex[:32]}"
        now = _aware(self.clock())
        if self.bootstrap is not None:
            enqueue = getattr(self.bootstrap, "enqueue_scope", None)
            if not callable(enqueue):
                raise ValueError("holding bootstrap service is invalid")
            enqueue(
                queued_tickers,
                now.date() - timedelta(days=800),
                now.date(),
                holding_symbols=queued_tickers,
            )
        self.repository.queue_portfolio(portfolio_id, queued_tickers, run_id=run_id, now=now)
        try:
            return self.runs.submit(
                "holding_sync",
                lambda: self.sync(portfolio_id, run_id=run_id),
                request={"portfolio_id": portfolio_id},
                run_id=run_id,
            )
        except Exception:
            for ticker in queued_tickers:
                self.repository.mark_failure(
                    portfolio_id,
                    ticker,
                    stage=HoldingSyncStage.VALIDATING,
                    error=SafeHoldingError("sync_failed", False),
                    now=_aware(self.clock()),
                )
            raise

    def retry(self, portfolio_id: str) -> str:
        status = self.repository.sync_status(portfolio_id)
        if status is not None and status.state in {
            HoldingSyncState.QUEUED,
            HoldingSyncState.RUNNING,
        }:
            if status.run_id is None:
                raise RuntimeError("active holding sync has no run id")
            return status.run_id
        tickers = None if status is None else tuple(item.ticker for item in status.items)
        return self.submit(portfolio_id, tickers)

    def status(self, portfolio_id: str) -> dict[str, object] | None:
        status = self.repository.sync_status(portfolio_id)
        if status is None:
            return None
        items: list[dict[str, object]] = []
        for item in status.items:
            snapshot = self.repository.latest_ticker_snapshot(item.ticker)
            items.append(
                {
                    "ticker": item.ticker,
                    "stage": item.stage.value,
                    "state": item.state.value,
                    "sources": {} if snapshot is None else dict(snapshot.sources),
                    "data_as_of": (None if snapshot is None else snapshot.bars[-1].session),
                    "last_success_at": item.last_success_at,
                    "error": (
                        None
                        if item.safe_error is None
                        else {
                            "code": item.safe_error.code,
                            "retryable": item.safe_error.retryable,
                            "details": {},
                        }
                    ),
                }
            )
        return {
            "portfolio_id": status.portfolio_id,
            "run_id": status.run_id,
            "state": status.state.value,
            "items": items,
        }

    def recover_interrupted(self) -> int:
        return self.repository.recover_interrupted(_aware(self.clock()))

    def sync(self, portfolio_id: str, *, run_id: str | None = None) -> str:
        current = self.repository.sync_status(portfolio_id)
        tickers = (
            tuple(item.ticker for item in current.items)
            if current is not None
            else self.repository.portfolio_tickers(portfolio_id)
        )
        if not tickers:
            raise ValueError("portfolio contains no holdings")
        effective_run_id = run_id or f"sync-holding-{uuid4().hex[:32]}"
        if current is None or current.run_id != effective_run_id:
            self.repository.queue_portfolio(
                portfolio_id,
                tickers,
                run_id=effective_run_id,
                now=_aware(self.clock()),
            )
        ready_count = 0
        for ticker in tickers:
            try:
                self._sync_one(portfolio_id, ticker)
            except ProviderError as error:
                self.repository.mark_failure(
                    portfolio_id,
                    ticker,
                    stage=self._current_stage(portfolio_id, ticker),
                    error=self._safe_provider_error(error),
                    now=_aware(self.clock()),
                )
            else:
                ready_count += 1
        if ready_count:
            current_portfolio = self.portfolios.default(DataMode.LIVE)
            if (
                current_portfolio is not None
                and current_portfolio.get("id") == portfolio_id
                and self.on_portfolio_ready is not None
            ):
                self.on_portfolio_ready(portfolio_id)
        return portfolio_id

    def _sync_one(self, portfolio_id: str, ticker: str) -> None:
        now = _aware(self.clock())
        self.repository.mark_stage(
            portfolio_id,
            ticker,
            stage=HoldingSyncStage.VALIDATING,
            state=HoldingSyncState.RUNNING,
            now=now,
            role_status={"identity": "running"},
        )
        bundle = self.provider.fetch(
            ticker,
            now.date() - timedelta(days=800),
            now.date(),
            now,
        )
        if len(bundle.bars) < 253:
            raise ProviderError(
                "Holding history does not contain 253 valid sessions",
                category="history_insufficient",
                retryable=False,
            )
        self.repository.upsert_identity(
            HoldingIdentityRecord(
                ticker=bundle.identity.ticker,
                name=bundle.identity.name,
                exchange=bundle.identity.exchange,
                sector=bundle.identity.sector,
                cik=bundle.identity.cik,
                listing_state=bundle.identity.listing_state,
                identity_source=bundle.identity.source,
                validated_at=bundle.identity.validated_at,
            )
        )
        self.repository.mark_stage(
            portfolio_id,
            ticker,
            stage=HoldingSyncStage.PRICES,
            state=HoldingSyncState.RUNNING,
            now=_aware(self.clock()),
            role_status={"identity": "ready", "prices": "running"},
        )
        snapshot = self._snapshot_record(bundle, _aware(self.clock()))
        committed = self.repository.commit_ticker_snapshot(snapshot)
        self.repository.mark_stage(
            portfolio_id,
            ticker,
            stage=HoldingSyncStage.FUNDAMENTALS,
            state=HoldingSyncState.RUNNING,
            now=_aware(self.clock()),
            role_status={
                "identity": "ready",
                "prices": "ready",
                "fundamentals": "ready" if bundle.fundamentals is not None else "unavailable",
            },
        )
        base_snapshot_id, evidence = self._score(bundle)
        evidence_key = canonical_checksum(
            {
                "base": base_snapshot_id,
                "ticker": ticker,
                "holding": committed.checksum,
            }
        )
        self.repository.add_factor_snapshot(
            HoldingFactorSnapshotRecord(
                id=f"holding-factor-{evidence_key[:32]}",
                base_snapshot_id=base_snapshot_id,
                ticker=ticker,
                holding_checksum=committed.checksum,
                evidence=self._evidence_json(evidence),
                created_at=_aware(self.clock()),
            )
        )
        role_status = {
            "identity": "ready",
            "prices": "ready",
            "fundamentals": "ready" if bundle.fundamentals is not None else "unavailable",
            "decision": "ready" if evidence.eligible else "review",
        }
        state = (
            HoldingSyncState.READY if bundle.fundamentals is not None else HoldingSyncState.PARTIAL
        )
        self.repository.mark_stage(
            portfolio_id,
            ticker,
            stage=HoldingSyncStage.COMPLETE,
            state=state,
            now=_aware(self.clock()),
            role_status=role_status,
        )

    def _snapshot_record(
        self, bundle: HoldingDataBundle, created_at: datetime
    ) -> HoldingTickerSnapshotRecord:
        history_source = bundle.sources["history"]
        bars = tuple(
            HoldingBarRecord(
                ticker=str(row.ticker),
                session=(
                    row.session.date()
                    if isinstance(row.session, (datetime, pd.Timestamp))
                    else row.session
                ),
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
                adjustment_factor=float(row.adjustment_factor),
                adjusted_open=float(row.adjusted_open),
                adjusted_high=float(row.adjusted_high),
                adjusted_low=float(row.adjusted_low),
                adjusted_close=float(row.adjusted_close),
                volume=float(row.volume),
                source=history_source,
                fetched_at=created_at,
            )
            for row in bundle.bars.itertuples(index=False)
        )
        fundamental = self._fundamental_record(bundle.fundamentals)
        checksum = canonical_checksum(
            {
                "ticker": bundle.identity.ticker,
                "bars": [
                    {
                        "session": bar.session,
                        "open": bar.open,
                        "high": bar.high,
                        "low": bar.low,
                        "close": bar.close,
                        "adjustment_factor": bar.adjustment_factor,
                        "adjusted_open": bar.adjusted_open,
                        "adjusted_high": bar.adjusted_high,
                        "adjusted_low": bar.adjusted_low,
                        "adjusted_close": bar.adjusted_close,
                        "volume": bar.volume,
                    }
                    for bar in bars
                ],
                "fundamentals": (
                    None
                    if fundamental is None
                    else {
                        "observed_at": fundamental.observed_at,
                        "available_at": fundamental.available_at,
                        "return_on_equity": fundamental.return_on_equity,
                        "net_margin": fundamental.net_margin,
                        "free_cash_flow_margin": fundamental.free_cash_flow_margin,
                        "debt_to_equity": fundamental.debt_to_equity,
                        "earnings_yield": fundamental.earnings_yield,
                        "free_cash_flow_yield": fundamental.free_cash_flow_yield,
                        "factor_coverage": fundamental.factor_coverage,
                    }
                ),
                "sources": dict(bundle.sources),
            }
        )
        return HoldingTickerSnapshotRecord(
            id=f"holding-{bundle.identity.ticker}-{checksum[:32]}",
            ticker=bundle.identity.ticker,
            checksum=checksum,
            bars=bars,
            fundamentals=fundamental,
            sources=bundle.sources,
            created_at=created_at,
        )

    @staticmethod
    def _fundamental_record(
        raw: Mapping[str, Any] | None,
    ) -> HoldingFundamentalRecord | None:
        if raw is None:
            return None
        available = raw.get("available_at")
        return HoldingFundamentalRecord(
            ticker=str(raw["ticker"]),
            observed_at=_datetime(raw["observed_at"], "observed_at"),
            available_at=(None if available is None else _datetime(available, "available_at")),
            return_on_equity=_optional_number(raw.get("return_on_equity")),
            net_margin=_optional_number(raw.get("net_margin")),
            free_cash_flow_margin=_optional_number(raw.get("free_cash_flow_margin")),
            debt_to_equity=_optional_number(raw.get("debt_to_equity")),
            earnings_yield=_optional_number(raw.get("earnings_yield")),
            free_cash_flow_yield=_optional_number(raw.get("free_cash_flow_yield")),
            factor_coverage=float(raw["factor_coverage"]),
            provider=str(raw["provider"]),
        )

    def _score(self, bundle: HoldingDataBundle) -> tuple[str, HoldingFactorEvidence]:
        for _ in range(3):
            snapshot = self.data.active_snapshot(DataMode.LIVE)
            reference = self.screenings.reference_frame(DataMode.LIVE)
            holding_row = self._holding_row(bundle)
            evidence = score_holding_against_reference(reference, holding_row)
            if self.data.active_snapshot(DataMode.LIVE).id == snapshot.id:
                return snapshot.id, evidence
        raise ProviderError(
            "Holding decision snapshot changed repeatedly",
            category="decision_unavailable",
            retryable=True,
        )

    def _holding_row(self, bundle: HoldingDataBundle) -> dict[str, object]:
        bars = bundle.bars.sort_values("session").reset_index(drop=True)
        market = self.data.read_frame("market", DataMode.LIVE)
        bar_sessions = pd.to_datetime(bars["session"], errors="coerce").dt.normalize()
        if bar_sessions.isna().any() or bar_sessions.duplicated().any():
            raise ValueError("holding bar sessions are invalid")
        spy = market.loc[market["series"] == "SPY", ["session", "value"]].copy()
        spy["session"] = pd.to_datetime(spy["session"], errors="coerce").dt.normalize()
        if spy["session"].isna().any() or spy["session"].duplicated().any():
            raise ValueError("holding benchmark sessions are invalid")
        spy = spy.loc[
            (spy["session"] >= bar_sessions.iloc[0]) & (spy["session"] <= bar_sessions.iloc[-1])
        ].sort_values("session")
        aligned_spy = spy.set_index("session")["value"].reindex(pd.Index(bar_sessions))
        if spy.empty or aligned_spy.isna().any():
            raise ValueError("holding benchmark coverage is incomplete")
        factors = compute_price_factors(
            bars["adjusted_close"].astype(float),
            aligned_spy.reset_index(drop=True).astype(float),
            observed_at=_aware(self.clock()),
        )
        fundamental = bundle.fundamentals or {}
        return {
            "ticker": bundle.identity.ticker,
            "sector": bundle.identity.sector,
            "price": float(bars.iloc[-1]["adjusted_close"]),
            "median_dollar_volume_20d": float(
                (bars["close"].astype(float) * bars["volume"].astype(float)).iloc[-20:].median()
            ),
            "valid_sessions": len(bars),
            "price_coverage": min(1.0, len(bars) / len(spy)),
            "price_state": "fresh",
            "momentum_12_1": factors.momentum_12_1,
            "momentum_6_1": factors.momentum_6_1,
            "roe": _optional_number(fundamental.get("return_on_equity")),
            "net_margin": _optional_number(fundamental.get("net_margin")),
            "fcf_margin": _optional_number(fundamental.get("free_cash_flow_margin")),
            "debt_to_equity": _optional_number(fundamental.get("debt_to_equity")),
            "earnings_yield": _optional_number(fundamental.get("earnings_yield")),
            "fcf_yield": _optional_number(fundamental.get("free_cash_flow_yield")),
            "volatility_63d": factors.volatility_63d,
            "max_drawdown_252d": factors.max_drawdown_252d,
            "beta_252d": factors.beta_252d,
        }

    @staticmethod
    def _evidence_json(evidence: HoldingFactorEvidence) -> dict[str, object]:
        return {
            "ticker": evidence.ticker,
            "sector": evidence.sector,
            "analysis_origin": evidence.analysis_origin,
            "eligible": evidence.eligible,
            "factor_coverage": evidence.factor_coverage,
            "shadow_score": evidence.shadow_score,
            "shadow_rank": evidence.shadow_rank,
            "group_scores": dict(evidence.group_scores),
            "reason_codes": list(evidence.reason_codes),
            "candidate": (
                None
                if evidence.candidate is None
                else {
                    "ticker": evidence.candidate.ticker,
                    "sector": evidence.candidate.sector,
                    "rank": evidence.candidate.rank,
                    "score": evidence.candidate.score,
                }
            ),
        }

    def _current_stage(self, portfolio_id: str, ticker: str) -> HoldingSyncStage:
        item = self.repository.sync_item(portfolio_id, ticker)
        return HoldingSyncStage.VALIDATING if item is None else item.stage

    @staticmethod
    def _safe_provider_error(error: ProviderError) -> SafeHoldingError:
        if error.category == "invalid_ticker":
            return SafeHoldingError("invalid_ticker", False)
        if error.category == "inactive_listing":
            return SafeHoldingError("inactive_listing", False)
        if error.category == "identity_unavailable":
            return SafeHoldingError("identity_unavailable", True)
        if error.category == "history_unavailable":
            return SafeHoldingError("history_unavailable", True)
        if error.category == "history_insufficient":
            return SafeHoldingError("history_insufficient", False)
        if error.category == "decision_unavailable":
            return SafeHoldingError("decision_unavailable", True)
        return SafeHoldingError("sync_failed", False)
