from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import exchange_calendars as xcals
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import text

from us_stock_quant.application.corporate_action_evidence import CorporateActionCoverage
from us_stock_quant.application.factor_research import AgentTrialLedger
from us_stock_quant.application.quant_research import ResearchContextArtifact
from us_stock_quant.application.quant_research_adapters import (
    AutoQuantHarness,
    NorthstarResearchContextExporter,
    _feature_name,
)
from us_stock_quant.application.research_execution import (
    ResearchExecutionAuthority,
    bind_execution_authority,
    reset_execution_authority,
)
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import (
    CorporateActionMatch,
    CorporateActionRecord,
    EvidenceRequest,
    MarketEvidenceRow,
    SplitAdjustmentCheck,
)
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.universe_history import membership_frame
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence, CapturedPage
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore
from us_stock_quant.infrastructure.orm import (
    AgentTrialAttemptCompletionORM,
    NewsAiAnalysisORM,
    NewsEventORM,
    NewsEventSourceORM,
    NewsEventSymbolORM,
    NewsIngestionRunORM,
    NewsProviderRunItemORM,
    NewsSourceItemORM,
    NewsUniverseSnapshotORM,
    NewsUniverseSymbolORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)


def bars() -> pd.DataFrame:
    calendar = xcals.get_calendar("XNYS")
    sessions = calendar.sessions_in_range("2018-01-01", "2026-04-07")
    rows: list[dict[str, object]] = []
    for offset, ticker in enumerate(("AAPL", "AMD", "MSFT", "NVDA", "COST", "SPY")):
        close = 100 + offset * 10 + np.arange(len(sessions), dtype=float) * (0.1 + offset * 0.01)
        for index, session in enumerate(sessions):
            rows.append(
                {
                    "session": session.date(),
                    "ticker": ticker,
                    "open": close[index] * 0.999,
                    "high": close[index] * 1.005,
                    "low": close[index] * 0.995,
                    "close": close[index],
                    "adjusted_close": close[index],
                    "volume": 1_000_000 + offset * 10_000 + index,
                }
            )
    return pd.DataFrame(rows)


def test_feature_name_compacts_long_sec_tags_without_collision_or_data_loss() -> None:
    shared = "SensitivityAnalysisOfFairValueOfInterestsContinuedToBeHeldByTransferor"
    first = _feature_name(shared + "DiscountRatePercent")
    second = _feature_name(shared + "PrepaymentSpeedPercent")

    assert first == _feature_name(shared + "DiscountRatePercent")
    assert first != second
    assert len(first) <= 72
    assert len(second) <= 72
    assert first.startswith("sensitivity_analysis_of_fair_value")


