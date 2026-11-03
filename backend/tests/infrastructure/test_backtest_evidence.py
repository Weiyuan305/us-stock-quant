from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import exchange_calendars as xcals
import pandas as pd
import pytest

from us_stock_quant.application.corporate_action_evidence import CorporateActionEvidenceService
from us_stock_quant.application.quant_research_adapters import NorthstarResearchContextExporter
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import (
    CorporateActionCandidate,
    EvidenceRequest,
    MarketEvidenceRow,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    StrategyFactor,
    StrategyRecipe,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import (
    ExecutionScenario,
    PortfolioBacktester,
    SimulationBounds,
)
from us_stock_quant.domain.universe_history import membership_frame
from us_stock_quant.infrastructure.alpaca_corporate_actions_provider import CorporateActionCapture
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence, CapturedPage
from us_stock_quant.infrastructure.backtest_evidence import (
    ResearchContextBacktestEvidenceRepository,
    _csv,
    _csv_bytes,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore
from us_stock_quant.infrastructure.orm import (
    DataSnapshotORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    ).encode()


def _write_json(path: Path, value: object) -> None:
    path.write_bytes(_json_bytes(value))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_csv_loader_round_trips_authoritative_float_values_exactly() -> None:
    original = pd.DataFrame({"level": [188.85538548769046, 193.10287477328478]})

    loaded = _csv(_csv_bytes(original), field="benchmark")

    assert loaded["level"].tolist() == original["level"].tolist()


@dataclass(frozen=True)
class _PersistedContext:
    database: Database
    snapshot_store: SnapshotStore
    context_root: Path
    context_id: str
    authority_root: Path
    first_asset_path: Path


def _persist_task4_context(
    tmp_path: Path,
    *,
    evidence_start: date = date(2026, 5, 18),
    evidence_end: date = date(2026, 7, 2),
    context_evidence_end: date | None = None,
    context_mode: str = "live",
    dataset_provider: str = "northstar-live-cascade",
    fake_vwap_columns: bool = False,
    artifact_after_cutoff: bool = False,
    source_checksum: str | None = None,
    persisted_snapshot_checksum: str | None = None,
    vwap_artifact_provider: str | None = None,
    repository_owned_vwap: bool = False,
    repository_owned_corporate_actions: bool = False,
    repository_owned_corporate_actions_v2: bool = False,
    repository_owned_corporate_actions_v2_split: bool = False,
    repository_owned_corporate_actions_v3: bool = False,
    vwap_unavailable_reason: str | None = None,
    corporate_unavailable_reason: str | None = None,
    complete_backtest_evidence: bool = False,
    complete_corporate_action_evidence: bool = False,
    persisted_context_created_offset: timedelta = timedelta(0),
    persisted_source_created_offset: timedelta = timedelta(0),
    persisted_run_created_offset: timedelta = timedelta(0),
    persisted_source_latest_session: date | None = None,
    persisted_run_state: str = "succeeded",
    persisted_source_state: str = "fresh",
    membership_selection: dict[str, object] | None = None,
    security_identity_manifest: bool = False,
    membership_schema_v3: bool = False,
    matching_market_partitions: bool = True,
) -> _PersistedContext:
    runtime = tmp_path / "runtime"
    database = Database.from_path(runtime / "quant.sqlite3")
    database.initialize()
    snapshot_store = SnapshotStore(runtime / "snapshots")
    context_root = runtime / "quant-research"
    run_id = "quant-run-backtest-evidence"
    snapshot_id = "snapshot-live-task4"
    calendar = xcals.get_calendar("XNYS")
    source_sessions = tuple(
        item.date() for item in calendar.sessions_in_range(evidence_start, evidence_end)
    )
    context_end = context_evidence_end or evidence_end
    sessions = tuple(session for session in source_sessions if session <= context_end)
    if not sessions or sessions[-1] != context_end:
        raise ValueError("context evidence end must be an XNYS session in the source snapshot")
    symbols = tuple("ABCDE")
    bars = pd.DataFrame(
        [
            {
                "session": session,
                "ticker": ticker,
                "open": 100.0 + offset,
                "high": 101.0 + offset,
                "low": 99.0 + offset,
                "close": 100.5 + offset,
                "adjusted_close": 100.25 + offset,
                "volume": 1_000_000.0,
            }
            for session in source_sessions
            for offset, ticker in enumerate(symbols)
        ]
    )
    market_series = ("SPY", "QQQ") if complete_backtest_evidence else ("SPY",)
    market = pd.DataFrame(
        [
            {
                "session": session,
                "series": series,
                "value": (500.0 if series == "SPY" else 400.0) + index,
            }
            for series in market_series
            for index, session in enumerate(source_sessions)
        ]
    )
    universe = membership_frame(
        {source_sessions[0]: {*symbols, "SPY"}},
        source="fixture-index-history",
        version="2026-07-02",
        checksum="1" * 64,
    )
    staged = snapshot_store.stage(
        snapshot_id,
        DataMode.LIVE,
        {"bars": bars, "market": market, "universe_history": universe},
        {"provider": "northstar-live-cascade", "dataset_checksum": "d" * 64},
    )
    source_manifest = snapshot_store.promote(staged)

    authority = context_root / "authorities" / run_id / "context"
    (authority / "ohlcv").mkdir(parents=True)
    (authority / "benchmarks").mkdir()
    membership_rows = [
        {"session": session.isoformat(), "symbols": list(symbols)} for session in sessions
    ]
    membership_manifest = {
        "schema_version": (
            3 if membership_schema_v3 else 2 if membership_selection is not None else 1
        ),
        "calendar": "XNYS",
        "first_session": sessions[0].isoformat(),
        "last_session": sessions[-1].isoformat(),
        "asset_union": list(symbols),
        "membership": membership_rows,
    }
    membership_partitions: dict[str, list[str]] | None = None
    if membership_schema_v3:
        cut_1 = max(1, len(sessions) // 8)
        cut_2 = max(cut_1 + 1, len(sessions) * 5 // 8)
        cut_3 = max(cut_2 + 1, len(sessions) * 6 // 8)
        cut_4 = max(cut_3 + 1, len(sessions) * 7 // 8)
        membership_partitions = {
            "warmup_sessions": [session.isoformat() for session in sessions[:cut_1]],
            "development_sessions": [session.isoformat() for session in sessions[cut_1:cut_2]],
            "factor_holdout_sessions": [session.isoformat() for session in sessions[cut_2:cut_3]],
            "factor_to_strategy_embargo_sessions": [
                session.isoformat() for session in sessions[cut_3:cut_4]
            ],
            "strategy_holdout_sessions": [session.isoformat() for session in sessions[cut_4:]],
        }
        membership_manifest["selection"] = membership_selection or {
            "method": "exact_historical_membership"
        }
        membership_manifest["partitions"] = membership_partitions
    elif membership_selection is not None:
        membership_manifest["selection"] = membership_selection
    membership_path = authority / "development-membership.json"
    _write_json(membership_path, membership_manifest)

    files: list[dict[str, object]] = [
        {
            "path": "development-membership.json",
            "rows": len(membership_rows),
            "bytes": membership_path.stat().st_size,
            "sha256": _sha256(membership_path),
        }
    ]
    if security_identity_manifest:
        identities = pd.DataFrame(
            [
                {
                    "date": session.isoformat(),
                    "ticker": ticker,
                    "cik": 1_000 + offset,
                }
                for session in sessions
                for offset, ticker in enumerate(symbols)
            ]
        )
        identity_path = authority / "security-identities.csv"
        identities.to_csv(identity_path, index=False, lineterminator="\n")
        files.append(
            {
                "path": "security-identities.csv",
                "rows": len(identities),
                "bytes": identity_path.stat().st_size,
                "sha256": _sha256(identity_path),
            }
        )
    assets = []
    first_asset_path = authority / "ohlcv" / "A.csv"
    for symbol in symbols:
        source = bars.loc[bars["ticker"].eq(symbol) & bars["session"].isin(sessions)].sort_values(
            "session", kind="stable"
        )
        output = pd.DataFrame(
            {
                "date": source["session"].astype(str),
                "open": source["open"],
                "high": source["high"],
                "low": source["low"],
                "close": source["close"],
                "adjusted_close": source["adjusted_close"],
                "volume": source["volume"],
            }
        )
        if symbol == "A" and artifact_after_cutoff:
            output.loc[len(output)] = {
                "date": "2026-07-06",
                "open": 1.0,
                "high": 1.0,
                "low": 1.0,
                "close": 1.0,
                "adjusted_close": 1.0,
                "volume": 1.0,
            }
        if fake_vwap_columns:
            output["vwap"] = output["close"]
            output["vwap_provider"] = "polygon-sip-vwap"
            output["vwap_available_at"] = "2026-07-02T20:00:00+00:00"
        relative = f"ohlcv/{symbol}.csv"
        path = authority / relative
        output.to_csv(path, index=False, lineterminator="\n")
        assets.append(
            {
                "symbol": symbol,
                "venue": "US-COMPOSITE",
                "currency": "USD",
                "path": relative,
            }
        )
        files.append(
            {
                "path": relative,
                "rows": len(output),
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }
        )

    context_market = market.loc[market["session"].isin(sessions)]
    benchmark = pd.DataFrame(
        {"date": context_market["session"].astype(str), "close": context_market["value"]}
    )
    benchmark_path = authority / "benchmarks" / "SPY.csv"
    benchmark.to_csv(benchmark_path, index=False, lineterminator="\n")
    files.append(
        {
            "path": "benchmarks/SPY.csv",
            "rows": len(benchmark),
            "bytes": benchmark_path.stat().st_size,
            "sha256": _sha256(benchmark_path),
        }
    )
    if complete_backtest_evidence:
        benchmark_items = []
        for benchmark_name, source_name, price_basis in (
            ("SPY", "snapshot.market.SPY.adjusted_close", "adjusted_close"),
            ("QQQ", "snapshot.market.QQQ.adjusted_close", "adjusted_close"),
            (
                "formal_strategy",
                "research-context.strategy.strategy-price-baseline-v2.nav",
                "strategy_nav",
            ),
        ):
            if benchmark_name == "formal_strategy":
                values = [100.0 + index for index in range(len(sessions))]
            else:
                values = market.loc[market["series"].eq(benchmark_name), "value"].tolist()
            exact_benchmark = pd.DataFrame(
                {
                    "date": [session.isoformat() for session in sessions],
                    "level": values,
                    "available_at": [
                        calendar.session_close(pd.Timestamp(session)).isoformat()
                        for session in sessions
                    ],
                }
            )
            relative = f"benchmarks/{benchmark_name}.levels.csv"
            path = authority / relative
            exact_benchmark.to_csv(path, index=False, lineterminator="\n")
            files.append(
                {
                    "path": relative,
                    "rows": len(exact_benchmark),
                    "bytes": path.stat().st_size,
                    "sha256": _sha256(path),
                }
            )
            benchmark_items.append(
                {
                    "name": benchmark_name,
                    "artifact": relative,
                    "source": source_name,
                    "price_basis": price_basis,
                }
            )
    vwap_receipt = None
    if vwap_artifact_provider is not None or repository_owned_vwap:
        vwap_root = authority / "vwap"
        vwap_root.mkdir()
        vwap = bars.loc[bars["session"].isin(sessions), ["session", "ticker", "close"]].rename(
            columns={"close": "vwap"}
        )
        vwap["vwap_provider"] = (
            "alpaca-sip-vwap" if repository_owned_vwap else vwap_artifact_provider
        )
        vwap["vwap_available_at"] = vwap["session"].map(
            lambda session: calendar.session_close(pd.Timestamp(session)).isoformat()
        )
        vwap["session"] = vwap["session"].astype(str)
        vwap = vwap.rename(columns={"session": "date"})
        vwap = vwap[["date", "ticker", "vwap", "vwap_provider", "vwap_available_at"]]
        vwap_path = vwap_root / "provider-vwap.csv"
        vwap.to_csv(vwap_path, index=False, lineterminator="\n")
        files.append(
            {
                "path": "vwap/provider-vwap.csv",
                "rows": len(vwap),
                "bytes": vwap_path.stat().st_size,
                "sha256": _sha256(vwap_path),
            }
        )
        if repository_owned_vwap:
            request = EvidenceRequest.sip_daily_bars(symbols, sessions[0], sessions[-1])
            rows = tuple(
                MarketEvidenceRow.daily_bar(
                    session=row.session,
                    ticker=row.ticker,
                    open=row.open,
                    high=row.high,
                    low=row.low,
                    close=row.close,
                    volume=row.volume,
                    trade_count=100,
                    vwap=row.close,
                    available_at=calendar.session_close(pd.Timestamp(row.session)).to_pydatetime(),
                )
                for row in bars.sort_values(["ticker", "session"], kind="stable").itertuples(
                    index=False
                )
            )
            raw = b'{"authority":"fixture-alpaca-sip"}'
            capture = CapturedEvidence(
                request,
                (CapturedPage(1, raw, hashlib.sha256(raw).hexdigest()),),
                rows,
                datetime.now(UTC),
            )

            class Provider:
                def fetch(self, _request: EvidenceRequest) -> CapturedEvidence:
                    assert _request == request
                    return capture

            evidence_repository = MarketEvidenceRepository(database, MarketEvidenceStore(runtime))
            vwap_receipt = evidence_repository.capture(request, Provider())
            receipt_path = vwap_root / "provider-vwap-receipt.json"
            _write_json(
                receipt_path,
                {
                    "schema_version": 1,
                    "receipt_id": vwap_receipt.id,
                    "request_checksum": request.checksum,
                    "content_checksum": vwap_receipt.content_checksum,
                    "page_checksums": list(vwap_receipt.page_checksums),
                    "row_checksums": list(vwap_receipt.row_checksums),
                    "parser_version": vwap_receipt.parser_version,
                    "received_at": vwap_receipt.received_at.isoformat(),
                    "request": {
                        "provider": request.provider,
                        "kind": request.kind,
                        "symbols": list(request.symbols),
                        "start": request.start.isoformat(),
                        "end": request.end.isoformat(),
                        "feed": request.feed,
                        "timeframe": request.timeframe,
                        "adjustment": request.adjustment,
                    },
                },
            )
            files.append(
                {
                    "path": "vwap/provider-vwap-receipt.json",
                    "rows": 1,
                    "bytes": receipt_path.stat().st_size,
                    "sha256": _sha256(receipt_path),
                }
            )
    package = {
        "schemaVersion": 1,
        "kind": "autoquant-ohlcv-dataset-package",
        "id": f"northstar-{snapshot_id}",
        "version": sessions[-1].isoformat(),
        "assetClass": "equity",
        "frequency": "1d",
        "market": {
            "clock": "session",
            "calendar": "XNYS",
            "timezone": "America/New_York",
        },
        "priceAdjustment": "raw",
        "provider": {
            "name": dataset_provider,
            "retrievedAt": None,
            "sourceUri": None,
            "terms": "Private Northstar LIVE research snapshot; local research use only.",
        },
        "assets": assets,
    }
    package_path = authority / "dataset-package.json"
    _write_json(package_path, package)
    files.append(
        {
            "path": "dataset-package.json",
            "rows": len(assets),
            "bytes": package_path.stat().st_size,
            "sha256": _sha256(package_path),
        }
    )
    request_path = authority / "research-request.json"
    _write_json(request_path, {"schemaVersion": 1, "kind": "autoquant-research-request"})
    files.append(
        {
            "path": "research-request.json",
            "rows": 1,
            "bytes": request_path.stat().st_size,
            "sha256": _sha256(request_path),
        }
    )

    corporate_coverage = None
    if (
        repository_owned_corporate_actions
        or repository_owned_corporate_actions_v2
        or repository_owned_corporate_actions_v2_split
        or repository_owned_corporate_actions_v3
    ):
        evidence_repository = MarketEvidenceRepository(database, MarketEvidenceStore(runtime))

        class ActionProvider:
            def __init__(self, provider: str, *, dividend: bool = False) -> None:
                request = EvidenceRequest.corporate_actions(
                    provider, symbols, sessions[0], sessions[-1]
                )
                event = "dividend-fixture" if dividend else "split-fixture"
                raw = _json_bytes({"provider": provider, "event": event})
                item = CorporateActionCandidate.create(
                    provider=provider,
                    provider_event_id=f"{provider}-{event}",
                    ticker="A",
                    action_type="dividend" if dividend else "split",
                    declaration_date=date(2026, 6, 1),
                    effective_date=date(2026, 6, 15),
                    record_date=None if dividend else date(2026, 6, 12),
                    payable_date=None if dividend else date(2026, 6, 19),
                    ratio=None if dividend else Decimal("2"),
                    cash=Decimal("0.25") if dividend else None,
                    currency="USD" if dividend else None,
                    received_at=datetime.now(UTC),
                )
                self.capture = CorporateActionCapture(
                    request=request,
                    pages=(CapturedPage(1, raw, hashlib.sha256(raw).hexdigest()),),
                    items=(item,),
                    received_at=item.received_at,
                    parser_version=f"{provider}-v1",
                )

            def fetch(self, **_scope: object) -> CorporateActionCapture:
                return self.capture

        if repository_owned_corporate_actions_v3:
            action_service = CorporateActionEvidenceService(
                database,
                receipt_repository=evidence_repository,
                massive_provider=ActionProvider(
                    "massive_corporate_actions",
                    dividend=True,
                ),
            )
            corporate_coverage = action_service.refresh(
                symbols=symbols,
                start=sessions[0],
                end=sessions[-1],
                alpaca=ActionProvider("alpaca_corporate_actions", dividend=True),
            )
        elif repository_owned_corporate_actions_v2 or repository_owned_corporate_actions_v2_split:
            action_service = CorporateActionEvidenceService(
                database, receipt_repository=evidence_repository
            )
            corporate_coverage = action_service.refresh(
                symbols=symbols,
                start=sessions[0],
                end=sessions[-1],
                alpaca=ActionProvider(
                    "alpaca_corporate_actions",
                    dividend=repository_owned_corporate_actions_v2,
                ),
            )
        else:
            action_service = CorporateActionEvidenceService(
                database, receipt_repository=evidence_repository
            )
            corporate_coverage = action_service.refresh(
                symbols=symbols,
                start=sessions[0],
                end=sessions[-1],
                alpaca=ActionProvider("alpaca_corporate_actions"),
                massive=ActionProvider("massive_corporate_actions"),
            )

    corporate_action_evidence: dict[str, object] = {
        "status": "unavailable",
        "reason": "source_does_not_publish_point_in_time_actions",
    }
    if corporate_unavailable_reason is not None:
        corporate_action_evidence = {
            "status": "unavailable",
            "reason": corporate_unavailable_reason,
            "retryable": True,
        }
    if (
        repository_owned_corporate_actions
        or repository_owned_corporate_actions_v2
        or repository_owned_corporate_actions_v2_split
        or repository_owned_corporate_actions_v3
    ):
        assert corporate_coverage is not None
        corporate_action_path = authority / "market-evidence" / "corporate-actions.json"
        corporate_action_path.parent.mkdir(exist_ok=True)
        payload = NorthstarResearchContextExporter._corporate_action_payload(
            corporate_coverage,
            symbols=symbols,
            start=sessions[0],
            end=sessions[-1],
        )
        _write_json(corporate_action_path, payload)
        files.append(
            {
                "path": "market-evidence/corporate-actions.json",
                "rows": len(payload["actions"]),
                "bytes": corporate_action_path.stat().st_size,
                "sha256": _sha256(corporate_action_path),
            }
        )
        corporate_action_evidence = {
            "status": "complete",
            "source": payload["source"],
            "artifact": "market-evidence/corporate-actions.json",
            "match_checksums": [item.checksum for item in corporate_coverage.matches],
            "receipt_ids": list(corporate_coverage.receipt_ids),
        }
    elif complete_backtest_evidence or complete_corporate_action_evidence:
        corporate_action_path = authority / "corporate-actions.json"
        _write_json(
            corporate_action_path,
            {
                "schema_version": 1,
                "source": "fixture-point-in-time-actions",
                "actions": [],
            },
        )
        files.append(
            {
                "path": "corporate-actions.json",
                "rows": 0,
                "bytes": corporate_action_path.stat().st_size,
                "sha256": _sha256(corporate_action_path),
            }
        )
        corporate_action_evidence = {
            "status": "complete",
            "source": "fixture-point-in-time-actions",
            "artifact": "corporate-actions.json",
        }
    market_data = {
        "symbols": list(symbols),
        "prediction_assets": list(symbols),
        "benchmark": "SPY",
        "common_sessions": len(sessions),
        "calendar": "XNYS",
        "expected_sessions": [session.isoformat() for session in sessions],
        "first_session": sessions[0].isoformat(),
        "last_session": sessions[-1].isoformat(),
        "price_basis": "raw_tradeable",
        "volume_basis": "raw_shares",
        "adjusted_close_basis": "split_and_dividend_adjusted",
        "corporate_action_evidence": corporate_action_evidence,
        "benchmark_source": "snapshot.market.SPY.adjusted_close",
        "membership_manifest": "development-membership.json",
    }
    if security_identity_manifest:
        market_data["security_identity_manifest"] = "security-identities.csv"
    if membership_partitions is not None:
        market_partitions = json.loads(json.dumps(membership_partitions))
        if not matching_market_partitions:
            moved = market_partitions["warmup_sessions"].pop()
            market_partitions["development_sessions"].insert(0, moved)
        market_data["partitions"] = market_partitions
    if vwap_artifact_provider is not None or repository_owned_vwap:
        market_data["vwap_evidence"] = {
            "status": "complete",
            "artifact": "vwap/provider-vwap.csv",
            "provider": "alpaca-sip-vwap" if repository_owned_vwap else vwap_artifact_provider,
        }
        if repository_owned_vwap:
            assert vwap_receipt is not None
            market_data["vwap_receipt_id"] = vwap_receipt.id
            market_data["vwap_evidence"].update(
                {
                    "receipt_artifact": "vwap/provider-vwap-receipt.json",
                    "receipt_id": vwap_receipt.id,
                }
            )
    elif vwap_unavailable_reason is not None:
        market_data["vwap_evidence"] = {
            "status": "unavailable",
            "reason": vwap_unavailable_reason,
            "retryable": False,
        }
    if repository_owned_corporate_actions or repository_owned_corporate_actions_v2:
        assert corporate_coverage is not None
        market_data["corporate_action_match_checksums"] = [
            item.checksum for item in corporate_coverage.matches
        ]
    if complete_backtest_evidence:
        market_data["benchmark_evidence"] = {
            "status": "complete",
            "items": benchmark_items,
        }
    source_created_at = datetime.fromisoformat(str(source_manifest["created_at"])).astimezone(UTC)
    context_created_at = source_created_at + timedelta(seconds=1)
    without_checksum = {
        "schema_version": 1,
        "mode": context_mode,
        "run_id": run_id,
        "created_at": context_created_at.isoformat(),
        "snapshot_id": snapshot_id,
        "snapshot_checksum": source_checksum or source_manifest["checksum"],
        "latest_session": sessions[-1].isoformat(),
        "strategy_id": "strategy-price-baseline-v2",
        "strategy_status": "qualified",
        "strategy_evidence": {},
        "factor_studies": [],
        "portfolio": {},
        "include_trading_reports": False,
        "trading_reports": [],
        "question": "Test exact repository evidence.",
        "market_data": market_data,
        "files": files,
        "publication": {
            "authority_files_checksum": canonical_checksum(files),
            "agent_context_sha256": "2" * 64,
        },
    }
    context_checksum = canonical_checksum(without_checksum)
    context_manifest = {**without_checksum, "context_checksum": context_checksum}
    _write_json(authority / "manifest.json", context_manifest)
    context_id = f"context-{context_checksum[:24]}"
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id=snapshot_id,
                mode="live",
                state=persisted_source_state,
                latest_session=persisted_source_latest_session or source_sessions[-1],
                manifest_json=source_manifest,
                checksum=persisted_snapshot_checksum or source_manifest["checksum"],
                active=True,
                created_at=source_created_at + persisted_source_created_offset,
            )
        )
        session.add(
            QuantResearchRunORM(
                id=run_id,
                mode="live",
                question="Test exact repository evidence.",
                max_rounds=3,
                include_trading_reports=False,
                state=persisted_run_state,
                current_node="completed",
                completed_rounds=3,
                runtime_round_offset=0,
                formal_state="completed",
                execution_owner_id=None,
                execution_fence=0,
                context_id=context_id,
                campaign_id="campaign-fixture",
                stop_reason=None,
                error_json=None,
                report_json={},
                created_at=context_created_at + persisted_run_created_offset,
                updated_at=context_created_at,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id=context_id,
                run_id=run_id,
                checksum=context_checksum,
                relative_path=f"authorities/{run_id}/context/manifest.json",
                manifest_json=context_manifest,
                created_at=context_created_at + persisted_context_created_offset,
            )
        )
    return _PersistedContext(
        database,
        snapshot_store,
        context_root,
        context_id,
        authority,
        first_asset_path,
    )


def _repository(context: _PersistedContext) -> ResearchContextBacktestEvidenceRepository:
    return ResearchContextBacktestEvidenceRepository(
        context.database,
        context.snapshot_store,
        context.context_root,
        market_evidence=MarketEvidenceRepository(
            context.database,
            MarketEvidenceStore(context.context_root.parent),
        ),
    )


def test_exploration_repository_returns_a_development_only_evidence_view(
    tmp_path: Path,
) -> None:
    from us_stock_quant.domain.calendar import TradingCalendar

    calendar = TradingCalendar()
    sessions = [date(2020, 1, 2)]
    while len(sessions) < 1300:
        sessions.append(calendar.next_session(sessions[-1]))
    persisted = _persist_task4_context(
        tmp_path,
        evidence_start=sessions[0],
        evidence_end=sessions[-1],
        complete_backtest_evidence=True,
    )
    repository = _repository(persisted)

    promotion = repository.load(persisted.context_id)
    exploration = repository.load_exploration(persisted.context_id)

    assert len(exploration.calendar.sessions) == len(promotion.calendar.sessions) - 252
    final_visible = exploration.calendar.sessions[-2].session
    assert max(record.session for record in exploration.bars.records) <= final_visible
    assert max(record.session for record in exploration.membership.records) <= final_visible
    assert all(
        max(level.session for level in benchmark.levels_data) <= final_visible
        for _name, benchmark in exploration.benchmarks
    )


def test_real_task4_context_roundtrips_as_structured_unavailable(tmp_path: Path) -> None:
    context = _persist_task4_context(tmp_path)
    try:
        first = _repository(context).load(context.context_id)
        second = _repository(context).load(context.context_id)

        assert first.mode == "live"
        assert first.context_snapshot_id == context.context_id
        assert first.status == "unavailable"
        assert first.reason_code == "corporate_action_evidence_unavailable"
        assert first.bars.has_vwap is False
        assert first.bars.corporate_actions.status == "unavailable"
        assert {name for name, _ in first.benchmarks} == {"SPY"}
        assert first.checksum == second.checksum
    finally:
        context.database.engine.dispose()


def test_membership_selection_policy_is_strictly_allowlisted(tmp_path: Path) -> None:
    exact = _persist_task4_context(
        tmp_path / "exact",
        membership_selection={"method": "exact_historical_membership"},
    )
    unsafe = _persist_task4_context(
        tmp_path / "unsafe",
        membership_selection={"method": "current_top_60"},
    )
    try:
        assert _repository(exact).load(exact.context_id).mode == "live"
        with pytest.raises(ValueError, match="selection policy"):
            _repository(unsafe).load(unsafe.context_id)
    finally:
        exact.database.engine.dispose()
        unsafe.database.engine.dispose()


def test_context_artifact_checksum_tamper_is_rejected(tmp_path: Path) -> None:
    context = _persist_task4_context(tmp_path)
    try:
        context.first_asset_path.write_text(
            context.first_asset_path.read_text(encoding="utf-8") + "\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="artifact checksum"):
            _repository(context).load(context.context_id)
    finally:
        context.database.engine.dispose()


def test_context_accepts_checksum_bound_security_identity_manifest(tmp_path: Path) -> None:
    context = _persist_task4_context(tmp_path, security_identity_manifest=True)
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.context_snapshot_id == context.context_id

        identity_path = context.authority_root / "security-identities.csv"
        identity_path.write_text(
            identity_path.read_text(encoding="utf-8").replace(",1000\n", ",9999\n", 1),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="artifact checksum"):
            _repository(context).load(context.context_id)
    finally:
        context.database.engine.dispose()


def test_v3_membership_partitions_are_checksum_bound_to_market_authority(tmp_path: Path) -> None:
    valid = _persist_task4_context(tmp_path / "valid", membership_schema_v3=True)
    mismatched = _persist_task4_context(
        tmp_path / "mismatched",
        membership_schema_v3=True,
        matching_market_partitions=False,
    )
    try:
        assert _repository(valid).load(valid.context_id).context_snapshot_id == valid.context_id
        with pytest.raises(ValueError, match="partition"):
            _repository(mismatched).load(mismatched.context_id)

        membership_path = valid.authority_root / "development-membership.json"
        membership_path.write_text(
            membership_path.read_text(encoding="utf-8").replace(
                '"warmup_sessions"',
                '"tampered_warmup_sessions"',
                1,
            ),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="artifact checksum"):
            _repository(valid).load(valid.context_id)
    finally:
        valid.database.engine.dispose()
        mismatched.database.engine.dispose()


def test_context_vwap_artifact_cannot_unlock_without_provider_receipt(tmp_path: Path) -> None:
    allowlisted_label = _persist_task4_context(
        tmp_path / "allowlisted-label",
        vwap_artifact_provider="polygon-sip-vwap",
    )
    arbitrary_label = _persist_task4_context(
        tmp_path / "arbitrary-label",
        vwap_artifact_provider="forged-provider",
    )
    try:
        allowlisted = _repository(allowlisted_label).load(allowlisted_label.context_id)
        arbitrary = _repository(arbitrary_label).load(arbitrary_label.context_id)

        assert allowlisted.bars.has_vwap is False
        assert arbitrary.bars.has_vwap is False
    finally:
        allowlisted_label.database.engine.dispose()
        arbitrary_label.database.engine.dispose()


def test_provider_unavailable_states_remain_typed_without_unlocking_evidence(
    tmp_path: Path,
) -> None:
    context = _persist_task4_context(
        tmp_path,
        vwap_unavailable_reason="evidence_entitlement_unavailable",
        corporate_unavailable_reason="corporate_action_sources_disagree",
    )
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.status == "unavailable"
        assert bundle.reason_code == "corporate_action_evidence_unavailable"
        assert bundle.bars.has_vwap is False
    finally:
        context.database.engine.dispose()


def test_repository_owned_alpaca_sip_receipt_unlocks_exact_vwap_rows(tmp_path: Path) -> None:
    context = _persist_task4_context(tmp_path, repository_owned_vwap=True)
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.bars.has_vwap is True
        assert {record.vwap_provider for record in bundle.bars.records} == {"alpaca-sip-vwap"}
    finally:
        context.database.engine.dispose()


def test_context_receipt_reference_cannot_survive_raw_page_tampering(tmp_path: Path) -> None:
    context = _persist_task4_context(tmp_path, repository_owned_vwap=True)
    repository = MarketEvidenceRepository(
        context.database, MarketEvidenceStore(context.context_root.parent)
    )
    manifest = json.loads((context.authority_root / "manifest.json").read_text())
    exact_id = manifest["market_data"]["vwap_receipt_id"]
    repository.receipt_path(exact_id).with_name("page-0001.json").write_bytes(b"tampered")
    try:
        with pytest.raises(ValueError, match="VWAP evidence authority"):
            _repository(context).load(context.context_id)
    finally:
        context.database.engine.dispose()


def test_repository_owned_dual_source_corporate_actions_unlock_formal_action(
    tmp_path: Path,
) -> None:
    context = _persist_task4_context(
        tmp_path,
        complete_backtest_evidence=True,
        repository_owned_corporate_actions=True,
    )
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.status == "completed"
        assert bundle.bars.corporate_actions.status == "complete"
        assert len(bundle.bars.corporate_actions.actions) == 1
        action = bundle.bars.corporate_actions.actions[0]
        assert action.ticker == "A"
        assert action.kind == "split"
        assert action.ratio == 2.0
    finally:
        context.database.engine.dispose()


def test_repository_owned_primary_dividend_round_trips_without_fabricated_dates(
    tmp_path: Path,
) -> None:
    context = _persist_task4_context(
        tmp_path,
        complete_backtest_evidence=True,
        repository_owned_corporate_actions_v2=True,
    )
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.status == "completed"
        assert bundle.bars.corporate_actions.source == "alpaca-twelve-corporate-actions-v2"
        assert len(bundle.bars.corporate_actions.actions) == 1
        action = bundle.bars.corporate_actions.actions[0]
        assert action.ticker == "A"
        assert action.kind == "cash_dividend"
        assert action.cash_per_share == 0.25
        assert action.record_session is None
    finally:
        context.database.engine.dispose()


def test_repository_owned_dual_source_dividend_round_trips_as_formal_v3(
    tmp_path: Path,
) -> None:
    context = _persist_task4_context(
        tmp_path,
        complete_backtest_evidence=True,
        repository_owned_corporate_actions_v3=True,
    )
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.status == "completed"
        assert bundle.bars.corporate_actions.source == "alpaca-massive-twelve-corporate-actions-v3"
        assert len(bundle.bars.corporate_actions.actions) == 1
        action = bundle.bars.corporate_actions.actions[0]
        assert action.ticker == "A"
        assert action.kind == "cash_dividend"
        assert action.cash_per_share == 0.25
    finally:
        context.database.engine.dispose()


def test_repository_owned_primary_split_round_trips_without_optional_twelve(
    tmp_path: Path,
) -> None:
    context = _persist_task4_context(
        tmp_path,
        complete_backtest_evidence=True,
        repository_owned_corporate_actions_v2_split=True,
    )
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.status == "completed"
        assert bundle.bars.corporate_actions.source == "alpaca-twelve-corporate-actions-v2"
        assert len(bundle.bars.corporate_actions.actions) == 1
        action = bundle.bars.corporate_actions.actions[0]
        assert action.ticker == "A"
        assert action.kind == "split"
        assert action.ratio == 2.0
    finally:
        context.database.engine.dispose()


def test_snapshot_database_dataset_checksum_and_manifest_identity_are_both_verified(
    tmp_path: Path,
) -> None:
    context = _persist_task4_context(
        tmp_path,
        complete_backtest_evidence=True,
        persisted_snapshot_checksum="d" * 64,
    )
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.status == "completed"
        assert (
            bundle.bars.snapshot_checksum
            == json.loads(
                (
                    context.context_root.parent / "snapshots/live/snapshot-live-task4/manifest.json"
                ).read_text()
            )["checksum"]
        )
    finally:
        context.database.engine.dispose()


def test_context_cutoff_preserves_exact_hidden_source_holdout(tmp_path: Path) -> None:
    calendar = TradingCalendar()
    source_sessions = [date(2019, 1, 2)]
    while len(source_sessions) < 1600:
        source_sessions.append(calendar.next_session(source_sessions[-1]))
    context_end = source_sessions[-(FACTOR_PROMOTION_V1.holdout_sessions + 1)]
    context = _persist_task4_context(
        tmp_path,
        evidence_start=source_sessions[0],
        evidence_end=source_sessions[-1],
        context_evidence_end=context_end,
    )
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.mode == "live"
        assert bundle.bars.records[-1].session == context_end
    finally:
        context.database.engine.dispose()


def test_exploration_redaction_uses_corporate_action_ex_session(tmp_path: Path) -> None:
    context = _persist_task4_context(
        tmp_path,
        evidence_start=date(2023, 1, 3),
        evidence_end=date(2027, 7, 2),
        repository_owned_corporate_actions_v2=True,
    )
    try:
        bundle = _repository(context).load_exploration(context.context_id)

        assert bundle.bars.corporate_actions.status == "complete"
        assert bundle.bars.corporate_actions.actions
        assert all(
            action.ex_session <= bundle.bars.records[-1].session
            for action in bundle.bars.corporate_actions.actions
        )
    finally:
        context.database.engine.dispose()


@pytest.mark.parametrize(
    ("kwargs", "message"),
    (
        ({"persisted_source_latest_session": date(2026, 7, 6)}, "cutoff"),
        ({"persisted_source_created_offset": timedelta(seconds=2)}, "created_at"),
        ({"persisted_context_created_offset": timedelta(microseconds=1)}, "created_at"),
        ({"persisted_run_created_offset": timedelta(seconds=1)}, "created_at"),
        ({"persisted_run_state": "running"}, "state"),
        ({"persisted_source_state": "stale"}, "state"),
    ),
)
def test_persisted_as_of_authority_must_match_exact_context_cutoff(
    tmp_path: Path,
    kwargs: dict[str, object],
    message: str,
) -> None:
    context = _persist_task4_context(tmp_path, **kwargs)  # type: ignore[arg-type]
    try:
        with pytest.raises(ValueError, match=message):
            _repository(context).load(context.context_id)
    finally:
        context.database.engine.dispose()


def test_complete_db_bound_backtest_evidence_runs_end_to_end(tmp_path: Path) -> None:
    context = _persist_task4_context(
        tmp_path,
        complete_backtest_evidence=True,
        vwap_artifact_provider="polygon-sip-vwap",
    )
    try:
        bundle = _repository(context).load(context.context_id)
        signal = date(2026, 6, 26)
        scores = pd.DataFrame(
            [
                {
                    "session": signal,
                    "ticker": ticker,
                    "available_at": TradingCalendar()
                    ._calendar.session_close(pd.Timestamp(signal))  # noqa: SLF001
                    .to_pydatetime(),
                    "quality": float(10 - index),
                    "risk": float(index),
                }
                for index, ticker in enumerate(tuple("ABCDE"))
            ]
        )
        strategy = StrategyRecipe.create(
            factors=(StrategyFactor("quality", 0.6, 1), StrategyFactor("risk", 0.4, -1)),
            target_size=5,
            rebalance_rule="weekly",
            hard_risk_policy_id="northstar-hard-risk-v1",
        )

        result = PortfolioBacktester().run(
            strategy=strategy,
            factor_scores=scores,
            evidence=bundle,
            scenario=ExecutionScenario.next_open(cost_bps=0),
            initial_cash=100_000,
            simulation_bounds=SimulationBounds(date(2026, 6, 29), date(2026, 6, 29)),
        )
        vwap_result = PortfolioBacktester().run(
            strategy=strategy,
            factor_scores=scores,
            evidence=bundle,
            scenario=ExecutionScenario.next_vwap(cost_bps=0),
            initial_cash=100_000,
            simulation_bounds=SimulationBounds(date(2026, 6, 29), date(2026, 6, 29)),
        )

        assert bundle.status == "completed"
        assert bundle.bars.has_vwap is False
        assert {name for name, _ in bundle.benchmarks} == {"SPY", "QQQ", "formal_strategy"}
        assert result.status == "completed"
        assert result.trades
        assert vwap_result.status == "unavailable"
        assert vwap_result.reason_code == "provider_vwap_unavailable"
        assert vwap_result.trades == ()
        assert {name for name, _ in result.benchmarks} == {
            "SPY",
            "QQQ",
            "equal_weight_universe",
            "formal_strategy",
        }
    finally:
        context.database.engine.dispose()


def test_complete_corporate_actions_with_missing_benchmarks_is_typed_unavailable(
    tmp_path: Path,
) -> None:
    context = _persist_task4_context(
        tmp_path,
        complete_corporate_action_evidence=True,
    )
    try:
        bundle = _repository(context).load(context.context_id)

        assert bundle.bars.corporate_actions.status == "complete"
        assert bundle.status == "unavailable"
        assert bundle.reason_code == "benchmark_evidence_unavailable"
        assert {name for name, _ in bundle.benchmarks} == {"SPY"}
    finally:
        context.database.engine.dispose()


@pytest.mark.parametrize(
    ("kwargs", "message"),
    (
        ({"context_mode": "demo"}, "LIVE"),
        ({"dataset_provider": "forged-provider"}, "provider"),
        ({"fake_vwap_columns": True}, "VWAP"),
        ({"artifact_after_cutoff": True}, "cutoff"),
        ({"source_checksum": "f" * 64}, "source snapshot identity"),
    ),
)
def test_context_mode_provider_vwap_and_cutoff_forgery_are_rejected(
    tmp_path: Path,
    kwargs: dict[str, object],
    message: str,
) -> None:
    context = _persist_task4_context(tmp_path, **kwargs)  # type: ignore[arg-type]
    try:
        with pytest.raises(ValueError, match=message):
            _repository(context).load(context.context_id)
    finally:
        context.database.engine.dispose()
