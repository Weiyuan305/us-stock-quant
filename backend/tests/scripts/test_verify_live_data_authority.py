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
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

BACKEND_ROOT = Path(__file__).parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.authority_fixtures import (
    FakeAuthoritativeMarketData,
    make_authoritative_coordinator,
)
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
from us_stock_quant.infrastructure.orm import DataSnapshotORM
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
    return {
        "provider": provider,
        "dataset": dataset,
        "evidence_ids": [canonical_checksum({"receipt": provider, "dataset": dataset})],
        "content_checksum": canonical_checksum({"content": provider, "dataset": dataset}),
        "row_count": 0 if dataset == "us_equity_corporate_actions" else 1,
        "grant_expires_at": "2099-01-01T00:00:00+00:00",
        "verified": True,
    }


def _report() -> dict[str, object]:
    sources = (
        ("alpaca_sip", "us_equity_daily_bars"),
        ("massive_bars", "us_equity_daily_bars"),
        ("cboe_indices", "us_index_daily_bars"),
        ("alpaca_corporate_actions", "us_equity_corporate_actions"),
        ("massive_corporate_actions", "us_equity_corporate_actions"),
        ("nasdaq_trader", "us_equity_listings"),
        ("sec_edgar", "company_facts"),
        ("sp500_reference", "historical_membership"),
        ("federal_reserve_fred", "daily_rates"),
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
    def __init__(self, repository: MarketEvidenceRepository) -> None:
        self.repository = repository
        self.base = FakeAuthoritativeMarketData()

    def build(self, **kwargs):  # type: ignore[no-untyped-def]
        result = self.base.build(**kwargs)
        observed = kwargs["as_of"]
        symbols = tuple(kwargs["symbols"])
        start = kwargs["start"]
        end = kwargs["end"]
        rows = _market_rows(result.bars, observed)
        primary_request = EvidenceRequest.sip_daily_bars(symbols, start, end)
        secondary_request = EvidenceRequest.massive_daily_bars(symbols, start, end)
        primary = self.repository.capture(
            primary_request,
            _CapturedProvider(primary_request, rows, observed),
        )
        secondary = self.repository.capture(
            secondary_request,
            _CapturedProvider(secondary_request, rows, observed),
        )
        action_receipts = []
        for provider in ("alpaca_corporate_actions", "massive_corporate_actions"):
            request = EvidenceRequest.corporate_actions(provider, symbols, start, end)
            capture = SimpleNamespace(
                request=request,
                pages=(CapturedPage.from_bytes(1, request.checksum.encode()),),
                received_at=observed,
                parser_version="runtime-verifier-actions-v1",
            )
            receipt = self.repository.capture_raw(capture)
            action_receipts.append((provider, receipt))
        bars = result.bars.copy()
        bars["receipt_id"] = primary.id
        return replace(
            result,
            bars=bars,
            primary_receipt_id=primary.id,
            primary_content_checksum=primary.content_checksum,
            primary_row_count=len(rows),
            primary_latest_available_at=observed,
            secondary_receipt_id=secondary.id,
            secondary_content_checksum=secondary.content_checksum,
            secondary_row_count=len(rows),
            secondary_latest_available_at=observed,
            corporate_action_receipt_ids=tuple(
                receipt.id for _provider, receipt in action_receipts
            ),
            corporate_action_receipts=tuple(
                (provider, receipt.id) for provider, receipt in action_receipts
            ),
            corporate_action_content_checksums=tuple(
                (provider, receipt.content_checksum) for provider, receipt in action_receipts
            ),
            corporate_action_row_counts=tuple(
                (provider, 0) for provider, _receipt in action_receipts
            ),
            evidence_as_of=observed,
        )

    def build_index(self, **kwargs):  # type: ignore[no-untyped-def]
        result = self.base.build_index(**kwargs)
        observed = kwargs["as_of"]
        request = EvidenceRequest.cboe_vix_daily_bars(kwargs["start"], kwargs["end"])
        frame = result.frame.rename(columns={"series": "ticker", "value": "close"}).copy()
        frame["ticker"] = "I:VIX"
        for column in ("open", "high", "low", "vwap"):
            frame[column] = frame["close"]
        frame["volume"] = 0.0
        frame["trade_count"] = 0
        rows = _market_rows(frame, observed)
        receipt = self.repository.capture(
            request,
            _CapturedProvider(request, rows, observed),
        )
        return replace(
            result,
            receipt_id=receipt.id,
            content_checksum=receipt.content_checksum,
            row_count=len(rows),
            latest_available_at=observed,
            evidence_as_of=observed,
        )


def _runtime_with_authority(tmp_path: Path) -> Path:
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
        market_data=_ReceiptBackedMarketData(market_repository),  # type: ignore[arg-type]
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
        "cboe_indices/us_index_daily_bars",
        "alpaca_corporate_actions/us_equity_corporate_actions",
        "massive_corporate_actions/us_equity_corporate_actions",
        "nasdaq_trader/us_equity_listings",
        "sec_edgar/company_facts",
        "sp500_reference/historical_membership",
        "federal_reserve_fred/daily_rates",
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


def _verifier_module():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("verify_live_data_authority", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_market_receipt_verification_reads_the_persisted_request() -> None:
    verifier = _verifier_module()
    receipt_id = "a" * 64
    content_checksum = "b" * 64

    class Repository:
        def receipt(self, observed_id: str):  # type: ignore[no-untyped-def]
            assert observed_id == receipt_id
            return SimpleNamespace(
                content_checksum=content_checksum,
                row_checksums=("c" * 64,),
            )

        def request(self, observed_id: str):  # type: ignore[no-untyped-def]
            assert observed_id == receipt_id
            return SimpleNamespace(provider="alpaca_sip", kind="daily_bars")

    source = SimpleNamespace(
        grant=SimpleNamespace(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
        ),
        evidence_ids=(receipt_id,),
        content_checksum=content_checksum,
        row_count=1,
    )

    assert (
        verifier._verified_market_rows(  # noqa: SLF001
            source=source,
            market_repository=Repository(),
            database=None,
        )
        == 1
    )


def test_derived_source_verification_recalculates_rows_and_frame_hash() -> None:
    verifier = _verifier_module()
    frame = pd.DataFrame([{"ticker": "AAPL"}, {"ticker": "MSFT"}])
    checksum = hashlib.sha256(
        pd.util.hash_pandas_object(frame, index=True).values.tobytes()
    ).hexdigest()
    source = SimpleNamespace(row_count=2, content_checksum=checksum)

    assert verifier._verified_derived_rows(source=source, frame=frame) == 2  # noqa: SLF001


def test_successful_redacted_report_has_exact_public_contract(tmp_path: Path) -> None:
    result = _run(tmp_path, _report())

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert set(payload) == EXPECTED_FIELDS
    assert payload["formal_data_available"] is True
    assert "secret" not in result.stdout.lower()
    assert "api_key" not in result.stdout.lower()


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
            lambda value: value["provider_receipts"]["sec_edgar/company_facts"].update(
                {"grant_expires_at": "2020-01-01T00:00:00+00:00"}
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