class Data:
    def active_snapshot(self, mode: DataMode) -> SnapshotRef:
        assert mode is DataMode.LIVE
        return SnapshotRef("live-snapshot-1", mode, date(2026, 4, 7), DataState.FRESH)

    def manifest(self, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return {
            "snapshot_id": "live-snapshot-1",
            "checksum": "snapshot-checksum",
            "metadata": {
                "provider": "northstar-live-cascade",
                "historical_universe_state": "available",
            },
        }

    def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
        assert mode is DataMode.LIVE
        frame = bars()
        if kind == "bars":
            return frame.loc[frame["ticker"] != "SPY"].copy()
        if kind == "market":
            return (
                frame.loc[frame["ticker"] == "SPY", ["session", "adjusted_close"]]
                .rename(columns={"adjusted_close": "value"})
                .assign(series="SPY")
            )
        if kind == "universe_history":
            return membership_frame(
                {
                    date(2018, 1, 1): {"AAPL", "AMD", "COST", "MSFT", "NVDA"},
                },
                source="test-history",
                version="test-v1",
                checksum="a" * 64,
            )
        raise AssertionError(kind)


class RiskExposureData(Data):
    _sectors = {
        "AAPL": "Information Technology",
        "AMD": "Information Technology",
        "COST": "Consumer Staples",
        "MSFT": "Information Technology",
        "NVDA": "Information Technology",
    }

    def manifest(self, mode: DataMode) -> dict[str, object]:
        manifest = super().manifest(mode)
        return {**manifest, "files": {"sec_factor_facts": {"path": "unused-in-test"}}}

    def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
        if kind == "bars":
            return (
                super()
                .read_frame(kind, mode)
                .assign(sector=lambda frame: frame["ticker"].map(self._sectors))
            )
        if kind == "sec_factor_facts":
            available = datetime(2017, 3, 1, 21, tzinfo=UTC)
            return pd.DataFrame(
                [
                    {
                        "ticker": ticker,
                        "tag": "EntityCommonStockSharesOutstanding",
                        "value": float(1_000_000_000 + index * 100_000_000),
                        "unit": "shares",
                        "period_start": date(2016, 12, 31),
                        "period_end": date(2016, 12, 31),
                        "fiscal_year": 2016,
                        "fiscal_period": "FY",
                        "form": "10-K",
                        "filing_date": available.date(),
                        "accepted_at": available,
                        "available_at": available,
                        "accession": f"{ticker}-2016-shares",
                    }
                    for index, ticker in enumerate(sorted(self._sectors))
                ]
            )
        return super().read_frame(kind, mode)


class ShortHistoryData(Data):
    def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
        frame = super().read_frame(kind, mode)
        if "session" in frame:
            return frame.loc[pd.to_datetime(frame["session"]).dt.date <= date(2024, 12, 30)]
        return frame


def test_context_export_requires_feature_warmup_and_two_independent_holdouts(
    tmp_path: Path,
) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=ShortHistoryData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    with pytest.raises(ValueError, match="2016|warm-up|outer holdout"):
        exporter.freeze(
            "quant-run-short-three-layer-history",
            question="Require independent factor and strategy holdouts.",
            include_trading_reports=False,
        )


class Research:
    def strategy_evidence(self, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return {
            "strategy": "price-baseline-v2",
            "mode": "live",
            "status": "research_only",
            "backtest_id": "backtest-1",
            "snapshot_id": "live-snapshot-1",
            "checks": [{"code": "holdout", "state": "passed", "message": "ready"}],
            "limitations": [],
            "created_at": datetime(2026, 4, 8, tzinfo=UTC),
        }

    def factor_studies(self, mode: DataMode) -> list[dict[str, object]]:
        assert mode is DataMode.LIVE
        return []


class CompleteBenchmarkData(Data):
    def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
        if kind != "market":
            return super().read_frame(kind, mode)
        spy = super().read_frame(kind, mode)
        qqq = spy.assign(series="QQQ", value=lambda frame: frame["value"] * 1.1)
        return pd.concat([spy, qqq], ignore_index=True)


class CompleteBenchmarkResearch(Research):
    def strategy_benchmark(self, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        sessions = xcals.get_calendar("XNYS").sessions_in_range("2018-01-01", "2026-04-07")
        return {
            "backtest_id": "backtest-1",
            "snapshot_id": "live-snapshot-1",
            "strategy_version_id": "strategy-price-baseline-v2",
            "points": [
                {"session": item.date(), "nav": 100_000.0 + offset}
                for offset, item in enumerate(sessions)
            ],
        }


class RaggedMembershipData(Data):
    def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
        if kind == "bars":
            source = bars()
            meta = source.loc[source["ticker"].eq("AAPL")].assign(ticker="META")
            return pd.concat([source.loc[source["ticker"].ne("SPY")], meta], ignore_index=True)
        if kind == "universe_history":
            return membership_frame(
                {
                    date(2018, 1, 1): {"AAPL", "AMD", "COST", "META", "MSFT"},
                    date(2021, 1, 4): {"AAPL", "AMD", "COST", "MSFT", "NVDA"},
                },
                source="test-history",
                version="test-v1",
                checksum="a" * 64,
            )
        return super().read_frame(kind, mode)


class Screenings:
    def latest(self, mode: DataMode) -> dict[str, object]:
        assert mode is DataMode.LIVE
        return {
            "id": "screening-1",
            "snapshot_id": "live-snapshot-1",
            "rows": [
                {"ticker": ticker, "rank": index + 1}
                for index, ticker in enumerate(("AAPL", "AMD", "MSFT", "NVDA", "COST"))
            ],
        }


class Portfolios:
    def default(self, mode: DataMode) -> dict[str, object] | None:
        assert mode is DataMode.LIVE
        return {
            "id": "portfolio-1",
            "cash_balance_usd": 1200.0,
            "positions": [{"ticker": "AAPL", "shares": 2.0, "cost_basis": 180.0}],
        }


class RecordingSipProvider:
    def __init__(self) -> None:
        self.requests: list[EvidenceRequest] = []

    def fetch(self, request: EvidenceRequest) -> CapturedEvidence:
        self.requests.append(request)
        calendar = TradingCalendar()
        source = bars()
        source["session"] = pd.to_datetime(source["session"]).dt.date
        source = source.loc[
            source["ticker"].isin(request.symbols)
            & source["session"].between(request.start, request.end)
        ]
        rows = tuple(
            sorted(
                (
                    MarketEvidenceRow.daily_bar(
                        session=row.session,
                        ticker=row.ticker,
                        open=row.open,
                        high=row.high,
                        low=row.low,
                        close=row.close,
                        volume=row.volume,
                        trade_count=100,
                        vwap=(row.high + row.low + row.close) / 3.0,
                        available_at=calendar.session_close(row.session),
                    )
                    for row in source.itertuples(index=False)
                ),
                key=lambda item: (item.ticker, item.session),
            )
        )
        raw = b'{"authority":"test-alpaca-sip"}'
        return CapturedEvidence(
            request=request,
            pages=(CapturedPage(1, raw, hashlib.sha256(raw).hexdigest()),),
            rows=rows,
            received_at=datetime(2025, 1, 2, tzinfo=UTC),
        )


class FixedCorporateActions:
    def refresh(
        self, *, symbols: tuple[str, ...], start: date, end: date
    ) -> CorporateActionCoverage:
        assert "NVDA" in symbols and start < date(2020, 6, 8) < end
        common = {
            "ticker": "NVDA",
            "declaration_date": date(2020, 5, 20),
            "effective_date": date(2020, 6, 8),
            "record_date": date(2020, 6, 5),
            "payable_date": date(2020, 6, 5),
            "ratio": Decimal("10"),
            "received_at": datetime(2024, 5, 22, 22, tzinfo=UTC),
        }
        first = CorporateActionRecord.split(
            provider="alpaca_corporate_actions",
            provider_event_id="alpaca-nvda-split",
            receipt_id="a" * 64,
            **common,
        )
        second = CorporateActionRecord.split(
            provider="massive_corporate_actions",
            provider_event_id="massive-nvda-split",
            receipt_id="b" * 64,
            **common,
        )
        match = CorporateActionMatch.confirmed(first, second)
        return CorporateActionCoverage(
            matches=(match,),
            formal_available=True,
            records=(first, second),
            receipt_ids=("a" * 64, "b" * 64),
        )


class UnavailableCorporateActions:
    def refresh(
        self, *, symbols: tuple[str, ...], start: date, end: date
    ) -> CorporateActionCoverage:
        assert symbols and start < end
        return CorporateActionCoverage(matches=(), formal_available=False)


def test_context_export_uses_canonical_unavailable_corporate_action_evidence(
    tmp_path: Path,
) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
        corporate_actions=UnavailableCorporateActions(),
    )

    artifact = exporter.freeze(
        "quant-run-unavailable-actions",
        question="Preserve canonical unavailable corporate action evidence.",
        include_trading_reports=False,
    )

    assert artifact.manifest["market_data"]["corporate_action_evidence"] == {
        "status": "unavailable",
        "reason": "corporate_action_sources_disagree",
    }


def test_corporate_action_payload_accepts_primary_dividend_without_fabricating_dates() -> None:
    record = CorporateActionRecord.dividend(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-aapl-dividend",
        ticker="AAPL",
        declaration_date=date(2024, 5, 2),
        effective_date=date(2024, 5, 10),
        record_date=None,
        payable_date=None,
        cash=Decimal("0.25"),
        currency="USD",
        received_at=datetime(2024, 5, 2, 18, tzinfo=UTC),
        receipt_id="a" * 64,
    )
    match = CorporateActionMatch.from_primary(status="confirmed_primary", record=record)

    payload = NorthstarResearchContextExporter._corporate_action_payload(
        CorporateActionCoverage(
            matches=(match,),
            formal_available=True,
            records=(record,),
            receipt_ids=("a" * 64,),
            receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
        ),
        symbols=("AAPL",),
        start=date(2024, 5, 1),
        end=date(2024, 5, 31),
    )

    assert payload["source"] == "alpaca-twelve-corporate-actions-v2"
    assert payload["actions"] == [
        {
            "match_checksum": match.checksum,
            "kind": "cash_dividend",
            "ticker": "AAPL",
            "ex_session": "2024-05-10",
            "record_session": None,
            "payable_date": None,
            "available_at": TradingCalendar().session_open(date(2024, 5, 10)).isoformat(),
            "ratio": None,
            "cash_per_share": "0.25",
        }
    ]


def test_corporate_action_payload_preserves_dual_source_dividend_confirmation() -> None:
    alpaca = CorporateActionRecord.dividend(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-acn-dividend",
        ticker="ACN",
        declaration_date=date(2024, 5, 2),
        effective_date=date(2024, 5, 10),
        record_date=date(2024, 5, 13),
        payable_date=date(2024, 5, 16),
        cash=Decimal("1.29"),
        currency=None,
        received_at=datetime(2024, 5, 2, 18, tzinfo=UTC),
        receipt_id="a" * 64,
    )
    massive = CorporateActionRecord.dividend(
        provider="massive_corporate_actions",
        provider_event_id="massive-acn-dividend",
        ticker="ACN",
        declaration_date=None,
        effective_date=date(2024, 5, 10),
        record_date=date(2024, 5, 13),
        payable_date=date(2024, 5, 17),
        cash=Decimal("1.29"),
        currency="USD",
        received_at=datetime(2024, 5, 2, 18, tzinfo=UTC),
        receipt_id="b" * 64,
    )
    match = CorporateActionMatch.confirmed_dividend(alpaca, massive)

    payload = NorthstarResearchContextExporter._corporate_action_payload(
        CorporateActionCoverage(
            matches=(match,),
            formal_available=True,
            records=(alpaca, massive),
            receipt_ids=("a" * 64, "b" * 64),
            receipt_by_provider=(
                ("alpaca_corporate_actions", "a" * 64),
                ("massive_corporate_actions", "b" * 64),
            ),
        ),
        symbols=("ACN",),
        start=date(2024, 5, 1),
        end=date(2024, 5, 31),
    )

    assert payload["source"] == "alpaca-massive-twelve-corporate-actions-v3"
    assert payload["actions"] == [
        {
            "match_checksum": match.checksum,
            "kind": "cash_dividend",
            "ticker": "ACN",
            "ex_session": "2024-05-10",
            "record_session": "2024-05-13",
            "payable_date": None,
            "available_at": TradingCalendar().session_open(date(2024, 5, 10)).isoformat(),
            "ratio": None,
            "cash_per_share": "1.29",
        }
    ]


def test_corporate_action_payload_canonicalizes_multiple_matches_and_receipts() -> None:
    records = tuple(
        CorporateActionRecord.dividend(
            provider="alpaca_corporate_actions",
            provider_event_id=f"alpaca-{ticker.lower()}-dividend",
            ticker=ticker,
            declaration_date=date(2024, 5, 2),
            effective_date=date(2024, 5, 10),
            record_date=None,
            payable_date=None,
            cash=Decimal(cash),
            currency="USD",
            received_at=datetime(2024, 5, 2, 18, tzinfo=UTC),
            receipt_id="a" * 64,
        )
        for ticker, cash in (("AAPL", "0.25"), ("MSFT", "0.75"))
    )
    matches = tuple(
        CorporateActionMatch.from_primary(status="confirmed_primary", record=record)
        for record in records
    )
    reversed_matches = tuple(reversed(sorted(matches, key=lambda item: item.checksum)))

    payload = NorthstarResearchContextExporter._corporate_action_payload(
        CorporateActionCoverage(
            matches=reversed_matches,
            formal_available=True,
            records=tuple(reversed(records)),
            receipt_ids=("a" * 64,),
            receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
        ),
        symbols=("AAPL", "MSFT"),
        start=date(2024, 5, 1),
        end=date(2024, 5, 31),
    )

    expected = sorted(match.checksum for match in matches)
    assert payload["match_checksums"] == expected
    assert [item["match_checksum"] for item in payload["actions"]] == expected


def test_corporate_action_payload_accepts_split_confirmed_by_adjustment_receipts() -> None:
    record = CorporateActionRecord.split(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-nvda-split",
        ticker="NVDA",
        declaration_date=date(2024, 5, 20),
        effective_date=date(2024, 6, 10),
        record_date=date(2024, 6, 8),
        payable_date=date(2024, 6, 7),
        ratio=Decimal("10"),
        received_at=datetime(2024, 5, 20, 18, tzinfo=UTC),
        receipt_id="a" * 64,
    )
    check = SplitAdjustmentCheck.create(
        ticker="NVDA",
        effective_date=date(2024, 6, 10),
        ratio=Decimal("10"),
        raw_receipt_id="b" * 64,
        adjusted_receipt_id="c" * 64,
        observed_at=datetime(2024, 6, 11, tzinfo=UTC),
    )
    match = CorporateActionMatch.from_primary(
        status="confirmed",
        record=record,
        supporting_checksums=(check.checksum,),
    )

    payload = NorthstarResearchContextExporter._corporate_action_payload(
        CorporateActionCoverage(
            matches=(match,),
            formal_available=True,
            records=(record,),
            receipt_ids=("a" * 64,),
            receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
        ),
        symbols=("NVDA",),
        start=date(2024, 5, 1),
        end=date(2024, 6, 30),
    )

    assert payload["source"] == "alpaca-twelve-corporate-actions-v2"
    assert payload["actions"][0]["ratio"] == str(match.ratio)


def test_corporate_action_payload_accepts_primary_split_without_optional_twelve() -> None:
    record = CorporateActionRecord.split(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-nvda-primary-split",
        ticker="NVDA",
        declaration_date=date(2024, 5, 20),
        effective_date=date(2024, 6, 10),
        record_date=date(2024, 6, 8),
        payable_date=date(2024, 6, 7),
        ratio=Decimal("10"),
        received_at=datetime(2024, 5, 20, 18, tzinfo=UTC),
        receipt_id="a" * 64,
    )
    match = CorporateActionMatch.from_primary(status="confirmed_primary", record=record)

    payload = NorthstarResearchContextExporter._corporate_action_payload(
        CorporateActionCoverage(
            matches=(match,),
            formal_available=True,
            records=(record,),
            receipt_ids=("a" * 64,),
            receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
        ),
        symbols=("NVDA",),
        start=date(2024, 5, 1),
        end=date(2024, 6, 30),
    )

    assert payload["actions"][0]["ratio"] == str(match.ratio)


def test_corporate_action_payload_rejects_unconfirmed_primary_action() -> None:
    record = CorporateActionRecord.dividend(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-aapl-dividend",
        ticker="AAPL",
        declaration_date=date(2024, 5, 2),
        effective_date=date(2024, 5, 10),
        record_date=None,
        payable_date=None,
        cash=Decimal("0.25"),
        currency="USD",
        received_at=datetime(2024, 5, 2, 18, tzinfo=UTC),
        receipt_id="a" * 64,
    )
    match = CorporateActionMatch.from_primary(status="single_source", record=record)

    with pytest.raises(ValueError, match="not formally confirmed"):
        NorthstarResearchContextExporter._corporate_action_payload(
            CorporateActionCoverage(
                matches=(match,),
                formal_available=True,
                records=(record,),
                receipt_ids=("a" * 64,),
                receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
            ),
            symbols=("AAPL",),
            start=date(2024, 5, 1),
            end=date(2024, 5, 31),
        )


def _owned_context_publication(
    tmp_path: Path,
    *,
    run_id: str,
) -> tuple[Database, NorthstarResearchContextExporter, ResearchContextArtifact]:
    database = Database.from_path(tmp_path / f"{run_id}.sqlite3")
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id=run_id,
                mode="live",
                question="Exercise exact context publication recovery.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="freeze_context",
                completed_rounds=0,
                runtime_round_offset=0,
                formal_state="pending",
                execution_owner_id="owner-context-1",
                execution_fence=7,
                context_id=None,
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
    exporter = NorthstarResearchContextExporter(
        tmp_path / "quant",
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
        database=database,
    )
    token = bind_execution_authority(ResearchExecutionAuthority(run_id, "owner-context-1", 7))
    try:
        artifact = exporter.freeze(
            run_id,
            question="Exercise exact context publication recovery.",
            include_trading_reports=False,
        )
    finally:
        reset_execution_authority(token)
    assert artifact.execution_owner_id == "owner-context-1"
    assert artifact.execution_fence == 7
    return database, exporter, artifact


def test_context_export_is_live_only_aligned_and_content_addressed(tmp_path: Path) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
        trading_reports=lambda *, cutoff: [
            {
                "result_id": "ai-" + "1" * 32,
                "ticker": "AAPL",
                "analysis_date": "2023-12-01",
                "signal": "Underweight",
                "final_decision": "Keep position size constrained.",
                "report_excerpt": "Saved TradingAgents evidence.",
                "report_truncated": False,
            }
        ],
    )

    artifact = exporter.freeze(
        "quant-run-1",
        question="Find a robust complementary factor.",
        include_trading_reports=True,
    )

    root = tmp_path / "authorities" / "quant-run-1" / "context"
    agent_root = tmp_path / "runs" / "quant-run-1" / "context"
    manifest = json.loads((root / "manifest.json").read_text())
    agent_context = json.loads((agent_root / "agent-context.json").read_text())
    package = json.loads((root / "dataset-package.json").read_text())
    request = json.loads((root / "research-request.json").read_text())
    assert artifact.manifest == manifest
    assert artifact.checksum == manifest["context_checksum"]
    assert manifest["mode"] == "live"
    assert manifest["snapshot_id"] == "live-snapshot-1"
    assert manifest["strategy_id"] == "strategy-price-baseline-v2"
    assert manifest["include_trading_reports"] is True
    assert manifest["trading_reports"] == [
        {"ticker": "AAPL", "analysis_date": "2023-12-01", "signal": "Underweight"}
    ]
    assert artifact.agent_manifest == agent_context
    assert artifact.agent_relative_path == "runs/quant-run-1/context/agent-context.json"
    assert sorted(path.name for path in agent_root.iterdir()) == ["agent-context.json"]
    assert agent_context == {
        "schema_version": 1,
        "mode": "live",
        "strategy": {"id": "strategy-price-baseline-v2"},
        "development": {
            "sources": ["market", "price_volume"],
            "coverage": {"median": 1.0, "minimum_fold": 1.0},
            "features": {
                "market": ["market_spy"],
                "price_volume": [
                    "adjusted_close",
                    "beta_252d",
                    "beta_252d_score",
                    "close",
                    "high",
                    "low",
                    "max_drawdown_252d",
                    "max_drawdown_252d_score",
                    "momentum_12_1",
                    "momentum_6_1",
                    "open",
                    "volatility_63d",
                    "volatility_63d_score",
                    "volume",
                ],
            },
        },
        "trading_reports": [
            {"ticker": "AAPL", "analysis_date": "2023-12-01", "signal": "Underweight"}
        ],
    }
    agent_text = json.dumps(agent_context, sort_keys=True).lower()
    for forbidden in (
        "snapshot",
        "checksum",
        "manifest",
        "expected_sessions",
        "latest_session",
        "factor_studies",
        "forward_return",
        "row_count",
        "report_excerpt",
        "result_id",
        "portfolio",
        "cash_balance",
        "shares",
        "cost_basis",
        "transaction",
        "realized_profit",
        "unrealized_profit",
        "fees",
        "taxes",
    ):
        assert forbidden not in agent_text
    all_sessions = xcals.get_calendar("XNYS").sessions_in_range("2018-01-01", "2026-04-07")
    research_axis = all_sessions[-1824:]
    research_sessions = tuple((*research_axis[:1512], *research_axis[1572:]))
    development = research_sessions[:1260]
    factor_holdout = research_sessions[1260:1512]
    outcome_embargo = research_axis[1512:1572]
    strategy_holdout = research_axis[1572:]
    assert manifest["market_data"]["common_sessions"] == len(research_sessions)
    assert manifest["market_data"]["expected_sessions"] == [
        item.date().isoformat() for item in all_sessions
    ]
    assert manifest["market_data"]["partitions"] == {
        "warmup_sessions": [item.date().isoformat() for item in all_sessions[:-1824]],
        "development_sessions": [item.date().isoformat() for item in development],
        "factor_holdout_sessions": [item.date().isoformat() for item in factor_holdout],
        "factor_to_strategy_embargo_sessions": [
            item.date().isoformat() for item in outcome_embargo
        ],
        "strategy_holdout_sessions": [item.date().isoformat() for item in strategy_holdout],
    }
    assert manifest["market_data"]["benchmark_source"] == "snapshot.market.SPY.adjusted_close"
    assert manifest["market_data"]["price_basis"] == "raw_tradeable"
    assert manifest["market_data"]["volume_basis"] == "raw_shares"
    assert manifest["market_data"]["adjusted_close_basis"] == "split_and_dividend_adjusted"
    assert manifest["market_data"]["corporate_action_evidence"] == {
        "status": "unavailable",
        "reason": "source_does_not_publish_point_in_time_actions",
    }
    assert package["priceAdjustment"] == "raw"
    assert package["schemaVersion"] == 4
    assert package["panelPolicy"] == {
        "alignment": "observed-only",
        "missingObservation": "absent-no-fill",
    }

    assert "corporateActions" not in package
    assert [item["symbol"] for item in package["assets"]] == [
        "AAPL",
        "AMD",
        "COST",
        "MSFT",
        "NVDA",
    ]
    assert request["factorPolicy"]["predictionAssets"] == [
        "AAPL",
        "AMD",
        "COST",
        "MSFT",
        "NVDA",
    ]
    assert "benchmarkPolicy" not in request
    assert (root / "ohlcv" / "AAPL.csv").is_file()
    assert pd.read_csv(root / "benchmarks" / "SPY.csv").columns.tolist() == ["date", "close"]
    equal_weight = pd.read_csv(root / "benchmarks" / "investable_equal_weight.levels.csv")
    assert equal_weight.columns.tolist() == ["date", "available_at", "level"]
    assert len(equal_weight) == len(all_sessions)
    assert equal_weight.iloc[0]["level"] == pytest.approx(1.0)
    assert pd.read_csv(root / "ohlcv" / "AAPL.csv").columns.tolist() == [
        "date",
        "open",
        "high",
        "low",
        "close",
        "adjusted_close",
        "volume",
    ]
    assert len(pd.read_csv(root / "ohlcv" / "AAPL.csv")) == len(all_sessions)
    exported_dates = set(pd.read_csv(root / "ohlcv" / "AAPL.csv")["date"])
    assert all_sessions[-1].date().isoformat() in exported_dates
    assert "holdout" not in agent_text
    assert "demo" not in agent_text

    (agent_root / "agent-context.json").write_text(json.dumps(agent_context, indent=2) + "\n")
    with pytest.raises(RuntimeError, match="publication binding"):
        exporter.verify_publication(artifact)


@pytest.mark.parametrize("zero_shares", [False, True])
def test_context_export_freezes_point_in_time_sector_and_market_cap_exposures(
    tmp_path: Path,
    zero_shares: bool,
) -> None:
    class PossiblyMissingSharesData(RiskExposureData):
        def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
            frame = super().read_frame(kind, mode)
            if kind == "sec_factor_facts" and zero_shares:
                frame.loc[frame["ticker"].eq("AAPL"), "value"] = 0.0
            return frame

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=PossiblyMissingSharesData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    artifact = exporter.freeze(
        "quant-run-risk-exposures",
        question="Freeze point-in-time neutralization exposures.",
        include_trading_reports=False,
    )

    root = tmp_path / "authorities" / "quant-run-risk-exposures" / "context"
    risk = pd.read_csv(root / "risk-exposures.csv")
    assert risk.columns.tolist() == [
        "date",
        "ticker",
        "sector",
        "market_cap",
        "market_cap_available_at",
        "market_cap_period_end",
        "market_cap_accession",
    ]
    assert len(risk) == sum(
        len(item["symbols"])
        for item in json.loads((root / "development-membership.json").read_text())["membership"]
    )
    assert risk["sector"].notna().all()
    if zero_shares:
        missing = risk.loc[risk["ticker"].eq("AAPL")]
        assert not missing.empty
        assert missing["market_cap"].isna().all()
        assert missing["market_cap_available_at"].isna().all()
        assert missing["market_cap_accession"].eq("[]").all()
        assert risk.loc[~risk["ticker"].eq("AAPL"), "market_cap"].gt(0).all()
    else:
        assert risk["market_cap"].gt(0).all()
    assert artifact.manifest["market_data"]["risk_exposure_manifest"] == "risk-exposures.csv"
    assert any(record["path"] == "risk-exposures.csv" for record in artifact.manifest["files"])


def test_context_export_publishes_exact_spy_qqq_and_formal_strategy_benchmarks(
    tmp_path: Path,
) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=CompleteBenchmarkData(),  # type: ignore[arg-type]
        research=CompleteBenchmarkResearch(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    artifact = exporter.freeze(
        "quant-run-complete-benchmarks",
        question="Publish exact benchmark evidence.",
        include_trading_reports=False,
    )

    evidence = artifact.manifest["market_data"]["benchmark_evidence"]
    assert evidence["status"] == "complete"
    assert {item["name"] for item in evidence["items"]} == {
        "SPY",
        "QQQ",
        "formal_strategy",
    }
    root = tmp_path / "authorities" / "quant-run-complete-benchmarks" / "context"
    for name in ("SPY", "QQQ", "formal_strategy"):
        frame = pd.read_csv(root / "benchmarks" / f"{name}.levels.csv")
        assert frame.columns.tolist() == ["date", "level", "available_at"]
        assert len(frame) == len(artifact.manifest["market_data"]["expected_sessions"])


def test_ragged_factor_package_keeps_pre_membership_observations(tmp_path: Path) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=RaggedMembershipData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    artifact = exporter.freeze(
        "quant-run-ragged-history",
        question="Preserve causal rolling history.",
        include_trading_reports=False,
    )

    root = tmp_path / "authorities" / "quant-run-ragged-history" / "context"
    nvda = pd.read_csv(root / "ohlcv" / "NVDA.csv")
    membership = json.loads((root / "development-membership.json").read_text())
    nvda_member_days = sum("NVDA" in item["symbols"] for item in membership["membership"])
    assert len(artifact.manifest["market_data"]["expected_sessions"]) == len(nvda)
    assert len(nvda) > nvda_member_days


def test_context_export_binds_repository_owned_sip_receipt_without_private_account_data(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "evidence.sqlite3")
    database.initialize()
    repository = MarketEvidenceRepository(database, MarketEvidenceStore(tmp_path / "runtime"))
    provider = RecordingSipProvider()
    exporter = NorthstarResearchContextExporter(
        tmp_path / "quant",
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
        market_evidence=repository,
        sip_provider=provider,
        corporate_actions=FixedCorporateActions(),
    )

    artifact = exporter.freeze(
        "quant-run-evidence",
        question="Use authoritative public market evidence.",
        include_trading_reports=False,
    )

    manifest = artifact.manifest
    evidence = manifest["market_data"]["vwap_evidence"]
    assert evidence["status"] == "complete"
    assert evidence["provider"] == "alpaca-sip-vwap"
    assert manifest["market_data"]["vwap_receipt_id"] == evidence["receipt_id"]
    assert manifest["market_data"]["corporate_action_evidence"]["status"] == "complete"
    assert len(manifest["market_data"]["corporate_action_match_checksums"]) == 1
    assert provider.requests == [
        EvidenceRequest.sip_daily_bars(
            ("AAPL", "AMD", "COST", "MSFT", "NVDA"),
            date.fromisoformat(manifest["market_data"]["first_session"]),
            date.fromisoformat(manifest["market_data"]["last_session"]),
        )
    ]
    root = tmp_path / "quant" / "authorities" / "quant-run-evidence" / "context"
    receipt = json.loads((root / "market-evidence" / "vwap-receipt.json").read_text())
    private_text = json.dumps(receipt, sort_keys=True).lower()
    assert "cash_balance" not in private_text
    assert "shares" not in private_text
    assert "cost_basis" not in private_text
    assert set(pd.read_csv(root / "market-evidence" / "vwap.csv").columns) == {
        "date",
        "ticker",
        "vwap",
        "vwap_provider",
        "vwap_available_at",
    }
    actions = json.loads((root / "market-evidence" / "corporate-actions.json").read_text())
    assert actions["actions"] == [
        {
            "available_at": "2020-06-08T13:30:00+00:00",
            "cash_per_share": None,
            "ex_session": "2020-06-08",
            "kind": "split",
            "match_checksum": manifest["market_data"]["corporate_action_match_checksums"][0],
            "payable_date": "2020-06-05",
            "ratio": "1E+1",
            "record_session": "2020-06-05",
            "ticker": "NVDA",
        }
    ]


def test_agent_sec_catalog_uses_only_development_available_facts(tmp_path: Path) -> None:
    class SecData(Data):
        def manifest(self, mode: DataMode) -> dict[str, object]:
            value = super().manifest(mode)
            value["files"] = {"sec_facts": {"sha256": "b" * 64}}
            return value

        def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
            if kind != "sec_facts":
                return super().read_frame(kind, mode)
            return pd.DataFrame(
                [
                    {
                        "tag": "GrossProfit",
                        "ticker": "AAPL",
                        "available_at": datetime(2020, 2, 1, tzinfo=UTC),
                    },
                    {
                        "tag": "FutureOnlyMetric",
                        "ticker": "AAPL",
                        "available_at": datetime(2024, 12, 1, tzinfo=UTC),
                    },
                ]
            )

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=SecData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    artifact = exporter.freeze(
        "quant-run-sec-catalog",
        question="Test one causally available SEC feature.",
        include_trading_reports=False,
    )

    development = artifact.agent_manifest["development"]
    assert development["sources"] == ["market", "price_volume", "sec"]
    assert development["features"]["sec"] == ["sec_gross_profit"]
    assert "future" not in json.dumps(artifact.agent_manifest).lower()


def test_context_exporter_preserves_raw_ohlcv_and_available_adjusted_close() -> None:
    frame = pd.DataFrame(
        [
            {
                "session": date(2026, 7, 2),
                "open": 400.0,
                "high": 404.0,
                "low": 396.0,
                "close": 400.0,
                "adjusted_close": 99.0,
                "volume": 100_000.0,
            }
        ]
    )

    output = NorthstarResearchContextExporter._tradeable_asset_frame(frame)

    assert output.to_dict(orient="records") == [
        {
            "date": "2026-07-02",
            "open": 400.0,
            "high": 404.0,
            "low": 396.0,
            "close": 400.0,
            "adjusted_close": 99.0,
            "volume": 100_000.0,
        }
    ]


def test_context_export_freezes_point_in_time_cik_identity_from_exact_snapshot(
    tmp_path: Path,
) -> None:
    class ExactCikData(Data):
        def manifest_for_snapshot(self, snapshot_id: str, mode: DataMode) -> dict[str, object]:
            assert snapshot_id == "live-snapshot-1"
            return self.manifest(mode)

        def read_frame_for_snapshot(
            self, kind: str, snapshot_id: str, mode: DataMode
        ) -> pd.DataFrame:
            assert snapshot_id == "live-snapshot-1"
            frame = self.read_frame(kind, mode)
            if kind == "bars":
                ciks = {
                    "AAPL": 320193,
                    "AMD": 2488,
                    "COST": 909832,
                    "MSFT": 789019,
                    "NVDA": 1045810,
                }
                return frame.assign(cik=frame["ticker"].map(ciks).astype("Int64"))
            return frame

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=ExactCikData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    artifact = exporter.freeze(
        "quant-run-cik-identity",
        question="Freeze point-in-time legal-entity identity.",
        include_trading_reports=False,
    )

    assert artifact.manifest["market_data"]["security_identity_manifest"] == (
        "security-identities.csv"
    )
    identities = pd.read_csv(
        tmp_path / "authorities" / "quant-run-cik-identity" / "context" / "security-identities.csv",
        dtype={"cik": "Int64"},
    )
    assert identities.columns.tolist() == ["date", "ticker", "cik"]
    assert identities["cik"].notna().all()
    assert set(identities.loc[identities["ticker"].eq("AAPL"), "cik"]) == {320193}


def test_context_export_fails_closed_when_exact_snapshot_omits_cik(tmp_path: Path) -> None:
    class ExactLegacyData(Data):
        def manifest_for_snapshot(self, snapshot_id: str, mode: DataMode) -> dict[str, object]:
            assert snapshot_id == "live-snapshot-1"
            return self.manifest(mode)

        def read_frame_for_snapshot(
            self, kind: str, snapshot_id: str, mode: DataMode
        ) -> pd.DataFrame:
            assert snapshot_id == "live-snapshot-1"
            return self.read_frame(kind, mode)

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=ExactLegacyData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    with pytest.raises(ValueError, match="CIK"):
        exporter.freeze(
            "quant-run-missing-cik",
            question="Reject an exact LIVE snapshot without identity.",
            include_trading_reports=False,
        )


def test_context_export_risk_exposure_is_bound_to_the_same_point_in_time_cik(
    tmp_path: Path,
) -> None:
    ciks = {
        "AAPL": 320193,
        "AMD": 2488,
        "COST": 909832,
        "MSFT": 789019,
        "NVDA": 1045810,
    }

    class ExactCikRiskData(RiskExposureData):
        def manifest_for_snapshot(self, snapshot_id: str, mode: DataMode) -> dict[str, object]:
            assert snapshot_id == "live-snapshot-1"
            return self.manifest(mode)

        def read_frame_for_snapshot(
            self, kind: str, snapshot_id: str, mode: DataMode
        ) -> pd.DataFrame:
            assert snapshot_id == "live-snapshot-1"
            frame = self.read_frame(kind, mode)
            if kind == "bars":
                return frame.assign(cik=frame["ticker"].map(ciks).astype("Int64"))
            if kind == "sec_factor_facts":
                result = frame.copy()
                result.insert(1, "cik", result["ticker"].map(ciks).astype("Int64"))
                predecessor = result.loc[result["ticker"].eq("AAPL")].iloc[0].copy()
                predecessor["cik"] = 111
                predecessor["value"] = 9_000_000_000.0
                predecessor["period_start"] = date(2017, 12, 31)
                predecessor["period_end"] = date(2017, 12, 31)
                predecessor["accession"] = "aapl-predecessor-shares"
                return pd.concat([result, predecessor.to_frame().T], ignore_index=True)
            return frame

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=ExactCikRiskData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    exporter.freeze(
        "quant-run-cik-risk",
        question="Keep market capitalization on the same legal entity.",
        include_trading_reports=False,
    )

    risk = pd.read_csv(
        tmp_path / "authorities" / "quant-run-cik-risk" / "context" / "risk-exposures.csv"
    )
    assert "cik" in risk
    aapl = risk.loc[risk["ticker"].eq("AAPL")].iloc[-1]
    latest_close = (
        ExactCikRiskData()
        .read_frame("bars", DataMode.LIVE)
        .loc[lambda frame: frame["ticker"].eq("AAPL"), "close"]
        .iloc[-1]
    )
    assert int(aapl["cik"]) == 320193
    assert aapl["market_cap"] == pytest.approx(1_000_000_000.0 * latest_close)
    assert "aapl-predecessor-shares" not in set(risk["market_cap_accession"])


def test_context_discard_never_removes_exact_database_bound_recovered_publication(
    tmp_path: Path,
) -> None:
    run_id = "quant-run-db-bound-context"
    database, exporter, artifact = _owned_context_publication(tmp_path, run_id=run_id)
    now = datetime(2026, 8, 18, tzinfo=UTC)
    try:
        with database.session_factory.begin() as session:
            run = session.get(QuantResearchRunORM, run_id)
            assert run is not None
            session.add(
                ResearchContextSnapshotORM(
                    id=artifact.id,
                    run_id=run_id,
                    checksum=artifact.checksum,
                    relative_path=artifact.relative_path,
                    manifest_json=artifact.manifest,
                    created_at=now,
                )
            )
            run.context_id = artifact.id
            run.state = "cancelled"
            run.current_node = "cancelled"
            run.execution_owner_id = None

        exporter.discard(artifact)

        authority = tmp_path / "quant" / "authorities" / run_id / "context"
        agent = tmp_path / "quant" / "runs" / run_id / "context"
        assert authority.is_dir()
        assert agent.is_dir()
        restarted = NorthstarResearchContextExporter(
            tmp_path / "quant",
            data=Data(),  # type: ignore[arg-type]
            research=Research(),  # type: ignore[arg-type]
            screenings=Screenings(),  # type: ignore[arg-type]
            portfolios=Portfolios(),  # type: ignore[arg-type]
            database=database,
        )
        recovered = restarted.freeze(
            run_id,
            question="Exercise exact context publication recovery.",
            include_trading_reports=False,
        )
        assert recovered.publication_state == "recovered_bound"
        assert (
            recovered.id,
            recovered.checksum,
            recovered.relative_path,
            recovered.agent_relative_path,
            recovered.manifest,
            recovered.agent_manifest,
        ) == (
            artifact.id,
            artifact.checksum,
            artifact.relative_path,
            artifact.agent_relative_path,
            artifact.manifest,
            artifact.agent_manifest,
        )
        restarted.discard(recovered)
        assert authority.is_dir()
        assert agent.is_dir()
    finally:
        database.engine.dispose()


@pytest.mark.parametrize(
    "crash_point",
    ["journal", "first_move", "second_move", "delete"],
)
def test_context_discard_journal_replays_every_crash_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    crash_point: str,
) -> None:
    from us_stock_quant.application import quant_research_adapters as adapters

    run_id = f"quant-run-discard-{crash_point}"
    database, exporter, artifact = _owned_context_publication(tmp_path, run_id=run_id)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, run_id)
        assert run is not None
        run.state = "cancelled"
        run.current_node = "cancelled"
        run.execution_owner_id = None

    class InjectedCrash(RuntimeError):
        pass

    original_replace = adapters.os.replace
    original_rmtree = shutil.rmtree
    crashed = False

    def crashing_replace(source: object, destination: object) -> None:
        nonlocal crashed
        original_replace(source, destination)
        source_path = Path(source)  # type: ignore[arg-type]
        destination_path = Path(destination)  # type: ignore[arg-type]
        journal = destination_path.parent.name == ".research-context-discard"
        authority_move = "authorities" in source_path.parts and destination_path.name.startswith(
            ".context.discard-"
        )
        agent_move = "runs" in source_path.parts and destination_path.name.startswith(
            ".context.discard-"
        )
        selected = {
            "journal": journal,
            "first_move": authority_move,
            "second_move": agent_move,
            "delete": False,
        }[crash_point]
        if selected and not crashed:
            crashed = True
            raise InjectedCrash(f"crash after {crash_point}")

    def crashing_rmtree(path: object, *args: object, **kwargs: object) -> None:
        nonlocal crashed
        original_rmtree(path, *args, **kwargs)  # type: ignore[arg-type]
        if (
            crash_point == "delete"
            and Path(path).name.startswith(".context.discard-")
            and not crashed
        ):
            crashed = True
            raise InjectedCrash("crash after delete")

    try:
        with monkeypatch.context() as crash_patch:
            crash_patch.setattr(adapters.os, "replace", crashing_replace)
            crash_patch.setattr(adapters.shutil, "rmtree", crashing_rmtree)
            with pytest.raises(InjectedCrash, match="crash after"):
                exporter.discard(artifact)
        assert crashed is True

        NorthstarResearchContextExporter(
            tmp_path / "quant",
            data=Data(),  # type: ignore[arg-type]
            research=Research(),  # type: ignore[arg-type]
            screenings=Screenings(),  # type: ignore[arg-type]
            portfolios=Portfolios(),  # type: ignore[arg-type]
            database=database,
        )

        assert not (tmp_path / "quant" / "authorities" / run_id / "context").exists()
        assert not (tmp_path / "quant" / "runs" / run_id / "context").exists()
        assert not list((tmp_path / "quant").rglob(".context.discard-*"))
        journal_root = tmp_path / "quant" / ".research-context-discard"
        assert not journal_root.exists() or not tuple(journal_root.iterdir())
    finally:
        database.engine.dispose()


