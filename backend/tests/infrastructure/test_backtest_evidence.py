from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import exchange_calendars as xcals
import pandas as pd
import pytest

from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import membership_frame
from us_stock_quant.infrastructure.backtest_evidence import (
    ResearchContextBacktestEvidenceRepository,
)
from us_stock_quant.infrastructure.database import Database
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
    context_mode: str = "live",
    dataset_provider: str = "northstar-live-cascade",
    fake_vwap_columns: bool = False,
    artifact_after_cutoff: bool = False,
    source_checksum: str | None = None,
    vwap_artifact_provider: str | None = None,
) -> _PersistedContext:
    runtime = tmp_path / "runtime"
    database = Database.from_path(runtime / "quant.sqlite3")
    database.initialize()
    snapshot_store = SnapshotStore(runtime / "snapshots")
    context_root = runtime / "quant-research"
    run_id = "quant-run-backtest-evidence"
    snapshot_id = "snapshot-live-task4"
    calendar = xcals.get_calendar("XNYS")
    sessions = tuple(
        item.date() for item in calendar.sessions_in_range(date(2026, 6, 1), date(2026, 7, 2))
    )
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
            for session in sessions
            for offset, ticker in enumerate(symbols)
        ]
    )
    market = pd.DataFrame(
        [
            {"session": session, "series": "SPY", "value": 500.0 + index}
            for index, session in enumerate(sessions)
        ]
    )
    universe = membership_frame(
        {sessions[0]: {*symbols, "SPY"}},
        source="fixture-index-history",
        version="2026-07-02",
        checksum="1" * 64,
    )
    staged = snapshot_store.stage(
        snapshot_id,
        DataMode.LIVE,
        {"bars": bars, "market": market, "universe_history": universe},
        {"provider": "northstar-live-cascade"},
    )
    source_manifest = snapshot_store.promote(staged)

    authority = context_root / "authorities" / run_id / "context"
    (authority / "ohlcv").mkdir(parents=True)
    (authority / "benchmarks").mkdir()
    membership_rows = [
        {"session": session.isoformat(), "symbols": list(symbols)} for session in sessions
    ]
    membership_manifest = {
        "schema_version": 1,
        "calendar": "XNYS",
        "first_session": sessions[0].isoformat(),
        "last_session": sessions[-1].isoformat(),
        "asset_union": list(symbols),
        "membership": membership_rows,
    }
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
    assets = []
    first_asset_path = authority / "ohlcv" / "A.csv"
    for symbol in symbols:
        source = bars.loc[bars["ticker"].eq(symbol)].sort_values("session", kind="stable")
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

    benchmark = pd.DataFrame({"date": market["session"].astype(str), "close": market["value"]})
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
    if vwap_artifact_provider is not None:
        vwap_root = authority / "vwap"
        vwap_root.mkdir()
        vwap = bars[["session", "ticker", "close"]].rename(columns={"close": "vwap"})
        vwap["vwap_provider"] = vwap_artifact_provider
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
        "corporate_action_evidence": {
            "status": "unavailable",
            "reason": "source_does_not_publish_point_in_time_actions",
        },
        "benchmark_source": "snapshot.market.SPY.adjusted_close",
        "membership_manifest": "development-membership.json",
    }
    if vwap_artifact_provider is not None:
        market_data["vwap_evidence"] = {
            "status": "complete",
            "artifact": "vwap/provider-vwap.csv",
            "provider": vwap_artifact_provider,
        }
    without_checksum = {
        "schema_version": 1,
        "mode": context_mode,
        "run_id": run_id,
        "created_at": datetime(2026, 7, 3, tzinfo=UTC).isoformat(),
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
    now = datetime(2026, 7, 3, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id=snapshot_id,
                mode="live",
                state="fresh",
                latest_session=sessions[-1],
                manifest_json=source_manifest,
                checksum=source_manifest["checksum"],
                active=True,
                created_at=now,
            )
        )
        session.add(
            QuantResearchRunORM(
                id=run_id,
                mode="live",
                question="Test exact repository evidence.",
                max_rounds=3,
                include_trading_reports=False,
                state="succeeded",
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
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id=context_id,
                run_id=run_id,
                checksum=context_checksum,
                relative_path=f"authorities/{run_id}/context/manifest.json",
                manifest_json=context_manifest,
                created_at=now,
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


def test_only_trusted_per_row_vwap_artifact_unlocks_vwap(tmp_path: Path) -> None:
    trusted = _persist_task4_context(
        tmp_path / "trusted",
        vwap_artifact_provider="polygon-sip-vwap",
    )
    forged = _persist_task4_context(
        tmp_path / "forged",
        vwap_artifact_provider="forged-provider",
    )
    try:
        bundle = _repository(trusted).load(trusted.context_id)
        assert bundle.bars.has_vwap is True
        assert {record.vwap_provider for record in bundle.bars.records} == {"polygon-sip-vwap"}
        assert all(record.vwap_available_at is not None for record in bundle.bars.records)
        with pytest.raises(ValueError, match="not trusted"):
            _repository(forged).load(forged.context_id)
    finally:
        trusted.database.engine.dispose()
        forged.database.engine.dispose()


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
