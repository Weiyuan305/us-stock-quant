# ruff: noqa: E402
from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select

BACKEND_ROOT = Path(__file__).parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.authority_fixtures import (
    FakeAuthoritativeMarketData,
    FakeSecEvidenceProvider,
    make_authoritative_coordinator,
)
from us_stock_quant.application.container import Container
from us_stock_quant.application.market_reconciliation import MarketEvidenceReconciler
from us_stock_quant.domain.market_evidence import (
    EvidenceRequest,
    MarketEvidenceRow,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.alpaca_sip_provider import (
    CapturedEvidence,
    CapturedPage,
)
from us_stock_quant.infrastructure.data_authority_repositories import (
    DataAuthorityRepository,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import (
    MarketEvidenceRepository,
)
from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore
from us_stock_quant.infrastructure.orm import DataSnapshotORM, MarketEvidenceReceiptORM
from us_stock_quant.infrastructure.sec_provider import SecEvidenceBundle, SecEvidenceGap
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore

ROOT = Path(__file__).parents[3]
SCRIPT = ROOT / "scripts" / "verify-live-data-authority.py"
PYTHON = Path(__file__).parents[3] / "backend" / ".venv" / "bin" / "python"
if not PYTHON.exists():
    PYTHON = Path(__import__("sys").executable)

EXPECTED_FIELDS = {
    "authority_manifest_checksums",
    "as_of",
    "formal_data_available",
    "latest_session",
    "provider_receipts",
    "reconciliation",
    "sec_point_in_time",
    "universe_coverage",
    "symbol_exclusions",
}


def _receipt(provider: str, dataset: str) -> dict[str, object]:
    identity = canonical_checksum({"receipt": provider, "dataset": dataset})
    receipt: dict[str, object] = {
        "provider": provider,
        "dataset": dataset,
        "evidence_ids": [identity],
        "content_checksum": canonical_checksum({"content": provider, "dataset": dataset}),
        "row_count": 0 if dataset == "us_equity_corporate_actions" else 1,
        "grant_expires_at": "2099-01-01T00:00:00+00:00",
        "license_attestation_id": canonical_checksum({"license": provider}),
        "terms_checksum": canonical_checksum({"terms": provider}),
        "receipt_checksum": identity,
        "parser_version": "report-fixture-v2",
        "received_at": "2026-08-27T11:59:00+00:00",
        "latest_available_at": "2026-08-27T11:58:00+00:00",
        "verified": True,
    }
    if provider == "massive_bars":
        receipt.update(
            {
                "coverage_start": "2024-08-28",
                "coverage_end": "2026-08-26",
                "symbol_count": 62,
            }
        )
    return receipt


def _report() -> dict[str, object]:
    sources = (
        ("alpaca_sip", "us_equity_daily_bars"),
        ("massive_bars", "us_equity_daily_bars"),
        ("alpaca_corporate_actions", "us_equity_corporate_actions"),
        ("massive_corporate_actions", "us_equity_corporate_actions"),
        ("nasdaq_trader", "us_equity_listings"),
        ("sec_edgar", "company_facts"),
        ("wikimedia_sp500", "historical_membership"),
        ("us_treasury", "daily_rates"),
    )
    return {
        "authority_manifest_checksums": {
            "historical_backtest": "a" * 64,
            "live_decision": "b" * 64,
        },
        "as_of": "2026-08-27T12:00:00+00:00",
        "formal_data_available": True,
        "latest_session": "2026-08-26",
        "provider_receipts": {
            f"{provider}/{dataset}": _receipt(provider, dataset) for provider, dataset in sources
        },
        "reconciliation": {
            "coverage_ratio": 1.0,
            "maximum_difference": 0.0,
            "checksum": "c" * 64,
            "verified": True,
        },
        "sec_point_in_time": {
            "fact_count": 1,
            "max_available_at": "2026-08-27T11:59:00+00:00",
            "no_future_facts": True,
            "content_checksum": "d" * 64,
            "gaps": [],
            "verified": True,
        },
        "universe_coverage": {
            "expected_pairs": 2,
            "available_pairs": 2,
            "ratio": 1.0,
            "exited_tickers": ["OLD"],
            "missing_pairs": 0,
        },
        "symbol_exclusions": [],
    }


def _run(tmp_path: Path, report: dict[str, object]) -> subprocess.CompletedProcess[str]:
    fixture = tmp_path / "authority.json"
    fixture.write_text(json.dumps(report), encoding="utf-8")
    return subprocess.run(
        [str(PYTHON), str(SCRIPT), "--report-json", str(fixture)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
    )


class _CapturedProvider:
    def __init__(
        self,
        request: EvidenceRequest,
        rows: tuple[MarketEvidenceRow, ...],
        received_at: datetime,
    ) -> None:
        self.request = request
        self.rows = rows
        self.received_at = received_at

    def fetch(self, request: EvidenceRequest) -> CapturedEvidence:
        assert request == self.request
        return CapturedEvidence(
            request=request,
            pages=(CapturedPage.from_bytes(1, request.checksum.encode()),),
            rows=self.rows,
            received_at=self.received_at,
            parser_version="runtime-verifier-fixture-v1",
        )


def _market_rows(frame: pd.DataFrame, observed: datetime) -> tuple[MarketEvidenceRow, ...]:
    return tuple(
        MarketEvidenceRow.daily_bar(
            session=pd.Timestamp(row.session).date(),
            ticker=str(row.ticker),
            open=float(row.open),
            high=float(row.high),
            low=float(row.low),
            close=float(row.close),
            volume=float(row.volume),
            trade_count=int(row.trade_count),
            vwap=float(row.vwap),
            available_at=observed,
        )
        for row in frame.itertuples(index=False)
    )


class _ReceiptBackedMarketData:
    def __init__(
        self,
        repository: MarketEvidenceRepository,
    ) -> None:
        self.repository = repository
        self.base = FakeAuthoritativeMarketData()

    def build(self, **kwargs):  # type: ignore[no-untyped-def]
        result = self.base.build(**kwargs)
        observed = kwargs["as_of"]
        symbols = tuple(kwargs["symbols"])
        verification_symbols = tuple(kwargs["verification_symbols"])
        start = kwargs["start"]
        end = kwargs["end"]
        rows = _market_rows(result.bars, observed)
        primary_request = EvidenceRequest.sip_daily_bars(symbols, start, end)
        primary = self.repository.capture(
            primary_request,
            _CapturedProvider(primary_request, rows, observed),
        )
        primary_adjusted_request = EvidenceRequest.sip_daily_bars(
            symbols,
            start,
            end,
            adjustment="all",
        )
        primary_adjusted = self.repository.capture(
            primary_adjusted_request,
            _CapturedProvider(primary_adjusted_request, rows, observed),
        )
        secondary_rows = tuple(
            row
            for row in rows
            if row.ticker in set(verification_symbols)
            and row.session >= result.secondary_coverage_start
        )
        secondary_request = EvidenceRequest.massive_daily_bars(
            verification_symbols,
            result.secondary_coverage_start,
            result.secondary_coverage_end,
        )
        secondary = self.repository.capture(
            secondary_request,
            _CapturedProvider(secondary_request, secondary_rows, observed),
        )
        primary_reconciliation = pd.DataFrame(
            [
                {
                    "ticker": row.ticker,
                    "session": row.session,
                    "open": row.open,
                    "high": row.high,
                    "low": row.low,
                    "close": row.close,
                    "volume": row.volume,
                    "currency": "USD",
                    "adjustment": "raw",
                    "receipt_id": primary.id,
                }
                for row in rows
            ]
        )
        secondary_frame = pd.DataFrame(
            [
                {
                    "ticker": row.ticker,
                    "session": row.session,
                    "open": row.open,
                    "high": row.high,
                    "low": row.low,
                    "close": row.close,
                    "volume": row.volume,
                    "currency": "USD",
                    "adjustment": "raw",
                    "receipt_id": secondary.id,
                }
                for row in secondary_rows
            ]
        )
        primary_reconciliation = primary_reconciliation.loc[
            primary_reconciliation["ticker"].isin(verification_symbols)
            & primary_reconciliation["session"].ge(result.secondary_coverage_start)
        ].reset_index(drop=True)
        reconciliation = MarketEvidenceReconciler().reconcile(
            primary_reconciliation,
            secondary_frame,
        )
        action_receipts = []
        for action_provider in (
            "alpaca_corporate_actions",
            "massive_corporate_actions",
        ):
            request = EvidenceRequest.corporate_actions(action_provider, symbols, start, end)
            action_payload = (
                {"status": "OK", "results": []}
                if action_provider == "massive_corporate_actions"
                else {"corporate_actions": {}, "next_page_token": None}
            )
            action_page = json.dumps(
                action_payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
            capture = SimpleNamespace(
                request=request,
                pages=(CapturedPage.from_bytes(1, action_page),),
                received_at=observed
                - timedelta(minutes=5 if action_provider == "alpaca_corporate_actions" else 2),
                parser_version="runtime-verifier-actions-v1",
            )
            action_receipts.append((action_provider, self.repository.capture_raw(capture)))
        bars = result.bars.copy()
        bars["receipt_id"] = primary.id
        return replace(
            result,
            bars=bars,
            primary_receipt_id=primary.id,
            primary_raw_checksum=canonical_checksum(list(primary.page_checksums)),
            primary_parser_version=primary.parser_version,
            primary_received_at=primary.received_at,
            primary_content_checksum=primary.content_checksum,
            primary_row_count=len(rows),
            primary_latest_available_at=observed,
            primary_adjusted_receipt_id=primary_adjusted.id,
            primary_adjusted_raw_checksum=canonical_checksum(list(primary_adjusted.page_checksums)),
            primary_adjusted_parser_version=primary_adjusted.parser_version,
            primary_adjusted_received_at=primary_adjusted.received_at,
            primary_adjusted_content_checksum=primary_adjusted.content_checksum,
            primary_adjusted_row_count=len(rows),
            primary_adjusted_latest_available_at=observed,
            secondary_provider="massive_bars",
            secondary_receipt_id=secondary.id,
            secondary_receipt_ids=(secondary.id,),
            secondary_raw_checksum=canonical_checksum(list(secondary.page_checksums)),
            secondary_parser_version=secondary.parser_version,
            secondary_received_at=secondary.received_at,
            secondary_content_checksum=secondary.content_checksum,
            secondary_row_count=len(secondary_rows),
            secondary_latest_available_at=observed,
            secondary_symbol_count=len(verification_symbols),
            reconciliation=reconciliation,
            corporate_action_receipt_ids=tuple(
                receipt.id for _provider, receipt in action_receipts
            ),
            corporate_action_receipts=tuple(
                (provider, receipt.id) for provider, receipt in action_receipts
            ),
            corporate_action_content_checksums=tuple(
                (provider, receipt.content_checksum) for provider, receipt in action_receipts
            ),
            corporate_action_raw_checksums=tuple(
                (provider, canonical_checksum(list(receipt.page_checksums)))
                for provider, receipt in action_receipts
            ),
            corporate_action_parser_versions=tuple(
                (provider, receipt.parser_version) for provider, receipt in action_receipts
            ),
            corporate_action_row_counts=tuple(
                (provider, 0) for provider, _receipt in action_receipts
            ),
            corporate_action_received_times=tuple(
                (provider, receipt.received_at) for provider, receipt in action_receipts
            ),
            evidence_as_of=observed,
        )


def _runtime_with_authority(
    tmp_path: Path,
    *,
    sec_gaps: tuple[SecEvidenceGap, ...] = (),
) -> Path:
    runtime = tmp_path / "runtime"
    database = Database.from_path(runtime / "quant.sqlite3")
    database.initialize()
    store = SnapshotStore(runtime / "snapshots")
    market_repository = MarketEvidenceRepository(database, MarketEvidenceStore(runtime))
    coordinator = make_authoritative_coordinator(
        database,
        store,
        runtime,
        ROOT,
        market_data=_ReceiptBackedMarketData(
            market_repository,
        ),  # type: ignore[arg-type]
        sec_provider=FakeSecEvidenceProvider(gaps=sec_gaps),
        clock=lambda: datetime.now(UTC),
    )
    candidate = coordinator.stage(years=2)
    manifest = store.materialize(candidate.staged)
    created_at = datetime.fromisoformat(manifest["created_at"]).astimezone(UTC)
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id=candidate.snapshot.id,
                mode=DataMode.LIVE.value,
                state=candidate.snapshot.state.value,
                latest_session=candidate.snapshot.latest_session,
                manifest_json=manifest,
                checksum=candidate.checksum,
                active=True,
                created_at=created_at,
            )
        )
        session.flush()
        authority_repository = DataAuthorityRepository()
        for authority in candidate.authorities:
            authority_repository.add(
                session,
                snapshot_id=candidate.snapshot.id,
                manifest=authority,
                created_at=created_at,
            )
    return runtime


def test_runtime_verifier_reads_persisted_snapshot_and_raw_receipts(tmp_path: Path) -> None:
    runtime = _runtime_with_authority(tmp_path)

    result = subprocess.run(
        [str(PYTHON), str(SCRIPT), "--runtime", str(runtime)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert set(report) == EXPECTED_FIELDS
    assert report["formal_data_available"] is True
    assert set(report["provider_receipts"]) == {
        "alpaca_sip/us_equity_daily_bars",
        "massive_bars/us_equity_daily_bars",
        "alpaca_corporate_actions/us_equity_corporate_actions",
        "massive_corporate_actions/us_equity_corporate_actions",
        "nasdaq_trader/us_equity_listings",
        "sec_edgar/company_facts",
        "wikimedia_sp500/historical_membership",
        "us_treasury/daily_rates",
    }


def test_runtime_verifier_checks_full_sec_evidence_before_universe_projection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = FakeSecEvidenceProvider.fundamentals_with_evidence

    def with_extra_company(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        bundle = original(self, *args, **kwargs)
        extra = bundle.fundamentals.iloc[:1].copy()
        extra["ticker"] = "EXTRA"
        full = pd.concat([extra, bundle.fundamentals.iloc[::-1]], ignore_index=True)
        return SecEvidenceBundle.create(
            full, bundle.facts, bundle.pages, bundle.received_at, gaps=bundle.gaps
        )

    monkeypatch.setattr(FakeSecEvidenceProvider, "fundamentals_with_evidence", with_extra_company)
    runtime = _runtime_with_authority(tmp_path)
    store = SnapshotStore(runtime / "snapshots")
    database = Database.from_path(runtime / "quant.sqlite3")
    with database.session_factory() as session:
        row = session.scalar(select(DataSnapshotORM).where(DataSnapshotORM.active.is_(True)))
        assert row is not None
        manifest = store.manifest_for(DataMode.LIVE, row.id)
    source = store.read_frame(manifest, "sec_fundamentals")
    projected = store.read_frame(manifest, "fundamentals")
    assert "EXTRA" in set(source["ticker"])
    assert "EXTRA" not in set(projected["ticker"])
    result = subprocess.run(
        [str(PYTHON), str(SCRIPT), "--runtime", str(runtime)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_sec_projection_verifier_rejects_changed_projected_value() -> None:
    verifier = _verifier_module()
    source = pd.DataFrame(
        [
            {
                "ticker": "EXTRA",
                "provider": "sec-edgar",
                "factor_coverage": 1.0,
                "earnings_yield": 0.1,
            },
            {
                "ticker": "AAPL",
                "provider": "sec-edgar",
                "factor_coverage": 1.0,
                "earnings_yield": 0.02,
            },
        ]
    )
    projected = source.iloc[1:].reset_index(drop=True)
    projected.loc[0, "earnings_yield"] = 0.2
    with pytest.raises(verifier.IntegrityFailure, match="SEC fundamentals projection"):
        verifier._verify_sec_fundamentals(
            source=source,
            projected=projected,
            tickers=["AAPL"],
            checksum=verifier.sec_frame_checksum(source),
        )


def test_receipt_time_repair_appends_verified_snapshot_and_preserves_original(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_build = _ReceiptBackedMarketData.build

    def old_timestamp_bug(self, **kwargs):  # type: ignore[no-untyped-def]
        result = original_build(self, **kwargs)
        return replace(
            result,
            corporate_action_received_times=tuple(
                (provider, result.evidence_as_of)
                for provider, _time in result.corporate_action_received_times
            ),
        )

    monkeypatch.setattr(_ReceiptBackedMarketData, "build", old_timestamp_bug)
    runtime = _runtime_with_authority(tmp_path)
    verifier = _verifier_module()
    with pytest.raises(verifier.IntegrityFailure, match="aggregate receipt"):
        verifier._runtime_report(runtime, now=datetime.now(UTC))
    script = ROOT / "scripts" / "repair-corporate-action-receipt-times.py"
    spec = importlib.util.spec_from_file_location("repair_action_times", script)
    assert spec is not None and spec.loader is not None
    repair_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(repair_module)
    container = Container.for_demo(runtime)
    try:
        with container.database.session_factory() as session:
            before = session.scalar(select(DataSnapshotORM).where(DataSnapshotORM.active.is_(True)))
            assert before is not None
            old_id, old_manifest = before.id, deepcopy(before.manifest_json)
        new_id = repair_module.repair(container, runtime, old_id)
        assert new_id != old_id
        report = verifier._runtime_report(runtime, now=datetime.now(UTC))
        assert report["formal_data_available"] is True
        with container.database.session_factory() as session:
            old = session.get(DataSnapshotORM, old_id)
            new = session.get(DataSnapshotORM, new_id)
            assert old is not None and new is not None
            assert old.manifest_json == old_manifest
            assert old.active is False and new.active is True
            assert (
                new.manifest_json["metadata"]["authority_correction"]["source_snapshot_id"]
                == old_id
            )
    finally:
        container.close()


def test_runtime_verifier_audits_historical_sec_404_without_blocking_live_data(
    tmp_path: Path,
) -> None:
    observed = datetime.now(UTC)
    gap = SecEvidenceGap.create(1_132_979, ("AAPL",), 404, observed)
    runtime = _runtime_with_authority(tmp_path, sec_gaps=(gap,))

    result = subprocess.run(
        [str(PYTHON), str(SCRIPT), "--runtime", str(runtime)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["sec_point_in_time"]["gaps"] == [
        {
            "cik": 1_132_979,
            "code": "sec_historical_company_facts_not_found",
            "received_at": observed.isoformat(),
            "status_code": 404,
            "tickers": ["AAPL"],
        }
    ]
    assert {(item["ticker"], item["code"]) for item in report["symbol_exclusions"]} >= {
        ("AAPL", "sec_historical_company_facts_not_found")
    }


def test_runtime_verifier_rejects_tampered_sec_raw_evidence(tmp_path: Path) -> None:
    runtime = _runtime_with_authority(tmp_path)
    page = next((runtime / "sec-evidence").glob("*/page-0001.json"))
    page.write_bytes(b"tampered")

    result = subprocess.run(
        [str(PYTHON), str(SCRIPT), "--runtime", str(runtime)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
    )

    assert result.returncode == 3
    assert json.loads(result.stdout)["formal_data_available"] is False
    assert "tampered" not in result.stdout


def test_runtime_verifier_rejects_tampered_massive_raw_evidence(tmp_path: Path) -> None:
    runtime = _runtime_with_authority(tmp_path)
    database = Database.from_path(runtime / "quant.sqlite3")
    with database.session_factory() as session:
        receipt = session.scalar(
            select(MarketEvidenceReceiptORM).where(
                MarketEvidenceReceiptORM.provider == "massive_bars"
            )
        )
    assert receipt is not None
    page = runtime / receipt.relative_path / "page-0001.json"
    page.write_bytes(b"tampered")

    result = subprocess.run(
        [str(PYTHON), str(SCRIPT), "--runtime", str(runtime)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
    )

    assert result.returncode == 3
    assert json.loads(result.stdout)["formal_data_available"] is False
    assert "tampered" not in result.stdout


def _verifier_module():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("verify_live_data_authority", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_market_receipt_verification_reads_the_persisted_request() -> None:
    verifier = _verifier_module()
    receipt_ids = {"raw": "a" * 64, "all": "e" * 64}
    content_checksums = {"raw": "b" * 64, "all": "f" * 64}
    page_checksums = {"raw": "d" * 64, "all": "1" * 64}

    class Repository:
        def receipt(self, observed_id: str):  # type: ignore[no-untyped-def]
            adjustment = next(
                key for key, receipt_id in receipt_ids.items() if receipt_id == observed_id
            )
            return SimpleNamespace(
                content_checksum=content_checksums[adjustment],
                page_checksums=(page_checksums[adjustment],),
                parser_version="fixture-v1",
                received_at=datetime(2026, 8, 27, 12, tzinfo=UTC),
                row_checksums=("c" * 64,),
            )

        def request(self, observed_id: str):  # type: ignore[no-untyped-def]
            adjustment = next(
                key for key, receipt_id in receipt_ids.items() if receipt_id == observed_id
            )
            return SimpleNamespace(
                provider="alpaca_sip",
                kind="daily_bars",
                symbols=("AAPL",),
                start=date(2025, 1, 1),
                end=date(2026, 1, 1),
                adjustment=adjustment,
            )

        def verify(self, observed_id: str) -> None:
            assert observed_id in receipt_ids.values()

    source = SimpleNamespace(
        grant=SimpleNamespace(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
        ),
        evidence_ids=tuple(receipt_ids.values()),
        content_checksum=canonical_checksum(
            {
                "raw": content_checksums["raw"],
                "all_adjusted": content_checksums["all"],
            }
        ),
        row_count=2,
    )
    aggregate = SimpleNamespace(
        raw_sha256=canonical_checksum(
            {
                "raw": canonical_checksum([page_checksums["raw"]]),
                "all_adjusted": canonical_checksum([page_checksums["all"]]),
            }
        ),
        parser_version="alpaca-sip-raw-all-v1",
        received_at=datetime(2026, 8, 27, 12, tzinfo=UTC),
        coverage_start=date(2025, 1, 1),
        coverage_end=date(2026, 1, 1),
    )

    assert (
        verifier._verified_market_rows(
            source=source,
            aggregate=aggregate,
            market_repository=Repository(),
            database=None,
        )
        == 2
    )


def test_corporate_action_receipt_count_is_reparsed_from_immutable_pages() -> None:
    verifier = _verifier_module()
    receipt_id = "a" * 64
    content_checksum = "b" * 64
    payload = json.dumps(
        {
            "corporate_actions": {
                "forward_splits": [
                    {
                        "id": "split-1",
                        "symbol": "NVDA",
                        "process_date": "2024-05-30",
                        "ex_date": "2024-06-10",
                        "old_rate": "1",
                        "new_rate": "10",
                    }
                ]
            },
            "next_page_token": None,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()

    class Repository:
        def receipt(self, observed_id: str):  # type: ignore[no-untyped-def]
            assert observed_id == receipt_id
            return SimpleNamespace(
                content_checksum=content_checksum,
                page_checksums=(hashlib.sha256(payload).hexdigest(),),
                parser_version="alpaca-corporate-actions-v4",
                received_at=datetime(2026, 8, 27, 12, tzinfo=UTC),
                row_checksums=(),
            )

        def request(self, observed_id: str):  # type: ignore[no-untyped-def]
            assert observed_id == receipt_id
            return EvidenceRequest.corporate_actions(
                "alpaca_corporate_actions",
                ("NVDA",),
                date(2024, 5, 1),
                date(2024, 6, 30),
            )

        def verify(self, observed_id: str) -> None:
            assert observed_id == receipt_id

        def raw_pages(self, observed_id: str) -> tuple[bytes, ...]:
            assert observed_id == receipt_id
            return (payload,)

    source = SimpleNamespace(
        grant=SimpleNamespace(
            provider="alpaca_corporate_actions",
            dataset="us_equity_corporate_actions",
        ),
        evidence_ids=(receipt_id,),
        content_checksum=content_checksum,
        row_count=1,
    )
    aggregate = SimpleNamespace(
        raw_sha256=canonical_checksum([hashlib.sha256(payload).hexdigest()]),
        parser_version="alpaca-corporate-actions-v4",
        received_at=datetime(2026, 8, 27, 12, tzinfo=UTC),
        coverage_start=date(2024, 5, 1),
        coverage_end=date(2024, 6, 30),
    )

    assert (
        verifier._verified_market_rows(
            source=source,
            aggregate=aggregate,
            market_repository=Repository(),
            database=None,
        )
        == 1
    )


def test_realized_volatility_is_recomputed_from_spy_adjusted_close() -> None:
    verifier = _verifier_module()
    sessions = pd.date_range("2025-01-02", periods=300, freq="B").date
    close = 100 + np.arange(300) * 0.1 + np.sin(np.arange(300) / 7)
    bars = pd.DataFrame({"session": sessions, "ticker": "SPY", "adjusted_close": close})
    returns = np.log(pd.Series(close)).diff()
    rv20 = returns.rolling(20).std(ddof=1) * np.sqrt(252)
    percentile = rv20.rolling(252).apply(
        lambda values: float(pd.Series(values).rank(method="average", pct=True).iloc[-1]),
        raw=False,
    )
    market = pd.concat(
        [
            pd.DataFrame(
                {
                    "session": sessions,
                    "series": series,
                    "value": values,
                }
            ).dropna()
            for series, values in (
                ("SPY_RV20", rv20),
                ("SPY_RV20_PERCENTILE", percentile),
            )
        ],
        ignore_index=True,
    )
    verifier._verify_realized_volatility(bars=bars, market=market)

    market.loc[market.index[-1], "value"] += 0.01
    with pytest.raises(verifier.IntegrityFailure):
        verifier._verify_realized_volatility(bars=bars, market=market)


def test_derived_source_verification_recalculates_rows_and_frame_hash() -> None:
    verifier = _verifier_module()
    frame = pd.DataFrame([{"ticker": "AAPL"}, {"ticker": "MSFT"}])
    checksum = hashlib.sha256(
        pd.util.hash_pandas_object(frame, index=True).values.tobytes()
    ).hexdigest()
    source = SimpleNamespace(row_count=2, content_checksum=checksum)

    assert verifier._verified_derived_rows(source=source, frame=frame) == 2


def test_massive_scope_allows_only_formally_declared_excluded_symbols() -> None:
    verifier = _verifier_module()
    authority = SimpleNamespace(
        readiness=SimpleNamespace(eligible_symbols=("AAPL", "NVDA")),
        exclusions=(("COP", "corporate_action_unconfirmed"),),
        universe=SimpleNamespace(as_of=date(2026, 8, 27)),
    )
    request = SimpleNamespace(
        symbols=("AAPL", "NVDA", "SPY", "QQQ", "COP"),
        start=date(2024, 8, 28),
        end=date(2026, 8, 27),
    )

    assert verifier._massive_scope_matches_authority(request, authority) is True

    request.symbols = (*request.symbols, "UNDECLARED")
    assert verifier._massive_scope_matches_authority(request, authority) is False


def test_successful_redacted_report_has_exact_public_contract(tmp_path: Path) -> None:
    result = _run(tmp_path, _report())

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert set(payload) == EXPECTED_FIELDS
    assert payload["formal_data_available"] is True
    assert "secret" not in result.stdout.lower()
    assert "api_key" not in result.stdout.lower()


def test_declared_small_historical_gap_is_reported_without_hiding_formal_authority(
    tmp_path: Path,
) -> None:
    report = _report()
    report["universe_coverage"] = {
        "expected_pairs": 100,
        "available_pairs": 99,
        "ratio": 0.99,
        "exited_tickers": ["OLD"],
        "missing_pairs": 1,
    }
    report["symbol_exclusions"] = [
        {"ticker": "OLD", "code": "historical_price_coverage_incomplete"}
    ]

    result = _run(tmp_path, report)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["formal_data_available"] is True
    assert payload["universe_coverage"]["ratio"] == 0.99
    assert payload["symbol_exclusions"] == report["symbol_exclusions"]


def test_unmigrated_runtime_returns_stable_unavailable_report(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "snapshots").mkdir()
    with sqlite3.connect(runtime / "quant.sqlite3") as connection:
        connection.execute("CREATE TABLE legacy_only (id TEXT PRIMARY KEY)")

    result = subprocess.run(
        [str(PYTHON), str(SCRIPT), "--runtime", str(runtime)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
    )

    assert result.returncode == 4
    assert "Traceback" not in result.stderr
    assert json.loads(result.stdout) == {
        "authority_manifest_checksums": {},
        "as_of": None,
        "formal_data_available": False,
        "latest_session": None,
        "provider_receipts": {},
        "reconciliation": {},
        "sec_point_in_time": {},
        "universe_coverage": {},
        "symbol_exclusions": [],
    }


@pytest.mark.parametrize(
    ("mutate", "expected_code"),
    [
        (
            lambda value: value["provider_receipts"].update(
                {"demo/bars": _receipt("demo", "bars")}
            ),
            2,
        ),
        (
            lambda value: value["provider_receipts"].update(
                {"yahoo-finance-free/bars": _receipt("yahoo-finance-free", "bars")}
            ),
            2,
        ),
        (lambda value: value["provider_receipts"].pop("alpaca_sip/us_equity_daily_bars"), 2),
        (lambda value: value["provider_receipts"].pop("massive_bars/us_equity_daily_bars"), 2),
        (
            lambda value: value["provider_receipts"].update(
                {
                    "twelve_data_bars/us_equity_daily_bars": _receipt(
                        "twelve_data_bars", "us_equity_daily_bars"
                    )
                }
            ),
            2,
        ),
        (
            lambda value: value["provider_receipts"]["sec_edgar/company_facts"].update(
                {"grant_expires_at": "2020-01-01T00:00:00+00:00"}
            ),
            2,
        ),
        (
            lambda value: value["provider_receipts"]["massive_bars/us_equity_daily_bars"].update(
                {"coverage_start": "2023-08-27"}
            ),
            2,
        ),
        (lambda value: value.update({"formal_data_available": False}), 2),
        (
            lambda value: value["provider_receipts"]["alpaca_sip/us_equity_daily_bars"].update(
                {"row_count": 0}
            ),
            3,
        ),
        (
            lambda value: value["sec_point_in_time"].update(
                {
                    "max_available_at": "2026-08-28T00:00:00+00:00",
                    "no_future_facts": False,
                }
            ),
            3,
        ),
        (
            lambda value: value["universe_coverage"].update(
                {"available_pairs": 1, "ratio": 0.5, "missing_pairs": 1}
            ),
            2,
        ),
        (
            lambda value: value["authority_manifest_checksums"].update(
                {"live_decision": "not-a-checksum"}
            ),
            3,
        ),
        (lambda value: value.update({"api_key": "must-not-be-serialized"}), 3),
    ],
)
def test_report_failures_are_nonzero_and_redacted(
    tmp_path: Path,
    mutate,  # type: ignore[no-untyped-def]
    expected_code: int,
) -> None:
    report = deepcopy(_report())
    mutate(report)

    result = _run(tmp_path, report)

    assert result.returncode == expected_code
    payload = json.loads(result.stdout)
    assert set(payload) == EXPECTED_FIELDS
    assert payload["formal_data_available"] is False
    assert "must-not-be-serialized" not in result.stdout