def _leave_context_discard_after_canonical_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    run_id: str,
) -> tuple[Database, Path, Path, Path, Path]:
    database, exporter, artifact = _owned_context_publication(tmp_path, run_id=run_id)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, run_id)
        assert run is not None
        run.state = "cancelled"
        run.current_node = "cancelled"
        run.execution_owner_id = None

    journal = exporter._discard_journal_path(run_id, artifact.id)
    journal_root = journal.parent
    temporary = journal_root / f".{journal.name}.creating"
    authority = tmp_path / "quant" / "authorities" / run_id / "context"
    agent = tmp_path / "quant" / "runs" / run_id / "context"
    original_fsync_directory = AutoQuantHarness._fsync_directory

    class InjectedCrash(RuntimeError):
        pass

    def crash_before_canonical_parent_fsync(path: Path) -> None:
        if path == journal_root and journal.exists() and not temporary.exists():
            raise InjectedCrash("crash after canonical journal replace")
        original_fsync_directory(path)

    with monkeypatch.context() as crash_patch:
        crash_patch.setattr(
            AutoQuantHarness,
            "_fsync_directory",
            staticmethod(crash_before_canonical_parent_fsync),
        )
        with pytest.raises(InjectedCrash, match="canonical journal replace"):
            exporter.discard(artifact)

    assert journal.is_file()
    assert not temporary.exists()
    assert authority.is_dir()
    assert agent.is_dir()
    return database, journal, journal_root, authority, agent


