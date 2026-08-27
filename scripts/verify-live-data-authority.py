#!/usr/bin/env python3
"""Verify that the active LIVE snapshot has complete, immutable data authority.

The command emits one redacted JSON object.  Exit codes are stable:
0 = verified, 2 = incomplete authority, 3 = integrity failure,
4 = runtime unavailable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.universe_history import (
    assess_point_in_time_price_coverage,
    membership_by_session,
)
from us_stock_quant.infrastructure.data_authority_repositories import (
    DataAuthorityRepository,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import (
    MarketEvidenceRepository,
)
from us_stock_quant.infrastructure.market_evidence_store import (
    MarketEvidenceStore,
)
from us_stock_quant.infrastructure.orm import CorporateActionEventORM, DataSnapshotORM
from us_stock_quant.infrastructure.sec_evidence_store import SecEvidenceStore
from us_stock_quant.infrastructure.sec_provider import (
    _frame_checksum as sec_frame_checksum,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SECRET_KEY = re.compile(
    r"(?:api[_-]?key|token|secret|password|credential|authorization)", re.IGNORECASE
)
_PURPOSES = ("historical_backtest", "live_decision")
_REQUIRED_SOURCES = frozenset(
    {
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
)
_MARKET_SOURCES = frozenset(
    {
        "alpaca_sip/us_equity_daily_bars",
        "massive_bars/us_equity_daily_bars",
        "cboe_indices/us_index_daily_bars",
        "alpaca_corporate_actions/us_equity_corporate_actions",
        "massive_corporate_actions/us_equity_corporate_actions",
    }
)
_FIELDS = (
    "authority_manifest_checksums",
    "as_of",
    "formal_data_available",
    "latest_session",
    "provider_receipts",
    "reconciliation",
    "sec_point_in_time",
    "universe_coverage",
    "symbol_exclusions",
)


class IncompleteAuthority(Exception):
    pass


class IntegrityFailure(Exception):
    pass


class RuntimeUnavailable(Exception):
    pass


def _sha(value: object) -> bool:
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _timestamp(value: object) -> datetime:
    if type(value) is not str:
        raise IntegrityFailure("timestamp is invalid")
    try:
        observed = datetime.fromisoformat(value)
    except ValueError as error:
        raise IntegrityFailure("timestamp is invalid") from error
    if observed.tzinfo is None or observed.utcoffset() is None:
        raise IntegrityFailure("timestamp is invalid")
    return observed.astimezone(UTC)


def _contains_secret_key(value: object) -> bool:
    if isinstance(value, dict):
        return any(
            _SECRET_KEY.search(str(key)) is not None or _contains_secret_key(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_secret_key(item) for item in value)
    return False


def _empty_report() -> dict[str, object]:
    return {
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


def _redact(value: object) -> dict[str, object]:
    """Return only the public schema, never caller-controlled extra fields."""
    result = _empty_report()
    if not isinstance(value, dict):
        return result
    checksums = value.get("authority_manifest_checksums")
    if isinstance(checksums, dict):
        result["authority_manifest_checksums"] = {
            str(key): item for key, item in checksums.items() if _sha(item)
        }
    for field in ("as_of", "latest_session"):
        if type(value.get(field)) is str:
            result[field] = value[field]
    receipts = value.get("provider_receipts")
    if isinstance(receipts, dict):
        safe_receipts: dict[str, object] = {}
        for key, item in receipts.items():
            if type(key) is not str or not isinstance(item, dict):
                continue
            safe_receipts[key] = {
                field: item[field]
                for field in (
                    "provider",
                    "dataset",
                    "evidence_ids",
                    "content_checksum",
                    "row_count",
                    "grant_expires_at",
                    "verified",
                )
                if field in item
            }
        result["provider_receipts"] = safe_receipts
    for field, allowed in (
        (
            "reconciliation",
            ("coverage_ratio", "maximum_difference", "checksum", "verified"),
        ),
        (
            "sec_point_in_time",
            (
                "fact_count",
                "max_available_at",
                "no_future_facts",
                "content_checksum",
                "verified",
            ),
        ),
        (
            "universe_coverage",
            (
                "expected_pairs",
                "available_pairs",
                "ratio",
                "exited_tickers",
                "missing_pairs",
            ),
        ),
    ):
        item = value.get(field)
        if isinstance(item, dict):
            result[field] = {key: item[key] for key in allowed if key in item}
    exclusions = value.get("symbol_exclusions")
    if isinstance(exclusions, list):
        result["symbol_exclusions"] = [
            item
            for item in exclusions
            if isinstance(item, dict)
            and set(item) <= {"ticker", "code"}
            and all(type(entry) is str for entry in item.values())
        ]
    return result


def _validate_report(value: object, *, now: datetime) -> dict[str, object]:
    if _contains_secret_key(value):
        raise IntegrityFailure("secret-like material is forbidden")
    if not isinstance(value, dict) or set(value) != set(_FIELDS):
        raise IntegrityFailure("public report schema is invalid")
    if value.get("formal_data_available") is not True:
        raise IncompleteAuthority("formal data was not declared available")
    report = _redact(value)
    checksums = report["authority_manifest_checksums"]
    if not isinstance(checksums, dict) or set(checksums) != set(_PURPOSES):
        raise IntegrityFailure("authority checksums are invalid")
    if not all(_sha(item) for item in checksums.values()):
        raise IntegrityFailure("authority checksums are invalid")
    as_of = _timestamp(report["as_of"])

    receipts = report["provider_receipts"]
    if not isinstance(receipts, dict):
        raise IntegrityFailure("provider receipts are invalid")
    normalized = {key.lower() for key in receipts}
    if any("demo" in key or "yahoo" in key for key in normalized):
        raise IncompleteAuthority("non-formal source is present")
    if not _REQUIRED_SOURCES <= set(receipts):
        raise IncompleteAuthority("required source is missing")
    for identity, receipt in receipts.items():
        if not isinstance(receipt, dict):
            raise IntegrityFailure("provider receipt is invalid")
        if identity != f"{receipt.get('provider')}/{receipt.get('dataset')}":
            raise IntegrityFailure("provider receipt identity is invalid")
        evidence_ids = receipt.get("evidence_ids")
        row_count = receipt.get("row_count")
        empty_event_result = (
            receipt.get("dataset") == "us_equity_corporate_actions" and row_count == 0
        )
        if (
            not isinstance(evidence_ids, list)
            or not evidence_ids
            or not all(_sha(item) for item in evidence_ids)
            or not _sha(receipt.get("content_checksum"))
            or type(row_count) is not int
            or row_count < 0
            or (row_count == 0 and not empty_event_result)
            or receipt.get("verified") is not True
        ):
            raise IntegrityFailure("provider receipt is invalid")
        if _timestamp(receipt.get("grant_expires_at")) <= max(now, as_of):
            raise IncompleteAuthority("data usage grant is expired")

    reconciliation = report["reconciliation"]
    if (
        not isinstance(reconciliation, dict)
        or reconciliation.get("verified") is not True
        or reconciliation.get("coverage_ratio") != 1.0
        or not isinstance(reconciliation.get("maximum_difference"), (int, float))
        or float(reconciliation["maximum_difference"]) < 0
        or not _sha(reconciliation.get("checksum"))
    ):
        raise IncompleteAuthority("market reconciliation is incomplete")

    sec = report["sec_point_in_time"]
    if not isinstance(sec, dict):
        raise IntegrityFailure("SEC evidence is invalid")
    max_available = _timestamp(sec.get("max_available_at"))
    if max_available > as_of or sec.get("no_future_facts") is not True:
        raise IntegrityFailure("SEC evidence contains future facts")
    if (
        sec.get("verified") is not True
        or type(sec.get("fact_count")) is not int
        or sec["fact_count"] <= 0
        or not _sha(sec.get("content_checksum"))
    ):
        raise IntegrityFailure("SEC evidence is invalid")

    coverage = report["universe_coverage"]
    if not isinstance(coverage, dict):
        raise IntegrityFailure("universe coverage is invalid")
    expected = coverage.get("expected_pairs")
    available = coverage.get("available_pairs")
    missing = coverage.get("missing_pairs")
    if (
        type(expected) is not int
        or expected <= 0
        or type(available) is not int
        or type(missing) is not int
        or available != expected
        or missing != 0
        or coverage.get("ratio") != 1.0
        or not isinstance(coverage.get("exited_tickers"), list)
    ):
        raise IncompleteAuthority("historical universe coverage is incomplete")
    report["formal_data_available"] = True
    return report


def _verified_market_rows(*, source, market_repository, database) -> int:  # type: ignore[no-untyped-def]
    receipts = []
    expected_kind = (
        "corporate_actions"
        if source.grant.dataset == "us_equity_corporate_actions"
        else "daily_bars"
    )
    for evidence_id in source.evidence_ids:
        receipt = market_repository.receipt(evidence_id)
        request = market_repository.request(evidence_id)
        if (
            request.provider != source.grant.provider
            or request.kind != expected_kind
            or receipt.content_checksum != source.content_checksum
        ):
            raise IntegrityFailure("market receipt content is inconsistent")
        receipts.append(receipt)
    if source.grant.dataset != "us_equity_corporate_actions":
        return sum(len(receipt.row_checksums) for receipt in receipts)
    if database is None:
        raise IntegrityFailure("corporate action database is unavailable")
    with database.session_factory() as session:
        observed = session.scalar(
            select(func.count())
            .select_from(CorporateActionEventORM)
            .where(CorporateActionEventORM.receipt_id.in_(source.evidence_ids))
        )
    if type(observed) is not int:
        raise IntegrityFailure("corporate action row count is unavailable")
    return observed


def _verified_derived_rows(*, source, frame: pd.DataFrame) -> int:  # type: ignore[no-untyped-def]
    values = pd.util.hash_pandas_object(frame, index=True).values.tobytes()
    checksum = hashlib.sha256(values).hexdigest()
    if len(frame) != source.row_count or checksum != source.content_checksum:
        raise IntegrityFailure("derived source evidence is inconsistent")
    return len(frame)


def _runtime_report(runtime: Path, *, now: datetime) -> dict[str, object]:
    database_path = runtime / "quant.sqlite3"
    snapshots_path = runtime / "snapshots"
    evidence_path = runtime / "market-evidence"
    if not database_path.is_file() or not snapshots_path.is_dir():
        raise RuntimeUnavailable("runtime database or snapshots are unavailable")
    database = Database(f"sqlite:///{database_path.resolve()}")
    store = SnapshotStore(snapshots_path)
    authority_repository = DataAuthorityRepository()
    with database.session_factory() as session:
        snapshots = tuple(
            session.scalars(
                select(DataSnapshotORM).where(
                    DataSnapshotORM.mode == "live", DataSnapshotORM.active.is_(True)
                )
            )
        )
        if len(snapshots) != 1:
            raise IncompleteAuthority("exactly one active LIVE snapshot is required")
        snapshot = snapshots[0]
        manifest = store.manifest_for(DataMode.LIVE, snapshot.id)
        store.validate_manifest(
            manifest, expected_mode=DataMode.LIVE, expected_snapshot_id=snapshot.id
        )
        if snapshot.manifest_json != manifest or snapshot.checksum != manifest[
            "metadata"
        ].get("dataset_checksum"):
            raise IntegrityFailure("snapshot database binding is invalid")
        authorities = {
            purpose: authority_repository.for_snapshot(
                session, snapshot_id=snapshot.id, purpose=purpose
            )
            for purpose in _PURPOSES
        }

    if any(item is None for item in authorities.values()):
        raise IncompleteAuthority("persisted data authority is incomplete")
    expected_checksums = manifest["metadata"].get("authority_manifest_checksums")
    observed_checksums = {
        purpose: authorities[purpose].checksum for purpose in _PURPOSES
    }  # type: ignore[union-attr]
    if expected_checksums != observed_checksums:
        raise IntegrityFailure("snapshot authority binding is invalid")

    market_repository: MarketEvidenceRepository | None = None
    if evidence_path.is_dir():
        market_repository = MarketEvidenceRepository(
            database, MarketEvidenceStore(runtime)
        )
    receipts: dict[str, dict[str, object]] = {}
    sources: dict[str, object] = {}
    for authority in authorities.values():
        assert authority is not None
        for source in authority.sources:
            identity = f"{source.grant.provider}/{source.grant.dataset}"
            verified = True
            if identity in _MARKET_SOURCES:
                if market_repository is None:
                    raise IntegrityFailure("raw market evidence is unavailable")
                if (
                    _verified_market_rows(
                        source=source,
                        market_repository=market_repository,
                        database=database,
                    )
                    != source.row_count
                ):
                    raise IntegrityFailure("market receipt row count is inconsistent")
            item = {
                "provider": source.grant.provider,
                "dataset": source.grant.dataset,
                "evidence_ids": list(source.evidence_ids),
                "content_checksum": source.content_checksum,
                "row_count": source.row_count,
                "grant_expires_at": source.grant.expires_at.isoformat(),
                "verified": verified,
            }
            if identity in receipts and receipts[identity] != item:
                raise IntegrityFailure("authority purposes disagree on source evidence")
            receipts[identity] = item
            sources.setdefault(identity, source)

    metadata = manifest["metadata"]
    bars = store.read_frame(manifest, "bars")
    fundamentals = store.read_frame(manifest, "fundamentals")
    history_frame = store.read_frame(manifest, "universe_history")
    listings = store.read_frame(manifest, "listings")
    rates = store.read_frame(manifest, "rates")
    facts = store.read_frame(manifest, "sec_facts")
    for identity, frame in (
        ("nasdaq_trader/us_equity_listings", listings),
        ("sp500_reference/historical_membership", history_frame),
        ("federal_reserve_fred/daily_rates", rates),
    ):
        source = sources.get(identity)
        if source is None:
            raise IntegrityFailure("derived source evidence is unavailable")
        _verified_derived_rows(source=source, frame=frame)
    primary = sources.get("alpaca_sip/us_equity_daily_bars")
    if primary is None or set(bars["receipt_id"].astype(str)) != set(
        primary.evidence_ids
    ):
        raise IntegrityFailure(
            "authoritative bars are not bound to the primary receipt"
        )
    sec_receipt = receipts.get("sec_edgar/company_facts")
    if not isinstance(sec_receipt, dict):
        raise IntegrityFailure("SEC evidence receipt is unavailable")
    sec_checksum = sec_receipt.get("content_checksum")
    sec_relative = metadata.get("sec_evidence_path")
    if type(sec_checksum) is not str or sec_relative != str(
        SecEvidenceStore(runtime).path_for(sec_checksum)
    ):
        raise IntegrityFailure("SEC evidence path is inconsistent")
    sec_identity = SecEvidenceStore(runtime).verify_identity(sec_checksum)
    if (
        sec_receipt.get("row_count") != len(facts)
        or sec_identity.get("fundamentals_checksum") != sec_frame_checksum(fundamentals)
        or sec_identity.get("facts_checksum") != sec_frame_checksum(facts)
    ):
        raise IntegrityFailure("SEC evidence frames are inconsistent")
    history = membership_by_session(history_frame)
    sessions = tuple(
        sorted({date.fromisoformat(str(item)[:10]) for item in bars["session"]})
    )
    available_pairs = {
        (date.fromisoformat(str(row.session)[:10]), str(row.ticker))
        for row in bars[["session", "ticker"]].itertuples(index=False)
    }
    coverage = assess_point_in_time_price_coverage(history, sessions, available_pairs)
    fact_times = [
        value.to_pydatetime().astimezone(UTC)
        for value in pd.to_datetime(facts["available_at"], utc=True)
    ]
    as_of = max(item.as_of for item in authorities.values() if item is not None)
    reconciliation = metadata.get("reconciliation", {})
    latest_expected = TradingCalendar().latest_completed_session(now)
    exclusions = [
        {"ticker": str(item.get("ticker", "")), "code": str(item.get("code", ""))}
        for item in metadata.get("exclusions", [])
        if isinstance(item, dict) and item.get("ticker") and item.get("code")
    ]
    report: dict[str, object] = {
        "authority_manifest_checksums": observed_checksums,
        "as_of": as_of.isoformat(),
        "formal_data_available": True,
        "latest_session": snapshot.latest_session.isoformat(),
        "provider_receipts": receipts,
        "reconciliation": {
            "coverage_ratio": reconciliation.get("coverage_ratio"),
            "maximum_difference": reconciliation.get("maximum_difference", 0.0),
            "checksum": reconciliation.get("checksum"),
            "verified": reconciliation.get("coverage_ratio") == 1.0,
        },
        "sec_point_in_time": {
            "fact_count": len(facts),
            "max_available_at": max(fact_times).isoformat() if fact_times else None,
            "no_future_facts": bool(fact_times) and max(fact_times) <= as_of,
            "content_checksum": receipts.get("sec_edgar/company_facts", {}).get(
                "content_checksum"
            ),
            "verified": bool(fact_times),
        },
        "universe_coverage": {
            "expected_pairs": coverage.expected_pairs,
            "available_pairs": coverage.available_pairs,
            "ratio": coverage.ratio,
            "exited_tickers": list(coverage.exited_tickers),
            "missing_pairs": len(coverage.missing_pairs),
        },
        "symbol_exclusions": exclusions,
    }
    if snapshot.latest_session != latest_expected:
        raise IncompleteAuthority(
            "active LIVE snapshot is not the latest completed session"
        )
    return report


def _load_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeUnavailable("report input is unavailable") from error


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--report-json", type=Path)
    source.add_argument("--runtime", type=Path, default=ROOT / "runtime")
    args = parser.parse_args()
    now = datetime.now(UTC)
    raw: object = _empty_report()
    try:
        raw = (
            _load_json(args.report_json)
            if args.report_json
            else _runtime_report(args.runtime, now=now)
        )
        report = _validate_report(raw, now=now)
        code = 0
    except IncompleteAuthority:
        report = _redact(raw)
        report["formal_data_available"] = False
        code = 2
    except IntegrityFailure:
        report = _redact(raw)
        report["formal_data_available"] = False
        code = 3
    except (RuntimeUnavailable, SQLAlchemyError):
        report = _empty_report()
        code = 4
    except (KeyError, LookupError, OSError) as error:
        report = _empty_report()
        code = 4 if isinstance(error, OSError) else 2
    except (AssertionError, TypeError, ValueError):
        report = _redact(raw)
        report["formal_data_available"] = False
        code = 3
    sys.stdout.write(
        json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