def test_context_discard_replay_fsyncs_canonical_journal_root_before_first_tree_move(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from us_stock_quant.application import quant_research_adapters as adapters

    database, journal, journal_root, authority, agent = (
        _leave_context_discard_after_canonical_replace(
            tmp_path,
            monkeypatch,
            run_id="quant-run-discard-startup-barrier",
        )
    )
    original_fsync_directory = AutoQuantHarness._fsync_directory
    original_open = adapters.os.open
    original_fsync = adapters.os.fsync
    original_replace = adapters.os.replace
    events: list[str] = []
    journal_root_descriptors: set[int] = set()
    journal_root_open_flags: list[int] = []

    def record_directory_fsync(path: Path) -> None:
        if path == journal_root:
            events.append("journal_root_fsync")
        original_fsync_directory(path)

    def record_tree_move(source: object, destination: object) -> None:
        source_path = Path(source)  # type: ignore[arg-type]
        if source_path in {authority, agent}:
            events.append("tree_move")
        original_replace(source, destination)

    def record_open(
        path: object,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        descriptor = original_open(path, flags, mode, dir_fd=dir_fd)  # type: ignore[arg-type]
        if dir_fd is None and Path(path) == journal_root:  # type: ignore[arg-type]
            journal_root_descriptors.add(descriptor)
            journal_root_open_flags.append(flags)
        return descriptor

    def record_fsync(descriptor: int) -> None:
        if descriptor in journal_root_descriptors:
            events.append("journal_root_fd_fsync")
        original_fsync(descriptor)

    try:
        with monkeypatch.context() as replay_patch:
            replay_patch.setattr(
                AutoQuantHarness,
                "_fsync_directory",
                staticmethod(record_directory_fsync),
            )
            replay_patch.setattr(adapters.os, "open", record_open)
            replay_patch.setattr(adapters.os, "fsync", record_fsync)
            replay_patch.setattr(adapters.os, "replace", record_tree_move)
            NorthstarResearchContextExporter(
                tmp_path / "quant",
                data=Data(),  # type: ignore[arg-type]
                research=Research(),  # type: ignore[arg-type]
                screenings=Screenings(),  # type: ignore[arg-type]
                portfolios=Portfolios(),  # type: ignore[arg-type]
                database=database,
            )

        assert "tree_move" in events
        assert events.index("journal_root_fsync") < events.index("tree_move")
        assert events.index("journal_root_fd_fsync") < events.index("tree_move")
        assert journal_root_open_flags
        assert all(flags & getattr(os, "O_DIRECTORY", 0) for flags in journal_root_open_flags)
        assert all(flags & getattr(os, "O_NOFOLLOW", 0) for flags in journal_root_open_flags)
        assert not journal.exists()
    finally:
        database.engine.dispose()


def test_context_discard_replay_survives_canonical_replace_then_tree_move_crashes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from us_stock_quant.application import quant_research_adapters as adapters

    run_id = "quant-run-discard-double-crash"
    database, journal, journal_root, authority, agent = (
        _leave_context_discard_after_canonical_replace(
            tmp_path,
            monkeypatch,
            run_id=run_id,
        )
    )
    authority_tombstone = (
        tmp_path / "quant" / json.loads(journal.read_text())["authority_tombstone_relative"]
    )
    original_fsync_directory = AutoQuantHarness._fsync_directory
    original_replace = adapters.os.replace
    events: list[str] = []

    class InjectedCrash(RuntimeError):
        pass

    def record_directory_fsync(path: Path) -> None:
        if path == journal_root:
            events.append("journal_root_fsync")
        original_fsync_directory(path)

    def crash_after_first_tree_move(source: object, destination: object) -> None:
        source_path = Path(source)  # type: ignore[arg-type]
        original_replace(source, destination)
        if source_path == authority:
            events.append("authority_move")
            raise InjectedCrash("crash after first tree move")

    try:
        with monkeypatch.context() as replay_patch:
            replay_patch.setattr(
                AutoQuantHarness,
                "_fsync_directory",
                staticmethod(record_directory_fsync),
            )
            replay_patch.setattr(adapters.os, "replace", crash_after_first_tree_move)
            with pytest.raises(InjectedCrash, match="first tree move"):
                NorthstarResearchContextExporter(
                    tmp_path / "quant",
                    data=Data(),  # type: ignore[arg-type]
                    research=Research(),  # type: ignore[arg-type]
                    screenings=Screenings(),  # type: ignore[arg-type]
                    portfolios=Portfolios(),  # type: ignore[arg-type]
                    database=database,
                )

        assert events.index("journal_root_fsync") < events.index("authority_move")
        assert journal.is_file()
        assert not authority.exists()
        assert agent.is_dir()
        assert authority_tombstone.is_dir()

        NorthstarResearchContextExporter(
            tmp_path / "quant",
            data=Data(),  # type: ignore[arg-type]
            research=Research(),  # type: ignore[arg-type]
            screenings=Screenings(),  # type: ignore[arg-type]
            portfolios=Portfolios(),  # type: ignore[arg-type]
            database=database,
        )

        assert not journal.exists()
        assert not authority.exists()
        assert not agent.exists()
        assert not list((tmp_path / "quant").rglob(".context.discard-*"))
    finally:
        database.engine.dispose()


@pytest.mark.parametrize("duplicate_expected", [False, True])
def test_context_discard_replay_rejects_valid_journal_under_wrong_name_before_tree_move(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    duplicate_expected: bool,
) -> None:
    database, journal, journal_root, authority, agent = (
        _leave_context_discard_after_canonical_replace(
            tmp_path,
            monkeypatch,
            run_id=f"quant-run-discard-wrong-name-{duplicate_expected}",
        )
    )
    wrong_name = journal_root / "wrong-name.json"
    if duplicate_expected:
        wrong_name.write_bytes(journal.read_bytes())
    else:
        journal.replace(wrong_name)

    try:
        with pytest.raises(RuntimeError, match="journal"):
            NorthstarResearchContextExporter(
                tmp_path / "quant",
                data=Data(),  # type: ignore[arg-type]
                research=Research(),  # type: ignore[arg-type]
                screenings=Screenings(),  # type: ignore[arg-type]
                portfolios=Portfolios(),  # type: ignore[arg-type]
                database=database,
            )

        assert authority.is_dir()
        assert agent.is_dir()
        assert wrong_name.is_file()
        assert journal.is_file() is duplicate_expected
        assert not list((tmp_path / "quant").rglob(".context.discard-*"))
    finally:
        database.engine.dispose()


@pytest.mark.parametrize(
    "crash_point",
    [
        "open",
        "partial_write",
        "full_write",
        "fsync",
        "before_replace",
        "after_canonical",
        "update_partial_write",
    ],
)
def test_context_discard_temporary_is_never_recovery_authority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    crash_point: str,
) -> None:
    from us_stock_quant.application import quant_research_adapters as adapters

    run_id = f"quant-run-discard-temp-{crash_point}"
    database, exporter, artifact = _owned_context_publication(tmp_path, run_id=run_id)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, run_id)
        assert run is not None
        run.state = "cancelled"
        run.current_node = "cancelled"
        run.execution_owner_id = None

    journal = exporter._discard_journal_path(run_id, artifact.id)
    temporary = journal.parent / f".{journal.name}.creating"
    authority = tmp_path / "quant" / "authorities" / run_id / "context"
    agent = tmp_path / "quant" / "runs" / run_id / "context"
    original_open = adapters.os.open
    original_close = adapters.os.close
    original_write = adapters.os.write
    original_fsync = adapters.os.fsync
    original_replace = adapters.os.replace
    original_unlink = Path.unlink
    temporary_attempt = 0
    descriptors: dict[int, int] = {}

    class InjectedCrash(RuntimeError):
        pass

    def crashing_open(path: object, flags: int, mode: int = 0o777) -> int:
        nonlocal temporary_attempt
        descriptor = original_open(path, flags, mode)  # type: ignore[arg-type]
        if Path(path) == temporary:  # type: ignore[arg-type]
            temporary_attempt += 1
            if crash_point == "open" and temporary_attempt == 1:
                original_close(descriptor)
                raise InjectedCrash("crash after journal temporary open")
            descriptors[descriptor] = temporary_attempt
        return descriptor

    def crashing_write(descriptor: int, value: bytes) -> int:
        attempt = descriptors.get(descriptor)
        selected = (crash_point in {"partial_write", "full_write"} and attempt == 1) or (
            crash_point == "update_partial_write" and attempt == 2
        )
        if selected:
            if crash_point in {"partial_write", "update_partial_write"}:
                original_write(descriptor, value[: max(1, len(value) // 2)])
            else:
                original_write(descriptor, value)
            raise InjectedCrash(f"crash after journal {crash_point}")
        return original_write(descriptor, value)

    def crashing_fsync(descriptor: int) -> None:
        original_fsync(descriptor)
        if crash_point == "fsync" and descriptors.get(descriptor) == 1:
            raise InjectedCrash("crash after journal fsync")

    def crashing_replace(source: object, destination: object) -> None:
        if Path(source) == temporary and Path(destination) == journal:  # type: ignore[arg-type]
            if crash_point == "before_replace":
                raise InjectedCrash("crash before canonical journal replace")
            original_replace(source, destination)
            if crash_point == "after_canonical":
                raise InjectedCrash("crash after canonical journal replace")
            return
        original_replace(source, destination)

    def preserve_pre_replace_temporary(path: Path, *args: object, **kwargs: object) -> None:
        if crash_point == "before_replace" and path == temporary:
            return
        original_unlink(path, *args, **kwargs)  # type: ignore[arg-type]

    try:
        with monkeypatch.context() as crash_patch:
            crash_patch.setattr(adapters.os, "open", crashing_open)
            crash_patch.setattr(adapters.os, "write", crashing_write)
            crash_patch.setattr(adapters.os, "fsync", crashing_fsync)
            crash_patch.setattr(adapters.os, "replace", crashing_replace)
            crash_patch.setattr(Path, "unlink", preserve_pre_replace_temporary)
            with pytest.raises(InjectedCrash, match="crash"):
                exporter.discard(artifact)

        canonical_existed = journal.exists()
        restarted = NorthstarResearchContextExporter(
            tmp_path / "quant",
            data=Data(),  # type: ignore[arg-type]
            research=Research(),  # type: ignore[arg-type]
            screenings=Screenings(),  # type: ignore[arg-type]
            portfolios=Portfolios(),  # type: ignore[arg-type]
            database=database,
        )
        assert not temporary.exists()
        if canonical_existed:
            assert not authority.exists()
            assert not agent.exists()
        else:
            assert authority.is_dir()
            assert agent.is_dir()
            restarted.discard(artifact)
        assert not authority.exists()
        assert not agent.exists()
        assert not journal.exists()
        with database.session_factory() as session:
            run = session.get(QuantResearchRunORM, run_id)
            assert run is not None and run.context_id is None
            assert session.query(ResearchContextSnapshotORM).count() == 0
    finally:
        database.engine.dispose()


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "special"])
def test_context_discard_refuses_linked_or_special_exact_temporary(
    tmp_path: Path,
    attack: str,
) -> None:
    database = Database.from_path(tmp_path / f"discard-temp-{attack}.sqlite3")
    database.initialize()
    root = tmp_path / "quant" / ".research-context-discard"
    root.mkdir(parents=True)
    temporary = root / f".quant-run-hostile-context-{'a' * 24}.json.creating"
    outside = tmp_path / f"outside-discard-temp-{attack}.json"
    outside.write_text("outside\n")
    if attack == "symlink":
        temporary.symlink_to(outside)
    elif attack == "hardlink":
        os.link(outside, temporary)
    else:
        os.mkfifo(temporary)
    try:
        with pytest.raises(RuntimeError, match="journal member"):
            NorthstarResearchContextExporter(
                tmp_path / "quant",
                data=Data(),  # type: ignore[arg-type]
                research=Research(),  # type: ignore[arg-type]
                screenings=Screenings(),  # type: ignore[arg-type]
                portfolios=Portfolios(),  # type: ignore[arg-type]
                database=database,
            )
        assert temporary.exists() or temporary.is_symlink()
        assert outside.read_text() == "outside\n"
    finally:
        database.engine.dispose()


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "unknown"])
def test_context_discard_refuses_non_exact_publication_members(
    tmp_path: Path,
    attack: str,
) -> None:
    run_id = f"quant-run-discard-hostile-{attack}"
    database, exporter, artifact = _owned_context_publication(tmp_path, run_id=run_id)
    authority = tmp_path / "quant" / "authorities" / run_id / "context"
    outside = tmp_path / f"outside-{attack}.txt"
    outside.write_text("outside")
    if attack == "symlink":
        (authority / "hostile").symlink_to(outside)
    elif attack == "hardlink":
        os.link(outside, authority / "hostile")
    else:
        (authority / "hostile").write_text("unknown")
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, run_id)
        assert run is not None
        run.state = "cancelled"
        run.current_node = "cancelled"
        run.execution_owner_id = None
    try:
        with pytest.raises(RuntimeError, match="publication|hardlink|symlink|members"):
            exporter.discard(artifact)
        assert authority.is_dir()
        assert outside.read_text() == "outside"
    finally:
        database.engine.dispose()


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "unknown"])
def test_context_discard_replay_refuses_unknown_or_linked_journal_members(
    tmp_path: Path,
    attack: str,
) -> None:
    database = Database.from_path(tmp_path / f"journal-root-{attack}.sqlite3")
    database.initialize()
    journal_root = tmp_path / "quant" / ".research-context-discard"
    journal_root.mkdir(parents=True)
    outside = tmp_path / f"outside-journal-{attack}.json"
    outside.write_text("{}\n")
    hostile = journal_root / "unknown"
    if attack == "symlink":
        hostile.symlink_to(outside)
    elif attack == "hardlink":
        os.link(outside, hostile)
    else:
        hostile.write_text("unknown")
    try:
        with pytest.raises(RuntimeError, match="journal root|journal member"):
            NorthstarResearchContextExporter(
                tmp_path / "quant",
                data=Data(),  # type: ignore[arg-type]
                research=Research(),  # type: ignore[arg-type]
                screenings=Screenings(),  # type: ignore[arg-type]
                portfolios=Portfolios(),  # type: ignore[arg-type]
                database=database,
            )
        assert hostile.exists() or hostile.is_symlink()
        assert outside.read_text() == "{}\n"
    finally:
        database.engine.dispose()


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "unknown"])
def test_context_discard_refuses_existing_non_authoritative_exact_journal(
    tmp_path: Path,
    attack: str,
) -> None:
    run_id = f"quant-run-hostile-journal-{attack}"
    database, exporter, artifact = _owned_context_publication(tmp_path, run_id=run_id)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, run_id)
        assert run is not None
        run.state = "cancelled"
        run.current_node = "cancelled"
        run.execution_owner_id = None
    journal_root = tmp_path / "quant" / ".research-context-discard"
    journal_root.mkdir()
    journal = exporter._discard_journal_path(run_id, artifact.id)
    outside = tmp_path / f"outside-exact-journal-{attack}.json"
    outside.write_text("{}\n")
    if attack == "symlink":
        journal.symlink_to(outside)
    elif attack == "hardlink":
        os.link(outside, journal)
    else:
        journal.write_text("unknown")
    authority = tmp_path / "quant" / "authorities" / run_id / "context"
    agent = tmp_path / "quant" / "runs" / run_id / "context"
    try:
        with pytest.raises(RuntimeError, match="journal"):
            exporter.discard(artifact)
        assert authority.is_dir()
        assert agent.is_dir()
        assert outside.read_text() == "{}\n"
    finally:
        database.engine.dispose()


def test_context_export_restarts_exactly_after_first_canonical_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from us_stock_quant.application import quant_research_adapters as adapters

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )
    original_replace = adapters.os.replace
    crashed = False

    def crash_before_agent_publish(source: object, destination: object) -> None:
        nonlocal crashed
        source_path = Path(source)  # type: ignore[arg-type]
        destination_path = Path(destination)  # type: ignore[arg-type]
        if (
            not crashed
            and source_path.name == "agent-context"
            and destination_path.name == "context"
        ):
            crashed = True
            raise RuntimeError("injected rename crash")
        original_replace(source, destination)

    monkeypatch.setattr(adapters.os, "replace", crash_before_agent_publish)
    with pytest.raises(RuntimeError, match="injected rename crash"):
        exporter.freeze(
            "quant-run-rename-restart",
            question="Recover the exact frozen context after a rename crash.",
            include_trading_reports=False,
        )
    authority = tmp_path / "authorities" / "quant-run-rename-restart" / "context"
    agent = tmp_path / "runs" / "quant-run-rename-restart" / "context"
    assert authority.is_dir()
    assert not agent.exists()

    artifact = exporter.freeze(
        "quant-run-rename-restart",
        question="Recover the exact frozen context after a rename crash.",
        include_trading_reports=False,
    )

    assert artifact.manifest == json.loads((authority / "manifest.json").read_text())
    assert artifact.agent_manifest == json.loads((agent / "agent-context.json").read_text())
    assert not (tmp_path / ".research-context-staging" / "quant-run-rename-restart").exists()


def test_context_export_replays_both_tree_barriers_and_cleanup_after_second_rename_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )
    run_id = "quant-run-second-rename-restart"
    authority = tmp_path / "authorities" / run_id / "context"
    agent = tmp_path / "runs" / run_id / "context"
    original_fsync_directory = AutoQuantHarness._fsync_directory
    crashed = False

    def crash_after_second_rename(path: Path) -> None:
        nonlocal crashed
        if path == agent.parent and agent.is_dir() and not crashed:
            crashed = True
            raise RuntimeError("second rename completed before parent fsync")
        original_fsync_directory(path)

    with monkeypatch.context() as crash_patch:
        crash_patch.setattr(
            AutoQuantHarness,
            "_fsync_directory",
            staticmethod(crash_after_second_rename),
        )
        with pytest.raises(RuntimeError, match="second rename completed"):
            exporter.freeze(
                run_id,
                question="Recover both canonical context trees after the second rename.",
                include_trading_reports=False,
            )
    assert authority.is_dir()
    assert agent.is_dir()

    fsynced_trees: list[Path] = []
    fsynced_directories: list[Path] = []
    original_fsync_tree = AutoQuantHarness._fsync_tree

    def record_tree(path: Path) -> None:
        fsynced_trees.append(path)
        original_fsync_tree(path)

    def record_directory(path: Path) -> None:
        fsynced_directories.append(path)
        original_fsync_directory(path)

    with monkeypatch.context() as record_patch:
        record_patch.setattr(AutoQuantHarness, "_fsync_tree", staticmethod(record_tree))
        record_patch.setattr(
            AutoQuantHarness,
            "_fsync_directory",
            staticmethod(record_directory),
        )
        artifact = exporter.freeze(
            run_id,
            question="Recover both canonical context trees after the second rename.",
            include_trading_reports=False,
        )

    assert artifact.id.startswith("context-")
    assert {authority, agent} <= set(fsynced_trees)
    assert {authority.parent, agent.parent} <= set(fsynced_directories)
    assert not (tmp_path / ".research-context-staging" / run_id).exists()
    assert not (tmp_path / ".research-context-staging" / f".{run_id}.owner.json").exists()


def _leave_context_publication_after_internal_owner_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    run_id: str,
) -> tuple[NorthstarResearchContextExporter, Path, Path, Path, Path]:
    from us_stock_quant.application import quant_research_adapters as adapters

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )
    staging = tmp_path / ".research-context-staging" / run_id
    marker = staging.parent / f".{run_id}.owner.json"
    authority = tmp_path / "authorities" / run_id / "context"
    agent = tmp_path / "runs" / run_id / "context"
    original_rmdir = adapters.os.rmdir

    class InjectedCrash(RuntimeError):
        pass

    def crash_before_empty_staging_rmdir(path: object) -> None:
        if Path(path) == staging and not tuple(staging.iterdir()):  # type: ignore[arg-type]
            raise InjectedCrash("crash after internal staging owner unlink")
        original_rmdir(path)  # type: ignore[arg-type]

    with monkeypatch.context() as crash_patch:
        crash_patch.setattr(adapters.os, "rmdir", crash_before_empty_staging_rmdir)
        with pytest.raises(InjectedCrash, match="internal staging owner unlink"):
            exporter.freeze(
                run_id,
                question="Recover the exact publication cleanup state.",
                include_trading_reports=False,
            )
    assert authority.is_dir()
    assert agent.is_dir()
    assert staging.is_dir()
    assert not tuple(staging.iterdir())
    assert marker.is_file()
    return exporter, staging, marker, authority, agent


def test_context_export_recovers_cleanup_crash_after_internal_owner_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = "quant-run-cleanup-owner-unlinked"
    exporter, staging, marker, authority, agent = (
        _leave_context_publication_after_internal_owner_unlink(
            tmp_path,
            monkeypatch,
            run_id=run_id,
        )
    )

    artifact = exporter.freeze(
        run_id,
        question="Recover the exact publication cleanup state.",
        include_trading_reports=False,
    )

    assert artifact.id.startswith("context-")
    assert authority.is_dir()
    assert agent.is_dir()
    assert not staging.exists()
    assert not marker.exists()


def test_context_export_replays_cleanup_parent_barrier_after_marker_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )
    run_id = "quant-run-cleanup-marker-unlinked"
    exporter.freeze(
        run_id,
        question="Replay the publication cleanup parent barrier.",
        include_trading_reports=False,
    )
    staging_parent = tmp_path / ".research-context-staging"
    directories: list[Path] = []
    original_fsync_directory = AutoQuantHarness._fsync_directory

    def record_directory(path: Path) -> None:
        directories.append(path)
        original_fsync_directory(path)

    monkeypatch.setattr(
        AutoQuantHarness,
        "_fsync_directory",
        staticmethod(record_directory),
    )

    exporter.freeze(
        run_id,
        question="Replay the publication cleanup parent barrier.",
        include_trading_reports=False,
    )

    assert staging_parent in directories


@pytest.mark.parametrize("attack", ["unknown", "symlink", "hardlink", "special"])
def test_context_export_cleanup_crash_state_rejects_nonempty_or_linked_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    attack: str,
) -> None:
    run_id = f"quant-run-cleanup-hostile-{attack}"
    exporter, staging, marker, authority, agent = (
        _leave_context_publication_after_internal_owner_unlink(
            tmp_path,
            monkeypatch,
            run_id=run_id,
        )
    )
    outside = tmp_path / f"outside-cleanup-{attack}.txt"
    outside.write_text("outside")
    hostile = staging / "unknown"
    if attack == "unknown":
        hostile.write_text("unknown")
    elif attack == "symlink":
        hostile.symlink_to(outside)
    elif attack == "hardlink":
        os.link(outside, hostile)
    else:
        os.mkfifo(hostile)

    with pytest.raises(RuntimeError, match="staging|ownership|symlink|hardlink|special"):
        exporter.freeze(
            run_id,
            question="Recover the exact publication cleanup state.",
            include_trading_reports=False,
        )

    assert staging.is_dir()
    assert marker.is_file()
    assert authority.is_dir()
    assert agent.is_dir()
    assert outside.read_text() == "outside"


def test_existing_context_verification_replays_both_canonical_durability_barriers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )
    run_id = "quant-run-existing-verify-barrier"
    artifact = exporter.freeze(
        run_id,
        question="Replay durability before accepting an existing context.",
        include_trading_reports=False,
    )
    authority = tmp_path / "authorities" / run_id / "context"
    agent = tmp_path / "runs" / run_id / "context"
    trees: list[Path] = []
    directories: list[Path] = []
    original_tree = AutoQuantHarness._fsync_tree
    original_directory = AutoQuantHarness._fsync_directory

    monkeypatch.setattr(
        AutoQuantHarness,
        "_fsync_tree",
        staticmethod(lambda path: (trees.append(path), original_tree(path))[1]),
    )
    monkeypatch.setattr(
        AutoQuantHarness,
        "_fsync_directory",
        staticmethod(lambda path: (directories.append(path), original_directory(path))[1]),
    )

    exporter.verify_publication(artifact)

    assert {authority, agent} <= set(trees)
    assert {authority.parent, agent.parent} <= set(directories)


def test_context_export_recovers_owned_mkdir_crash_but_never_deletes_unknown_staging(
    tmp_path: Path,
) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )
    staging_parent = tmp_path / ".research-context-staging"
    staging_parent.mkdir()
    run_id = "quant-run-owned-mkdir"
    owner = exporter._staging_owner_payload(run_id)
    (staging_parent / f".{run_id}.owner.json").write_text(
        json.dumps(owner, separators=(",", ":"), sort_keys=True) + "\n"
    )
    owned_staging = staging_parent / run_id
    owned_staging.mkdir()
    (owned_staging / "owner.json").write_text("{")

    artifact = exporter.freeze(
        run_id,
        question="Recover an owned staging mkdir crash.",
        include_trading_reports=False,
    )

    assert artifact.manifest["run_id"] == run_id
    assert not (staging_parent / run_id).exists()
    assert not (staging_parent / f".{run_id}.owner.json").exists()

    unknown_run = "quant-run-unknown-staging"
    unknown = staging_parent / unknown_run
    unknown.mkdir()
    (unknown / "private.txt").write_text("unknown")
    with pytest.raises(RuntimeError, match="ownership"):
        exporter.freeze(
            unknown_run,
            question="Never remove an unknown staging tree.",
            include_trading_reports=False,
        )
    assert (unknown / "private.txt").read_text() == "unknown"


def test_context_export_repairs_owner_marker_link_left_by_sigkill(tmp_path: Path) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )
    run_id = "quant-run-owner-link"
    staging_parent = tmp_path / ".research-context-staging"
    staging_parent.mkdir()
    temporary = staging_parent / (exporter._staging_owner_temporary_prefix(run_id) + "sigkill")
    temporary.write_text(
        json.dumps(exporter._staging_owner_payload(run_id), separators=(",", ":"), sort_keys=True)
        + "\n"
    )
    marker = staging_parent / f".{run_id}.owner.json"
    os.link(temporary, marker)
    assert marker.stat().st_nlink == 2

    artifact = exporter.freeze(
        run_id,
        question="Replay owner publication after hard-link and before unlink.",
        include_trading_reports=False,
    )

    assert artifact.manifest["run_id"] == run_id
    assert not temporary.exists()
    assert not marker.exists()


def test_agent_context_bytes_do_not_change_when_holdout_derived_strategy_status_changes(
    tmp_path: Path,
) -> None:
    class StatusResearch(Research):
        def __init__(self, status: str, outcome: float) -> None:
            self.status = status
            self.outcome = outcome

        def strategy_evidence(self, mode: DataMode) -> dict[str, object]:
            return {
                **super().strategy_evidence(mode),
                "status": self.status,
                "final_252": {"qualified": self.outcome > 0, "sharpe": self.outcome},
                "mature_signal_outcomes": [
                    {"signal_id": "late-signal", "realized_return": self.outcome}
                ],
            }

    encoded: list[bytes] = []
    for run_id, status, outcome in (
        ("quant-run-final252-failed", "blocked", -0.5),
        ("quant-run-final252-passed", "paper_ready", 1.5),
    ):
        root = tmp_path / run_id
        exporter = NorthstarResearchContextExporter(
            root,
            data=Data(),  # type: ignore[arg-type]
            research=StatusResearch(status, outcome),  # type: ignore[arg-type]
            screenings=Screenings(),  # type: ignore[arg-type]
            portfolios=Portfolios(),  # type: ignore[arg-type]
        )

        exporter.freeze(
            run_id,
            question="Prove the Agent DTO is independent of final outcomes.",
            include_trading_reports=False,
        )
        encoded.append((root / "runs" / run_id / "context" / "agent-context.json").read_bytes())

    assert encoded[0] == encoded[1]


def test_autoquant_development_inputs_use_exact_historical_membership_not_current_or_holdout(
    tmp_path: Path,
) -> None:
    sessions = tuple(
        item.date()
        for item in xcals.get_calendar("XNYS").sessions_in_range("2018-01-01", "2024-12-30")
    )
    first_holdout = sessions[-252]

    class HistoricalData(Data):
        def __init__(self, *, development_members: set[str]) -> None:
            self.development_members = development_members

        def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
            if kind == "universe_history":
                return membership_frame(
                    {
                        sessions[0]: self.development_members,
                        first_holdout: {"AAPL", "AMD", "COST", "MSFT", "NVDA", "TSLA"},
                    },
                    source="test-history",
                    version="test-v1",
                    checksum="b" * 64,
                )
            frame = super().read_frame(kind, mode)
            if kind == "bars":
                tsla = frame.loc[frame["ticker"].eq("NVDA")].copy()
                tsla["ticker"] = "TSLA"
                return pd.concat([frame, tsla], ignore_index=True)
            return frame

    class CurrentScreening(Screenings):
        def __init__(self, tickers: tuple[str, ...]) -> None:
            self.tickers = tickers

        def latest(self, mode: DataMode) -> dict[str, object]:
            raise AssertionError(
                f"development export must not read current screening: {self.tickers!r}"
            )

    def exported(
        name: str,
        *,
        data: HistoricalData,
        screening: CurrentScreening,
    ) -> dict[str, bytes]:
        root = tmp_path / name
        exporter = NorthstarResearchContextExporter(
            root,
            data=data,  # type: ignore[arg-type]
            research=Research(),  # type: ignore[arg-type]
            screenings=screening,  # type: ignore[arg-type]
            portfolios=Portfolios(),  # type: ignore[arg-type]
        )
        exporter.freeze(
            "quant-run-membership",
            question="Use exact point-in-time development membership.",
            include_trading_reports=False,
        )
        authority = root / "authorities" / "quant-run-membership" / "context"
        return {
            "agent": (
                root / "runs" / "quant-run-membership" / "context" / "agent-context.json"
            ).read_bytes(),
            "dataset": (authority / "dataset-package.json").read_bytes(),
            "request": (authority / "research-request.json").read_bytes(),
            "membership": (authority / "development-membership.json").read_bytes(),
            **{
                f"ohlcv/{path.name}": path.read_bytes()
                for path in sorted((authority / "ohlcv").iterdir())
            },
        }

    historical = HistoricalData(development_members={"AAPL", "AMD", "COST", "MSFT", "NVDA"})
    first = exported(
        "first",
        data=historical,
        screening=CurrentScreening(("AAPL", "AMD", "COST", "MSFT", "NVDA")),
    )
    changed_current = exported(
        "changed-current",
        data=historical,
        screening=CurrentScreening(("AAPL", "AMD", "MSFT", "NVDA", "TSLA")),
    )
    assert first == changed_current
    assert "TSLA" in json.loads(first["membership"])["asset_union"]
    assert b"TSLA" not in first["agent"]

    changed_development = exported(
        "changed-development",
        data=HistoricalData(development_members={"AAPL", "AMD", "COST", "MSFT", "NVDA", "TSLA"}),
        screening=CurrentScreening(("AAPL", "AMD", "COST", "MSFT", "NVDA")),
    )
    assert first != changed_development
    assert "TSLA" in json.loads(changed_development["membership"])["asset_union"]


def test_autoquant_broad_index_history_uses_prior_liquidity_to_build_bounded_membership(
    tmp_path: Path,
) -> None:
    calendar = xcals.get_calendar("XNYS")
    sessions = tuple(item.date() for item in calendar.sessions_in_range("2017-01-03", "2026-04-07"))
    symbols = tuple(f"S{index:03d}" for index in range(90))

    class BroadHistoricalData(Data):
        def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
            if kind == "universe_history":
                return membership_frame(
                    {sessions[0]: set(symbols)},
                    source="test-sp500-history",
                    version="test-v1",
                    checksum="c" * 64,
                )
            if kind == "bars":
                rows = []
                for index, symbol in enumerate(symbols):
                    for offset, session in enumerate(sessions):
                        close = 100.0 + offset * 0.01
                        rows.append(
                            {
                                "session": session,
                                "ticker": symbol,
                                "open": close,
                                "high": close * 1.01,
                                "low": close * 0.99,
                                "close": close,
                                "adjusted_close": close,
                                "volume": float(100 - index) * 10_000.0,
                            }
                        )
                return pd.DataFrame(rows)
            if kind == "market":
                return pd.DataFrame(
                    {
                        "session": sessions,
                        "series": "SPY",
                        "value": [100.0 + offset * 0.01 for offset in range(len(sessions))],
                    }
                )
            return super().read_frame(kind, mode)

    root = tmp_path / "broad"
    exporter = NorthstarResearchContextExporter(
        root,
        data=BroadHistoricalData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    exporter.freeze(
        "quant-run-broad-history",
        question="Build a bounded point-in-time liquid research universe.",
        include_trading_reports=False,
    )

    manifest = json.loads(
        (
            root
            / "authorities"
            / "quant-run-broad-history"
            / "context"
            / "development-membership.json"
        ).read_text()
    )
    assert len(manifest["membership"]) == len(sessions) - 63
    assert manifest["membership"][0]["session"] == sessions[63].isoformat()
    assert {len(item["symbols"]) for item in manifest["membership"]} == {60}
    assert manifest["asset_union"] == list(symbols[:60])
    assert manifest["selection"] == {
        "method": "trailing_median_dollar_volume",
        "target_size": 60,
        "lookback_sessions": 63,
        "minimum_observation_ratio": 0.8,
        "minimum_member_coverage": 0.75,
        "information_lag_sessions": 1,
    }
    context = json.loads(
        (root / "authorities" / "quant-run-broad-history" / "context" / "manifest.json").read_text()
    )
    partitions = context["market_data"]["partitions"]
    partition_axis = [
        *partitions["warmup_sessions"],
        *partitions["development_sessions"],
        *partitions["factor_holdout_sessions"],
        *partitions["factor_to_strategy_embargo_sessions"],
        *partitions["strategy_holdout_sessions"],
    ]
    membership_axis = [item["session"] for item in manifest["membership"]]
    assert context["market_data"]["expected_sessions"] == membership_axis
    assert partition_axis == membership_axis


def test_trading_report_signature_mismatch_fails_instead_of_silent_omission(
    tmp_path: Path,
) -> None:
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
        trading_reports=lambda: [],
    )

    with pytest.raises(TypeError):
        exporter.freeze(
            "quant-run-bad-trading-binding",
            question="Fail a mismatched TradingAgents binding safely.",
            include_trading_reports=True,
        )


def test_context_export_rejects_sparse_investable_benchmark_without_renormalizing(
    tmp_path: Path,
) -> None:
    missing_session = bars().loc[lambda frame: frame["ticker"].eq("AAPL"), "session"].iloc[200]

    class SparseData(Data):
        def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
            frame = super().read_frame(kind, mode)
            if kind == "bars":
                frame = frame.loc[
                    ~(frame["ticker"].eq("AAPL") & frame["session"].eq(missing_session))
                ]
            return frame

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=SparseData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    with pytest.raises(
        ValueError,
        match="LIVE investable equal-weight evidence is incomplete",
    ):
        exporter.freeze(
            "quant-run-sparse",
            question="Preserve canonical sessions.",
            include_trading_reports=False,
        )

    assert not (tmp_path / "authorities" / "quant-run-sparse" / "context").exists()


def test_context_export_freezes_exact_news_evidence_without_content(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    completed = datetime(2023, 8, 1, 20, 15, tzinfo=UTC)
    published = completed - timedelta(hours=2)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-news",
                mode="live",
                question="Use frozen news.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="freeze_context",
                completed_rounds=0,
                context_id=None,
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=published,
                updated_at=published,
            )
        )
        session.add(
            NewsUniverseSnapshotORM(
                id="universe-news",
                screening_id=None,
                market_snapshot_id=None,
                mode="live",
                source_state="latest_screening",
                symbol_count=1,
                created_at=published,
            )
        )
        session.add(
            NewsUniverseSymbolORM(
                universe_id="universe-news",
                ticker="AAPL",
                name="Apple",
                sector="Technology",
                cik=None,
                rank=1,
                is_top30=True,
                is_holding=False,
            )
        )
        session.flush()
        session.add(
            NewsIngestionRunORM(
                id="news-run-1",
                generic_run_id=None,
                phase="fixed",
                mode="live",
                slot="close",
                scheduled_for=completed - timedelta(hours=1),
                started_at=completed - timedelta(minutes=3),
                completed_at=completed,
                status="succeeded",
                universe_id="universe-news",
                requested_providers_json=["alpaca"],
                source_count=1,
                event_count=1,
                symbol_count=1,
                unmatched_count=0,
                report_id=None,
                error_summary_json=None,
            )
        )
        session.add(
            NewsProviderRunItemORM(
                run_id="news-run-1",
                provider="alpaca",
                status="succeeded",
                requests_used=1,
                items_received=1,
                items_added=1,
                symbols_polled=1,
                symbols_pending=0,
                cursor_before=None,
                cursor_after=None,
                last_success_at=completed,
                retry_after=None,
                error_json=None,
            )
        )
        session.add(
            NewsSourceItemORM(
                id="source-news-1",
                provider="alpaca",
                provider_item_id="provider-news-1",
                idempotency_key="news-1",
                source_name="Wire",
                canonical_url="https://example.test/news-1",
                title="must not be frozen",
                excerpt="must not be frozen",
                published_at=published,
                event_at=None,
                fetched_at=published,
                content_hash="a" * 64,
                is_official=False,
                metadata_json={"raw": "must not be frozen"},
            )
        )
        session.flush()
        session.add(
            NewsEventORM(
                id="event-news-1",
                cluster_id="cluster-news-1",
                version=1,
                title="must not be frozen",
                summary="must not be frozen",
                event_type="other",
                importance="normal",
                importance_score=60,
                importance_reasons_json=[],
                official=False,
                conflicting_sources=False,
                low_confidence=False,
                published_at=published,
                event_at=None,
                first_seen_at=published,
                last_seen_at=published,
                created_at=published,
            )
        )
        session.flush()
        session.add(NewsEventSourceORM(event_id="event-news-1", source_item_id="source-news-1"))
        session.add(
            NewsEventSymbolORM(
                event_id="event-news-1",
                ticker="AAPL",
                confidence=1.0,
                match_basis="ticker",
                is_holding=False,
                is_top30=True,
            )
        )
        session.add(
            NewsAiAnalysisORM(
                id="analysis-news-1",
                event_id="event-news-1",
                event_version=1,
                prompt_version="news-v1",
                model="test-model",
                state="succeeded",
                analysis_json={
                    "summary_zh": "must not be frozen",
                    "impact_direction": "positive",
                },
                safe_error_json=None,
                created_at=published + timedelta(minutes=5),
            )
        )
        session.add(
            NewsAiAnalysisORM(
                id="analysis-news-2",
                event_id="event-news-1",
                event_version=1,
                prompt_version="news-v2",
                model="test-model-2",
                state="succeeded",
                analysis_json={"impact_direction": "negative"},
                safe_error_json=None,
                created_at=published + timedelta(minutes=6),
            )
        )

    exporter = NorthstarResearchContextExporter(
        tmp_path / "quant-research",
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
        database=database,
    )
    artifact = exporter.freeze(
        "quant-run-news",
        question="Use frozen news.",
        include_trading_reports=False,
    )

    context_root = tmp_path / "quant-research" / "authorities" / "quant-run-news" / "context"
    evidence = json.loads((context_root / "news-evidence.json").read_text())
    record = next(
        item for item in artifact.manifest["files"] if item["path"] == "news-evidence.json"
    )
    assert record["rows"] == 2
    assert evidence["events"] == [
        {
            "analysis_created_at": (published + timedelta(minutes=6)).isoformat(),
            "analysis_id": "analysis-news-2",
            "cluster_id": "cluster-news-1",
            "event_id": "event-news-1",
            "event_version": 1,
            "impact_direction": "negative",
            "published_at": published.isoformat(),
            "sources": [{"provider": "alpaca", "source_id": "source-news-1"}],
            "ticker": "AAPL",
        }
    ]
    assert evidence["provider_runs"][0]["completed_at"] == completed.isoformat()
    assert evidence["provider_runs"][0]["run_id"] == "news-run-1"
    assert evidence["provider_runs"][0]["universe_tickers"] == ["AAPL"]
    assert evidence["provider_runs"][0]["universe_symbol_count"] == 1
    assert evidence["provider_runs"][0]["exact_universe_coverage"] is True
    assert "must not be frozen" not in json.dumps(evidence)


def test_context_export_pins_all_snapshot_reads_under_live_refresh_lock(tmp_path: Path) -> None:
    class SwitchingData(Data):
        def __init__(self) -> None:
            self.active_id = "snapshot-a"
            self.locked = False
            self.exact_reads: list[tuple[str, str]] = []

        @contextmanager
        def live_refresh_lock(self):  # type: ignore[no-untyped-def]
            self.locked = True
            yield
            self.locked = False

        def active_snapshot(self, mode: DataMode) -> SnapshotRef:
            assert self.locked
            selected = self.active_id
            self.active_id = "snapshot-b"
            return SnapshotRef(selected, mode, date(2024, 12, 30), DataState.FRESH)

        def manifest_for_snapshot(self, snapshot_id: str, mode: DataMode) -> dict[str, object]:
            assert self.locked
            self.exact_reads.append(("manifest", snapshot_id))
            return {
                "snapshot_id": snapshot_id,
                "checksum": "snapshot-a-checksum",
                "metadata": {"provider": "northstar-live-cascade"},
            }

        def read_frame_for_snapshot(
            self, kind: str, snapshot_id: str, mode: DataMode
        ) -> pd.DataFrame:
            assert self.locked
            self.exact_reads.append((kind, snapshot_id))
            frame = super().read_frame(kind, mode)
            if kind == "bars":
                ciks = {
                    ticker: index
                    for index, ticker in enumerate(sorted(frame["ticker"].unique()), start=1)
                }
                return frame.assign(cik=frame["ticker"].map(ciks).astype("Int64"))
            return frame

    data = SwitchingData()

    class SwitchingResearch(Research):
        def strategy_evidence(self, mode: DataMode) -> dict[str, object]:
            return {**super().strategy_evidence(mode), "snapshot_id": "snapshot-a"}

    class SwitchingScreenings(Screenings):
        def latest(self, mode: DataMode) -> dict[str, object]:
            return {**super().latest(mode), "snapshot_id": "snapshot-a"}

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=data,  # type: ignore[arg-type]
        research=SwitchingResearch(),  # type: ignore[arg-type]
        screenings=SwitchingScreenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    artifact = exporter.freeze("quant-run-pinned", question="Pin A.", include_trading_reports=False)

    assert artifact.manifest["snapshot_id"] == "snapshot-a"
    assert data.exact_reads == [
        ("manifest", "snapshot-a"),
        ("bars", "snapshot-a"),
        ("market", "snapshot-a"),
        ("universe_history", "snapshot-a"),
    ]


def test_context_export_fails_closed_when_common_history_is_insufficient(tmp_path: Path) -> None:
    class ShortData(Data):
        def read_frame(self, kind: str, mode: DataMode) -> pd.DataFrame:
            frame = super().read_frame(kind, mode)
            return (
                frame.groupby("ticker", sort=False).head(100) if kind == "bars" else frame.head(100)
            )

    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=ShortData(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )

    try:
        exporter.freeze(
            "quant-run-short",
            question="Find a robust complementary factor.",
            include_trading_reports=False,
        )
    except ValueError as error:
        assert str(error) == (
            "LIVE research history requires 2076 sessions for warm-up and independent "
            "factor and strategy holdouts"
        )
    else:
        raise AssertionError("insufficient LIVE history must fail closed")


@dataclass
class Completed:
    stdout: str
    stderr: str = ""
    returncode: int = 0


def materialize_fixed_ohlcv_study(project: Path) -> None:
    """Write the pinned study manifest required by a complete workspace."""
    study = project / "studies" / "ohlcv-factor-quality"
    study.mkdir(parents=True, exist_ok=True)
    (study / "study.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "ohlcv-factor-quality",
                "judge": {
                    "kind": "python",
                    "entrypoint": "judges/ohlcv_factor.py",
                    "timeout_seconds": 180,
                },
            }
        )
    )


def materialize_autoquant_initialization(command: list[str]) -> bool:
    """Model the pinned CLI's durable workspace side effects in harness tests."""
    operation = command[3]
    if operation not in {"workspace", "project"}:
        return False
    target = Path(command[5])
    if operation == "workspace":
        target.mkdir(parents=True, exist_ok=True)
        (target / "projects").mkdir(exist_ok=True)
        (target / "autoquant-workspace.json").write_text(
            json.dumps({"schemaVersion": 1, "projectsDirectory": "projects"})
        )
    else:
        project = target / "projects" / "northstar"
        project.mkdir(parents=True, exist_ok=True)
        (project / "autoquant.json").write_text(json.dumps({"schemaVersion": 1, "id": "northstar"}))
        (project / "intake.json").write_text(
            json.dumps({"schemaVersion": 1, "projectId": "northstar"})
        )
        materialize_fixed_ohlcv_study(project)
    return True


def test_autoquant_harness_uses_same_interpreter_and_parses_fixed_judge_evidence(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    vendor_root = project_root / "third_party" / "autoquant-v2"
    vendor_root.mkdir(parents=True)
    (vendor_root / "autoquant").mkdir()
    context_root = tmp_path / "quant" / "runs" / "quant-run-1" / "context"
    context_root.mkdir(parents=True)
    for name in ("research-request.json", "dataset-package.json"):
        (context_root / name).write_text("{}\n")
    calls: list[dict[str, object]] = []

    def runner(command, **kwargs):  # type: ignore[no-untyped-def]
        calls.append({"command": command, **kwargs})
        if materialize_autoquant_initialization(command):
            return Completed(json.dumps({"data": {"id": "ok"}}))
        if "session" in command and "start" in command:
            return Completed(json.dumps({"data": {"session": {"id": "session-1"}}}))
        if "research" in command and "run" in command:
            session_root = (
                context_root.parent
                / "autoquant-workspace"
                / "projects"
                / "northstar"
                / "sessions"
                / "session-1"
                / "campaigns"
                / "campaign-1"
                / "turns"
                / "turn-0001"
            )
            session_root.mkdir(parents=True)
            (session_root / "response.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "action": "propose",
                        "strategy": "volatility-normalized momentum",
                        "hypothesis": "Normalize momentum by realized volatility.",
                        "expected_effect": "Reduce drawdown concentration.",
                    }
                )
            )
            (session_root / "result.json").write_text(
                json.dumps({"experimentId": "exp-0001", "verdict": "KEEP"})
            )
            return Completed(
                json.dumps(
                    {
                        "data": {
                            "result": {
                                "id": "campaign-1",
                                "status": "stopped",
                                "reason": "Scientific stop",
                                "turnsCompleted": 1,
                                "experiments": ["exp-0001"],
                                "verdicts": {"KEEP": 1, "REVERT": 0, "CRASH": 0},
                            }
                        }
                    }
                )
            )
        return Completed(json.dumps({"data": {"id": "ok"}}))

    harness = AutoQuantHarness(
        project_root,
        tmp_path / "quant",
        python_executable=Path("/same/python3.12"),
        runner=runner,
        child_environment=lambda: {
            "PATH": "/usr/bin",
            "OPENAI_COMPATIBLE_API_KEY": "not-logged",
            "TRADINGAGENTS_LLM_PROVIDER": "openai",
            "TRADINGAGENTS_QUICK_THINK_LLM": "model-1",
            "TRADINGAGENTS_LLM_BACKEND_URL": "https://llm.example/v1",
        },
    )
    context = SimpleNamespace(
        id="context-1",
        checksum="a" * 64,
        relative_path="runs/quant-run-1/context/manifest.json",
        manifest={"mode": "live", "snapshot_id": "live-1"},
    )

    result = harness.run(
        context,  # type: ignore[arg-type]
        question="Find one factor.",
        max_rounds=8,
        run_id="quant-run-1",
    )

    assert result.campaign_id == "campaign-1"
    assert result.rounds_completed == 1
    assert result.trials[0]["verdict"] == "KEEP"
    assert result.trials[0]["hypothesis"] == "Normalize momentum by realized volatility."
    assert all(call["command"][0] == "/same/python3.12" for call in calls)  # type: ignore[index]
    assert all(call["shell"] is False for call in calls)
    assert all("not-logged" not in str(call["command"]) for call in calls)
    intake = next(
        call["command"]
        for call in calls
        if "project" in call["command"] and "intake" in call["command"]
    )
    assert intake[intake.index("--template") + 1] == "ohlcv-factor-lab"


def test_autoquant_harness_roundtrips_exact_durable_proposal_from_legacy_envelope(
    tmp_path: Path,
) -> None:
    from tests.application.test_autoquant_model_researcher import model_proposal

    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    runtime_root = tmp_path / "quant"
    authority_root = runtime_root / "authorities" / "quant-run-1" / "context"
    agent_root = runtime_root / "runs" / "quant-run-1" / "context"
    authority_root.mkdir(parents=True)
    agent_root.mkdir(parents=True)
    for name in ("research-request.json", "dataset-package.json"):
        (authority_root / name).write_text("{}\n")
    (agent_root / "agent-context.json").write_text("{}\n")
    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Persist exact proposal.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    ledger = AgentTrialLedger(database, clock=lambda: now)
    exact = model_proposal()
    from us_stock_quant.domain.signals import canonical_checksum

    calls: list[list[str]] = []

    def runner(command, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(command)
        if materialize_autoquant_initialization(command):
            return Completed(json.dumps({"data": {"id": "ok"}}))
        if "session" in command and "start" in command:
            return Completed(json.dumps({"data": {"session": {"id": "session-1"}}}))
        if "research" in command and "run" in command:
            attempt = ledger.reserve("quant-run-1", "context-1", 1)
            ledger.record_proposal(attempt.id, exact)
            turn_root = (
                authority_root.parent
                / "autoquant-workspace"
                / "projects"
                / "northstar"
                / "sessions"
                / "session-1"
                / "campaigns"
                / "campaign-1"
                / "turns"
                / "turn-0001"
            )
            turn_root.mkdir(parents=True)
            (turn_root / "response.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "action": "propose",
                        "strategy": canonical_checksum(exact),
                        "hypothesis": exact["conclusion"],
                        "expected_effect": (
                            "Evaluate the validated AST on development-only evidence."
                        ),
                    }
                )
            )
            (turn_root / "result.json").write_text(
                json.dumps({"experimentId": "exp-0001", "verdict": "KEEP"})
            )
            return Completed(
                json.dumps(
                    {
                        "data": {
                            "result": {
                                "id": "campaign-1",
                                "status": "stopped",
                                "reason": "Exact durable candidate ready",
                                "turnsCompleted": 1,
                                "experiments": ["exp-0001"],
                                "verdicts": {"KEEP": 1, "REVERT": 0, "CRASH": 0},
                            }
                        }
                    }
                )
            )
        return Completed(json.dumps({"data": {"id": "ok"}}))

    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        python_executable=Path("/same/python3.12"),
        runner=runner,
        trial_ledger=ledger,
        database_path=database_path,
    )
    try:
        result = harness.run(
            SimpleNamespace(
                id="context-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest={"mode": "live"},
                agent_relative_path="runs/quant-run-1/context/agent-context.json",
            ),
            question="Persist exact proposal.",
            max_rounds=3,
            run_id="quant-run-1",
        )
        assert result.trials[0]["proposal"] == exact
        research_call = next(call for call in calls if "research" in call and "run" in call)
        agent_command = research_call[research_call.index("--agent-command") + 1]
        assert f"--database-path {database_path}" in agent_command
        assert "--run-id quant-run-1" in agent_command
        assert "--context-id context-1" in agent_command
        assert str(agent_root) in agent_command
        assert str(authority_root) not in agent_command
    finally:
        database.engine.dispose()


def test_autoquant_restart_uses_absolute_round_offset_and_replays_completed_prefix(
    tmp_path: Path,
) -> None:
    from tests.application.test_autoquant_model_researcher import model_proposal
    from us_stock_quant.domain.signals import canonical_checksum

    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    runtime_root = tmp_path / "quant"
    authority_root = runtime_root / "authorities" / "quant-run-1" / "context"
    agent_root = runtime_root / "runs" / "quant-run-1" / "context"
    authority_root.mkdir(parents=True)
    agent_root.mkdir(parents=True)
    for name in ("research-request.json", "dataset-package.json"):
        (authority_root / name).write_text("{}\n")
    (agent_root / "agent-context.json").write_text("{}\n")
    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Resume from absolute round two.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    ledger = AgentTrialLedger(database, clock=lambda: now)
    exact = model_proposal()
    first = ledger.reserve("quant-run-1", "context-1", 1)
    ledger.record_proposal(first.id, exact)
    ledger.complete(first.id, verdict="REVERT")
    calls: list[list[str]] = []

    def runner(command, **_kwargs):  # type: ignore[no-untyped-def]
        calls.append(command)
        if materialize_autoquant_initialization(command):
            return Completed(json.dumps({"data": {"id": "ok"}}))
        if "session" in command and "start" in command:
            return Completed(json.dumps({"data": {"session": {"id": "session-2"}}}))
        if "research" in command and "run" in command:
            assert command[command.index("--max-turns") + 1] == "2"
            agent_command = command[command.index("--agent-command") + 1]
            assert "--round-offset 1" in agent_command
            second = ledger.reserve("quant-run-1", "context-1", 2)
            ledger.record_proposal(second.id, exact)
            turn_root = (
                authority_root.parent
                / "autoquant-workspace"
                / "continuations"
                / "round-0002"
                / "projects"
                / "northstar"
                / "sessions"
                / "session-2"
                / "campaigns"
                / "campaign-2"
                / "turns"
                / "turn-0001"
            )
            turn_root.mkdir(parents=True)
            (turn_root / "response.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "action": "propose",
                        "strategy": canonical_checksum(exact),
                        "hypothesis": exact["conclusion"],
                        "expected_effect": (
                            "Evaluate the validated AST on development-only evidence."
                        ),
                    }
                )
            )
            (turn_root / "result.json").write_text(
                json.dumps({"experimentId": "exp-0002", "verdict": "KEEP"})
            )
            return Completed(
                json.dumps(
                    {
                        "data": {
                            "result": {
                                "id": "campaign-2",
                                "status": "stopped",
                                "reason": "Exact continuation completed",
                                "turnsCompleted": 1,
                                "experiments": ["exp-0002"],
                                "verdicts": {"KEEP": 1, "REVERT": 0, "CRASH": 0},
                            }
                        }
                    }
                )
            )
        return Completed(json.dumps({"data": {"id": "ok"}}))

    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        python_executable=Path("/same/python3.12"),
        runner=runner,
        trial_ledger=ledger,
        database_path=database_path,
    )
    try:
        result = harness.run(
            SimpleNamespace(
                id="context-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest={"mode": "live"},
                agent_relative_path="runs/quant-run-1/context/agent-context.json",
            ),
            question="Resume from absolute round two.",
            max_rounds=3,
            run_id="quant-run-1",
        )
        assert result.rounds_completed == 2
        assert [item["round"] for item in result.trials] == [1, 2]
        assert [item["verdict"] for item in result.trials] == ["REVERT", "KEEP"]
        assert result.verdicts == {"KEEP": 1, "REVERT": 1, "CRASH": 0}
        assert len([call for call in calls if "research" in call and "run" in call]) == 1
    finally:
        database.engine.dispose()


def test_autoquant_continuation_boundary_allows_retry_of_same_open_absolute_round(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    runtime_root = tmp_path / "quant"
    authority_root = runtime_root / "authorities" / "quant-run-1" / "context"
    authority_root.mkdir(parents=True)
    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Resume the same open round.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    ledger = AgentTrialLedger(database, clock=lambda: now)
    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        trial_ledger=ledger,
        database_path=database_path,
    )
    first_workspace = authority_root.parent / "autoquant-workspace"
    first_turn = (
        first_workspace
        / "projects"
        / "northstar"
        / "sessions"
        / "session-1"
        / "campaigns"
        / "campaign-1"
        / "turns"
        / "turn-0001"
    )
    first_turn.mkdir(parents=True)
    harness._write_continuation_boundary(
        authority_root,
        workspace=first_workspace,
        run_id="quant-run-1",
        context_id="context-1",
        session_id="session-1",
        round_offset=0,
    )

    try:
        # A crash before result.json is an incomplete segment, not corrupt evidence.
        harness._recover_continuation_results(
            authority_root,
            run_id="quant-run-1",
            context_id="context-1",
        )
        harness._write_continuation_boundary(
            authority_root,
            workspace=authority_root.parent
            / "autoquant-workspace"
            / "continuations"
            / "round-0001"
            / "segment-0002",
            run_id="quant-run-1",
            context_id="context-1",
            session_id="session-2",
            round_offset=0,
        )
        assert len(list((authority_root.parent / "runtime-continuations").glob("*.json"))) == 2
    finally:
        database.engine.dispose()


def test_autoquant_persists_db_continuation_before_any_workspace_side_effect(
    tmp_path: Path,
) -> None:
    class InjectedCrash(RuntimeError):
        pass

    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    runtime_root = tmp_path / "quant"
    authority_root = runtime_root / "authorities" / "quant-run-1" / "context"
    agent_root = runtime_root / "runs" / "quant-run-1" / "context"
    authority_root.mkdir(parents=True)
    agent_root.mkdir(parents=True)
    for name in ("research-request.json", "dataset-package.json"):
        (authority_root / name).write_text("{}\n")
    (agent_root / "agent-context.json").write_text("{}\n")
    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Crash before workspace initialization.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )

    def runner(command, **_kwargs):  # type: ignore[no-untyped-def]
        assert command[3:5] == ["workspace", "init"]
        with database.engine.connect() as connection:
            boundary = connection.execute(
                text(
                    "SELECT run_id,context_snapshot_id,round_offset,generation,workspace_relative "
                    "FROM autoquant_continuations"
                )
            ).one()
        assert tuple(boundary) == (
            "quant-run-1",
            "context-1",
            0,
            1,
            "autoquant-workspace",
        )
        raise InjectedCrash

    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        runner=runner,
        trial_ledger=AgentTrialLedger(database, clock=lambda: now),
        database_path=database_path,
    )
    try:
        with pytest.raises(InjectedCrash):
            harness.run(
                SimpleNamespace(
                    id="context-1",
                    checksum="a" * 64,
                    relative_path="authorities/quant-run-1/context/manifest.json",
                    manifest={"mode": "live"},
                    agent_relative_path="runs/quant-run-1/context/agent-context.json",
                ),
                question="Crash before workspace initialization.",
                max_rounds=3,
                run_id="quant-run-1",
            )
    finally:
        database.engine.dispose()


@pytest.mark.parametrize("crash_after", ["workspace", "intake", "session"])
def test_autoquant_restart_resumes_exact_db_boundary_without_reinitializing_nonempty_workspace(
    tmp_path: Path,
    crash_after: str,
) -> None:
    class InjectedCrash(RuntimeError):
        pass

    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    runtime_root = tmp_path / "quant"
    authority_root = runtime_root / "authorities" / "quant-run-1" / "context"
    agent_root = runtime_root / "runs" / "quant-run-1" / "context"
    authority_root.mkdir(parents=True)
    agent_root.mkdir(parents=True)
    for name in ("research-request.json", "dataset-package.json"):
        (authority_root / name).write_text("{}\n")
    (agent_root / "agent-context.json").write_text("{}\n")
    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Resume exact AutoQuant initialization boundary.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    workspace = authority_root.parent / "autoquant-workspace"
    crashed = False
    retry_calls: list[str] = []

    def runner(command, **_kwargs):  # type: ignore[no-untyped-def]
        nonlocal crashed
        operation = command[3]
        action = command[4]
        stage = operation if operation != "project" else action
        if crashed:
            retry_calls.append(stage)
        target = Path(command[5]) if operation in {"workspace", "project", "session"} else workspace
        if operation == "workspace":
            target.mkdir(parents=True, exist_ok=True)
            (target / "projects").mkdir(exist_ok=True)
            (target / "autoquant-workspace.json").write_text(
                json.dumps({"schemaVersion": 1, "projectsDirectory": "projects"})
            )
        elif operation == "project":
            project = target / "projects" / "northstar"
            (project / "sessions").mkdir(parents=True, exist_ok=True)
            (project / "autoquant.json").write_text(
                json.dumps({"schemaVersion": 1, "id": "northstar"})
            )
            (project / "intake.json").write_text(
                json.dumps({"schemaVersion": 1, "projectId": "northstar"})
            )
            materialize_fixed_ohlcv_study(project)
        elif operation == "session":
            session_root = target / "projects" / "northstar" / "sessions" / "session-1"
            session_root.mkdir(parents=True, exist_ok=True)
            (session_root / "session.json").write_text(
                json.dumps({"schemaVersion": 1, "id": "session-1"})
            )
        if not crashed and stage == crash_after:
            crashed = True
            raise InjectedCrash
        if operation == "session":
            return Completed(json.dumps({"data": {"session": {"id": "session-1"}}}))
        if operation == "research":
            return Completed(
                json.dumps(
                    {
                        "data": {
                            "result": {
                                "id": "campaign-recovered",
                                "status": "stopped",
                                "reason": "Recovered exact session",
                                "turnsCompleted": 0,
                                "experiments": [],
                                "verdicts": {"KEEP": 0, "REVERT": 0, "CRASH": 0},
                            }
                        }
                    }
                )
            )
        return Completed(json.dumps({"data": {"id": "ok"}}))

    ledger = AgentTrialLedger(database, clock=lambda: now)
    context = SimpleNamespace(
        id="context-1",
        checksum="a" * 64,
        relative_path="authorities/quant-run-1/context/manifest.json",
        manifest={"mode": "live"},
        agent_relative_path="runs/quant-run-1/context/agent-context.json",
    )
    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        runner=runner,
        trial_ledger=ledger,
        database_path=database_path,
    )
    try:
        with pytest.raises(InjectedCrash):
            harness.run(
                context,
                question="Resume exact AutoQuant initialization boundary.",
                max_rounds=3,
                run_id="quant-run-1",
            )
        with database.engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT COUNT(*) FROM autoquant_continuations")
                ).scalar_one()
                == 1
            )
        cache_files = list((authority_root.parent / "runtime-continuations").glob("*.json"))
        assert len(cache_files) == 1
        cache_files[0].write_bytes(b"{")

        result = harness.run(
            context,
            question="Resume exact AutoQuant initialization boundary.",
            max_rounds=3,
            run_id="quant-run-1",
        )

        assert result.rounds_completed == 0
        if crash_after in {"workspace", "intake"}:
            assert retry_calls[:2] == ["workspace", "intake"]
        else:
            assert retry_calls[0] == "research"
        assert retry_calls[-1] == "research"
        rebuilt_cache = json.loads(cache_files[0].read_text())
        assert rebuilt_cache["schema_version"] == 2
        assert rebuilt_cache["session_id"] == "session-1"
    finally:
        database.engine.dispose()


@pytest.mark.parametrize("crash_point", ["mkdir", "projects", "manifest"])
def test_workspace_initialization_crash_never_publishes_partial_canonical_tree(
    tmp_path: Path,
    crash_point: str,
) -> None:
    class InjectedCrash(RuntimeError):
        pass

    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    runtime_root = tmp_path / "quant"
    authority_root = runtime_root / "authorities" / "quant-run-1" / "context"
    agent_root = runtime_root / "runs" / "quant-run-1" / "context"
    authority_root.mkdir(parents=True)
    agent_root.mkdir(parents=True)
    for name in ("research-request.json", "dataset-package.json"):
        (authority_root / name).write_text("{}\n")
    (agent_root / "agent-context.json").write_text("{}\n")
    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Publish only a complete AutoQuant workspace.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    canonical = authority_root.parent / "autoquant-workspace"
    crashed = False
    init_targets: list[Path] = []

    def complete_workspace(target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        (target / "projects").mkdir(exist_ok=True)
        (target / "autoquant-workspace.json").write_text(
            json.dumps({"schemaVersion": 1, "projectsDirectory": "projects"})
        )

    def runner(command, **_kwargs):  # type: ignore[no-untyped-def]
        nonlocal crashed
        operation = command[3]
        if operation == "workspace":
            target = Path(command[5])
            init_targets.append(target)
            if not crashed:
                crashed = True
                target.mkdir(parents=True)
                if crash_point in {"projects", "manifest"}:
                    (target / "projects").mkdir()
                if crash_point == "manifest":
                    (target / "autoquant-workspace.json").write_text("{}")
                raise InjectedCrash
            assert not target.exists(), "owned partial staging must be removed before rebuild"
            complete_workspace(target)
        elif operation == "project":
            target = Path(command[5])
            project = target / "projects" / "northstar"
            (project / "sessions").mkdir(parents=True)
            (project / "autoquant.json").write_text(
                json.dumps({"schemaVersion": 1, "id": "northstar"})
            )
            (project / "intake.json").write_text(
                json.dumps({"schemaVersion": 1, "projectId": "northstar"})
            )
            materialize_fixed_ohlcv_study(project)
        elif operation == "session":
            target = Path(command[5])
            session_root = target / "projects" / "northstar" / "sessions" / "session-1"
            session_root.mkdir(parents=True)
            (session_root / "session.json").write_text(
                json.dumps({"schemaVersion": 1, "id": "session-1"})
            )
            return Completed(json.dumps({"data": {"session": {"id": "session-1"}}}))
        elif operation == "research":
            return Completed(
                json.dumps(
                    {
                        "data": {
                            "result": {
                                "id": "campaign-recovered",
                                "status": "stopped",
                                "reason": "Recovered staged workspace",
                                "turnsCompleted": 0,
                                "experiments": [],
                                "verdicts": {"KEEP": 0, "REVERT": 0, "CRASH": 0},
                            }
                        }
                    }
                )
            )
        return Completed(json.dumps({"data": {"id": "ok"}}))

    ledger = AgentTrialLedger(database, clock=lambda: now)
    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        runner=runner,
        trial_ledger=ledger,
        database_path=database_path,
    )
    context = SimpleNamespace(
        id="context-1",
        checksum="a" * 64,
        relative_path="authorities/quant-run-1/context/manifest.json",
        manifest={"mode": "live"},
        agent_relative_path="runs/quant-run-1/context/agent-context.json",
    )
    try:
        with pytest.raises(InjectedCrash):
            harness.run(
                context,
                question="Publish only a complete AutoQuant workspace.",
                max_rounds=3,
                run_id="quant-run-1",
            )
        assert not canonical.exists()
        assert len(init_targets) == 1 and init_targets[0] != canonical

        result = harness.run(
            context,
            question="Publish only a complete AutoQuant workspace.",
            max_rounds=3,
            run_id="quant-run-1",
        )

        assert result.rounds_completed == 0
        assert canonical.is_dir()
        assert not init_targets[-1].exists()
        with database.engine.connect() as connection:
            publication = connection.execute(
                text(
                    "SELECT continuation_id,canonical_relative,staging_relative "
                    "FROM autoquant_workspace_publications"
                )
            ).one()
            assert publication.canonical_relative == "autoquant-workspace"
            assert publication.staging_relative != publication.canonical_relative
    finally:
        database.engine.dispose()


def test_autoquant_replay_counts_failed_terminal_round_without_calling_model(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    runtime_root = tmp_path / "quant"
    authority_root = runtime_root / "authorities" / "quant-run-1" / "context"
    agent_root = runtime_root / "runs" / "quant-run-1" / "context"
    authority_root.mkdir(parents=True)
    agent_root.mkdir(parents=True)
    for name in ("research-request.json", "dataset-package.json"):
        (authority_root / name).write_text("{}\n")
    (agent_root / "agent-context.json").write_text("{}\n")
    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Replay one failed terminal round.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    ledger = AgentTrialLedger(database, clock=lambda: now)
    attempt = ledger.reserve("quant-run-1", "context-1", 1)
    ledger.fail(attempt.id, code="agent_response_invalid")

    def forbidden_runner(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("a terminal failed round must not call AutoQuant or the model again")

    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        runner=forbidden_runner,
        trial_ledger=ledger,
        database_path=database_path,
    )
    try:
        result = harness.run(
            SimpleNamespace(
                id="context-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest={"mode": "live"},
                agent_relative_path="runs/quant-run-1/context/agent-context.json",
            ),
            question="Replay one failed terminal round.",
            max_rounds=1,
            run_id="quant-run-1",
        )

        assert result.rounds_completed == 1
        assert len(result.trials) == 1
        assert result.trials[0] == {
            "round": 1,
            "verdict": "FAILED",
            "experiment_id": f"persisted-{attempt.id[:32]}",
            "attempt_id": attempt.id,
            "safe_error_code": "agent_response_invalid",
        }
    finally:
        database.engine.dispose()


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "corrupt"])
def test_continuation_recovery_validates_hostile_result_tree_before_ledger_mutation(
    tmp_path: Path,
    attack: str,
) -> None:
    from tests.application.test_autoquant_model_researcher import model_proposal

    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    runtime_root = tmp_path / "quant"
    authority_root = runtime_root / "authorities" / "quant-run-1" / "context"
    authority_root.mkdir(parents=True)
    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Reject hostile continuation evidence before consuming it.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    ledger = AgentTrialLedger(database, clock=lambda: now)
    boundary = ledger.prepare_continuation("quant-run-1", "context-1", 0, "autoquant-workspace")
    ledger.bind_continuation_session(boundary.id, "session-1")
    exact = model_proposal()
    attempt = ledger.reserve("quant-run-1", "context-1", 1)
    proposal = ledger.record_proposal(attempt.id, exact)
    turn = (
        authority_root.parent
        / "autoquant-workspace"
        / "projects"
        / "northstar"
        / "sessions"
        / "session-1"
        / "campaigns"
        / "campaign-1"
        / "turns"
        / "turn-0001"
    )
    turn.mkdir(parents=True)
    workspace = authority_root.parent / "autoquant-workspace"
    (workspace / "autoquant-workspace.json").write_text(
        json.dumps({"schemaVersion": 1, "projectsDirectory": "projects"})
    )
    project = workspace / "projects" / "northstar"
    (project / "autoquant.json").write_text(json.dumps({"schemaVersion": 1, "id": "northstar"}))
    (project / "intake.json").write_text(json.dumps({"schemaVersion": 1}))
    materialize_fixed_ohlcv_study(project)
    (project / "sessions" / "session-1" / "session.json").write_text(
        json.dumps({"schemaVersion": 1, "id": "session-1"})
    )
    (turn / "response.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "action": "propose",
                "strategy": proposal.proposal_checksum,
                "hypothesis": exact["conclusion"],
                "expected_effect": "Evaluate the validated AST on development-only evidence.",
            }
        )
    )
    valid_result = json.dumps({"experimentId": "exp-1", "verdict": "KEEP"})
    result_path = turn / "result.json"
    if attack == "symlink":
        outside = tmp_path / "outside-result.json"
        outside.write_text(valid_result)
        result_path.symlink_to(outside)
    elif attack == "hardlink":
        outside = tmp_path / "outside-result.json"
        outside.write_text(valid_result)
        os.link(outside, result_path)
    else:
        result_path.write_text("{")

    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        trial_ledger=ledger,
        database_path=database_path,
    )
    try:
        with pytest.raises(RuntimeError, match="continuation evidence"):
            harness._recover_continuation_results(
                authority_root,
                run_id="quant-run-1",
                context_id="context-1",
            )
        with pytest.raises(KeyError):
            ledger.completion(attempt.id)
        with database.session_factory() as session:
            assert session.get(AgentTrialAttemptCompletionORM, attempt.id) is None
    finally:
        database.engine.dispose()


def _continuation_recovery_case(
    tmp_path: Path,
) -> tuple[
    Database,
    AgentTrialLedger,
    AutoQuantHarness,
    Path,
    object,
    dict[str, object],
]:
    from tests.application.test_autoquant_model_researcher import model_proposal

    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    runtime_root = tmp_path / "quant"
    authority_root = runtime_root / "authorities" / "quant-run-1" / "context"
    authority_root.mkdir(parents=True)
    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Recover one exact continuation batch.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    ledger = AgentTrialLedger(database, clock=lambda: now)
    boundary = ledger.prepare_continuation("quant-run-1", "context-1", 0, "autoquant-workspace")
    ledger.bind_continuation_session(boundary.id, "session-1")
    exact = model_proposal()
    attempt = ledger.reserve("quant-run-1", "context-1", 1)
    proposal = ledger.record_proposal(attempt.id, exact)
    workspace = authority_root.parent / "autoquant-workspace"
    project = workspace / "projects" / "northstar"
    (project / "sessions" / "session-1" / "campaigns").mkdir(parents=True)
    (workspace / "autoquant-workspace.json").write_text(
        json.dumps({"schemaVersion": 1, "projectsDirectory": "projects"})
    )
    (project / "autoquant.json").write_text(json.dumps({"schemaVersion": 1, "id": "northstar"}))
    (project / "intake.json").write_text(json.dumps({"schemaVersion": 1}))
    (project / "sessions" / "session-1" / "session.json").write_text(
        json.dumps({"schemaVersion": 1, "id": "session-1"})
    )
    response = {
        "schema_version": 1,
        "action": "propose",
        "strategy": proposal.proposal_checksum,
        "hypothesis": exact["conclusion"],
        "expected_effect": "Evaluate the validated AST on development-only evidence.",
    }
    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        trial_ledger=ledger,
        database_path=database_path,
    )
    return database, ledger, harness, authority_root, attempt, response


def _write_recovery_turn(
    authority_root: Path,
    *,
    campaign: str,
    relative_round: int,
    response: dict[str, object],
    verdict: str,
) -> Path:
    turn = (
        authority_root.parent
        / "autoquant-workspace"
        / "projects"
        / "northstar"
        / "sessions"
        / "session-1"
        / "campaigns"
        / campaign
        / "turns"
        / f"turn-{relative_round:04d}"
    )
    turn.mkdir(parents=True)
    (turn / "response.json").write_text(json.dumps(response))
    (turn / "result.json").write_text(
        json.dumps({"experimentId": f"exp-{relative_round}", "verdict": verdict})
    )
    return turn


@pytest.mark.parametrize("second_verdict", ["KEEP", "REVERT"])
def test_continuation_recovery_rejects_multiple_directories_for_one_absolute_attempt(
    tmp_path: Path,
    second_verdict: str,
) -> None:
    database, ledger, harness, authority_root, attempt, response = _continuation_recovery_case(
        tmp_path
    )
    _write_recovery_turn(
        authority_root,
        campaign="campaign-canonical",
        relative_round=1,
        response=response,
        verdict="KEEP",
    )
    _write_recovery_turn(
        authority_root,
        campaign=".campaign-recovery.creating",
        relative_round=1,
        response=response,
        verdict=second_verdict,
    )
    try:
        with pytest.raises(RuntimeError, match="continuation evidence"):
            harness._recover_continuation_results(
                authority_root,
                run_id="quant-run-1",
                context_id="context-1",
            )
        with pytest.raises(KeyError):
            ledger.completion(attempt.id)  # type: ignore[attr-defined]
    finally:
        database.engine.dispose()


def test_continuation_recovery_validates_later_candidate_before_any_batch_write(
    tmp_path: Path,
) -> None:
    database, ledger, harness, authority_root, attempt, response = _continuation_recovery_case(
        tmp_path
    )
    _write_recovery_turn(
        authority_root,
        campaign="campaign-first",
        relative_round=1,
        response=response,
        verdict="KEEP",
    )
    invalid = _write_recovery_turn(
        authority_root,
        campaign="campaign-second",
        relative_round=2,
        response=response,
        verdict="REVERT",
    )
    (invalid / "response.json").write_text("{")
    try:
        with pytest.raises(RuntimeError, match="continuation evidence"):
            harness._recover_continuation_results(
                authority_root,
                run_id="quant-run-1",
                context_id="context-1",
            )
        with pytest.raises(KeyError):
            ledger.completion(attempt.id)  # type: ignore[attr-defined]
    finally:
        database.engine.dispose()


def test_existing_canonical_workspace_is_fsynced_before_database_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    workspace = tmp_path / "workspace"
    project = workspace / "projects" / "northstar"
    project.mkdir(parents=True)
    (workspace / "autoquant-workspace.json").write_text(
        json.dumps({"schemaVersion": 1, "projectsDirectory": "projects"})
    )
    (project / "autoquant.json").write_text(json.dumps({"schemaVersion": 1, "id": "northstar"}))
    (project / "intake.json").write_text(json.dumps({"schemaVersion": 1}))
    materialize_fixed_ohlcv_study(project)
    events: list[str] = []

    class Ledger:
        def publish_continuation_workspace(self, _continuation_id: str, _identity: str) -> None:
            events.append("publish")

    harness = AutoQuantHarness(project_root, tmp_path / "runtime")
    harness.trial_ledger = Ledger()  # type: ignore[assignment]
    monkeypatch.setattr(harness, "_fsync_tree", lambda _path: events.append("tree"))
    monkeypatch.setattr(harness, "_fsync_directory", lambda _path: events.append("parent"))

    harness._ensure_workspace(
        workspace,
        staging_workspace=tmp_path / ".workspace.staging",
        request_path=tmp_path / "request.json",
        dataset_path=tmp_path / "dataset.json",
        boundary=SimpleNamespace(id="continuation-1"),
    )

    assert events == ["tree", "parent", "publish"]


def test_workspace_restart_replays_parent_fsync_after_rename_crash_before_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class InjectedCrash(RuntimeError):
        pass

    project_root = tmp_path / "project"
    (project_root / "third_party" / "autoquant-v2" / "autoquant").mkdir(parents=True)
    workspace = tmp_path / "workspace"
    staging = tmp_path / ".workspace.staging"
    publications: list[str] = []

    def runner(command, **_kwargs):  # type: ignore[no-untyped-def]
        target = Path(command[5])
        if command[3:5] == ["workspace", "init"]:
            (target / "projects").mkdir(parents=True)
            (target / "autoquant-workspace.json").write_text(
                json.dumps({"schemaVersion": 1, "projectsDirectory": "projects"})
            )
        elif command[3:5] == ["project", "intake"]:
            project = target / "projects" / "northstar"
            project.mkdir()
            (project / "autoquant.json").write_text(
                json.dumps({"schemaVersion": 1, "id": "northstar"})
            )
            (project / "intake.json").write_text(json.dumps({"schemaVersion": 1}))
            materialize_fixed_ohlcv_study(project)
        return Completed(json.dumps({"data": {"id": "ok"}}))

    class Ledger:
        def publish_continuation_workspace(self, _continuation_id: str, _identity: str) -> None:
            publications.append("published")

    harness = AutoQuantHarness(project_root, tmp_path / "runtime", runner=runner)
    harness.trial_ledger = Ledger()  # type: ignore[assignment]
    original_fsync = harness._fsync_directory
    crashed = False

    def crash_once_after_rename(path: Path) -> None:
        nonlocal crashed
        if path == workspace.parent and workspace.exists() and not crashed:
            crashed = True
            raise InjectedCrash("rename completed before parent fsync")
        original_fsync(path)

    monkeypatch.setattr(harness, "_fsync_directory", crash_once_after_rename)
    arguments = {
        "staging_workspace": staging,
        "request_path": tmp_path / "request.json",
        "dataset_path": tmp_path / "dataset.json",
        "boundary": SimpleNamespace(id="continuation-1"),
    }
    with pytest.raises(InjectedCrash, match="before parent fsync"):
        harness._ensure_workspace(workspace, **arguments)
    assert workspace.is_dir()
    assert publications == []

    harness._ensure_workspace(workspace, **arguments)

    assert publications == ["published"]


def test_autoquant_trial_response_must_bind_exact_durable_proposal_identity(
    tmp_path: Path,
) -> None:
    from tests.application.test_autoquant_model_researcher import model_proposal
    from us_stock_quant.application.strategy_compiler import decode_agent_proposal
    from us_stock_quant.domain.signals import canonical_checksum

    exact = model_proposal()
    decoded = decode_agent_proposal(exact)
    workspace = tmp_path / "workspace"
    turn_root = (
        workspace
        / "projects"
        / "northstar"
        / "sessions"
        / "session-1"
        / "campaigns"
        / "campaign-1"
        / "turns"
        / "turn-0001"
    )
    turn_root.mkdir(parents=True)
    (turn_root / "response.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "action": "propose",
                "strategy": "different-proposal",
                "hypothesis": exact["conclusion"],
                "expected_effect": "Evaluate the validated AST on development-only evidence.",
            }
        )
    )
    (turn_root / "result.json").write_text(json.dumps({"experimentId": "exp-1", "verdict": "KEEP"}))

    class Ledger:
        @staticmethod
        def reservation_for(*_args: object) -> SimpleNamespace:
            return SimpleNamespace(id="attempt-1")

        @staticmethod
        def proposal(_attempt_id: str) -> SimpleNamespace:
            return SimpleNamespace(
                proposal=decoded,
                proposal_checksum=canonical_checksum(exact),
            )

        @staticmethod
        def completion(_attempt_id: str) -> SimpleNamespace:
            return SimpleNamespace(verdict="KEEP")

    with pytest.raises(RuntimeError, match="durable proposal authority"):
        AutoQuantHarness._read_trials(
            workspace,
            session_id="session-1",
            campaign_id="campaign-1",
            experiment_ids=["exp-1"],
            run_id="quant-run-1",
            context_id="context-1",
            trial_ledger=Ledger(),  # type: ignore[arg-type]
        )


def test_pinned_autoquant_runs_one_offline_fixed_judge_round(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[3]
    runtime_root = tmp_path / "quant"
    exporter = NorthstarResearchContextExporter(
        runtime_root,
        data=Data(),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )
    artifact = exporter.freeze(
        "quant-run-vendor-smoke",
        question="Test one deterministic complementary factor.",
        include_trading_reports=False,
    )
    researcher = tmp_path / "offline_researcher.py"
    researcher.write_text(
        """\
import json
import os
from pathlib import Path

candidate = Path(os.environ["AUTOQUANT_WORKTREE"], "factors", "candidate.py")
candidate.write_text(
    "from __future__ import annotations\\n\\n"
    "import pandas as pd\\n\\n\\n"
    "def compute_factor(panel: pd.DataFrame) -> pd.Series:\\n"
    "    return panel.groupby('asset', sort=False)['close'].pct_change(20, fill_method=None)\\n",
    encoding="utf-8",
)
print(json.dumps({
    "schema_version": 1,
    "action": "propose",
    "strategy": "momentum(lookback=20)",
    "hypothesis": "Test a deterministic twenty-session momentum recipe.",
    "expected_effect": "Measure whether holdout ranking quality improves.",
}))
""",
        encoding="utf-8",
    )
    home = tmp_path / "home"
    home.mkdir()

    def checked_runner(command, **kwargs):  # type: ignore[no-untyped-def]
        process = subprocess.run(command, **kwargs)
        if process.returncode != 0:
            raise AssertionError(process.stderr or process.stdout)
        return process

    harness = AutoQuantHarness(
        project_root,
        runtime_root,
        python_executable=Path(__import__("sys").executable),
        child_environment=lambda: {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(home),
        },
        runner=checked_runner,
    )
    harness.researcher_script = researcher

    result = harness.run(
        artifact,
        question="Test one deterministic complementary factor.",
        max_rounds=1,
        run_id="quant-run-vendor-smoke",
    )

    assert result.status == "budget_exhausted"
    assert result.rounds_completed == 1
    assert len(result.trials) == 1
    assert result.trials[0]["verdict"] in {"KEEP", "REVERT", "CRASH"}
