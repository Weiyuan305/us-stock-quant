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

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from us_stock_quant.application.market_reconciliation import MarketEvidenceReconciler
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import (
    assess_point_in_time_price_coverage,
    membership_by_session,
)
from us_stock_quant.infrastructure.data_authority_repositories import (
    DataAuthorityRepository,
)
from us_stock_quant.infrastructure.data_bootstrap_evidence_store import (
    DataBootstrapEvidenceStore,
)
from us_stock_quant.infrastructure.data_bootstrap_repositories import (
    DataBootstrapRepository,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import (
    MarketEvidenceRepository,
)
from us_stock_quant.infrastructure.market_evidence_store import (
    MarketEvidenceStore,
)
from us_stock_quant.infrastructure.orm import (
    CorporateActionEventORM,
    DataLicenseAttestationORM,
    DataSnapshotORM,
)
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
        "twelve_data_bars/us_equity_daily_bars",
        "alpaca_corporate_actions/us_equity_corporate_actions",
        "nasdaq_trader/us_equity_listings",
        "sec_edgar/company_facts",
        "wikimedia_sp500/historical_membership",
        "us_treasury/daily_rates",
    }
)
_MARKET_SOURCES = frozenset(
    {
        "alpaca_sip/us_equity_daily_bars",
        "alpaca_corporate_actions/us_equity_corporate_actions",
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
                    "license_attestation_id",
                    "terms_checksum",
                    "receipt_checksum",
                    "parser_version",
                    "received_at",
                    "latest_available_at",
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
    if set(receipts) != _REQUIRED_SOURCES:
        raise IncompleteAuthority("formal source set is not exact")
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
            or not _sha(receipt.get("license_attestation_id"))
            or not _sha(receipt.get("terms_checksum"))
            or not _sha(receipt.get("receipt_checksum"))
            or type(receipt.get("parser_version")) is not str
            or not receipt.get("parser_version")
            or type(row_count) is not int
            or row_count < 0
            or (row_count == 0 and not empty_event_result)
            or receipt.get("verified") is not True
        ):
            raise IntegrityFailure("provider receipt is invalid")
        if (
            _timestamp(receipt.get("received_at")) > as_of
            or _timestamp(receipt.get("latest_available_at")) > as_of
        ):
            raise IntegrityFailure("provider receipt contains future evidence")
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


def _verified_market_rows(  # type: ignore[no-untyped-def]
    *, source, aggregate, market_repository, database
) -> int:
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
    if (
        len(receipts) != 1
        or aggregate.raw_sha256 != canonical_checksum(list(receipts[0].page_checksums))
        or aggregate.parser_version != receipts[0].parser_version
        or aggregate.received_at != receipts[0].received_at
    ):
        raise IntegrityFailure("market aggregate receipt is inconsistent")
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


def _verified_twelve_rows(
    *,
    source,
    aggregate,
    repository: DataBootstrapRepository,
    store: DataBootstrapEvidenceStore,
) -> int:  # type: ignore[no-untyped-def]
    receipts = []
    for evidence_id in source.evidence_ids:
        receipt = repository.receipt(evidence_id)
        if (
            receipt is None
            or receipt.provider != "twelve_data_bars"
            or receipt.dataset != "us_equity_daily_bars"
        ):
            raise IntegrityFailure("Twelve Data receipt lineage is incomplete")
        store.verify(receipt)
        frame = store.load_normalized(receipt)
        if len(frame) != receipt.row_count:
            raise IntegrityFailure("Twelve Data receipt row count is inconsistent")
        receipts.append(receipt)
    receipts.sort(key=lambda item: (item.symbol, item.id))
    if (
        not receipts
        or sum(item.row_count for item in receipts) != source.row_count
        or aggregate.raw_sha256
        != canonical_checksum([item.raw_sha256 for item in receipts])
        or aggregate.normalized_sha256
        != canonical_checksum([item.normalized_sha256 for item in receipts])
        or aggregate.normalized_sha256 != source.content_checksum
    ):
        raise IntegrityFailure("Twelve Data aggregate receipt is inconsistent")
    return sum(item.row_count for item in receipts)


def _verify_realized_volatility(*, bars: pd.DataFrame, market: pd.DataFrame) -> None:
    required_bar_columns = {"session", "ticker", "adjusted_close"}
    required_market_columns = {"session", "series", "value"}
    if not required_bar_columns <= set(bars) or not required_market_columns <= set(
        market
    ):
        raise IntegrityFailure("realized-volatility inputs are incomplete")
    if any(str(item).upper() in {"VIX", "I:VIX"} for item in market["series"]):
        raise IntegrityFailure("paid volatility evidence is present")
    spy = bars.loc[bars["ticker"].astype(str).eq("SPY")].copy()
    spy["session"] = pd.to_datetime(spy["session"], errors="raise").dt.date
    spy = spy.sort_values("session").drop_duplicates("session", keep="last")
    spy["adjusted_close"] = pd.to_numeric(spy["adjusted_close"], errors="raise")
    returns = np.log(spy["adjusted_close"].astype(float)).diff()
    spy["SPY_RV20"] = returns.rolling(20).std(ddof=1) * np.sqrt(252)
    spy["SPY_RV20_PERCENTILE"] = (
        spy["SPY_RV20"]
        .rolling(252)
        .apply(
            lambda values: float(
                pd.Series(values).rank(method="average", pct=True).iloc[-1]
            ),
            raw=False,
        )
    )
    expected = pd.concat(
        [
            spy.dropna(subset=[series])
            .rename(columns={series: "value"})
            .assign(series=series)[["session", "series", "value"]]
            for series in ("SPY_RV20", "SPY_RV20_PERCENTILE")
        ],
        ignore_index=True,
    ).sort_values(["session", "series"], ignore_index=True)
    observed = market.loc[
        market["series"].astype(str).isin({"SPY_RV20", "SPY_RV20_PERCENTILE"}),
        ["session", "series", "value"],
    ].copy()
    observed["session"] = pd.to_datetime(observed["session"], errors="raise").dt.date
    observed["value"] = pd.to_numeric(observed["value"], errors="raise")
    observed = observed.sort_values(["session", "series"], ignore_index=True)
    if (
        expected.empty
        or set(expected["series"]) != {"SPY_RV20", "SPY_RV20_PERCENTILE"}
        or expected[["session", "series"]].to_dict("records")
        != observed[["session", "series"]].to_dict("records")
        or not np.allclose(
            expected["value"].to_numpy(dtype=float),
            observed["value"].to_numpy(dtype=float),
            rtol=1e-12,
            atol=1e-12,
        )
    ):
        raise IntegrityFailure("SPY realized-volatility evidence is inconsistent")


def _verify_reconciliation(
    *,
    primary_source,
    secondary_source,
    market_repository: MarketEvidenceRepository,
    bootstrap_repository: DataBootstrapRepository,
    bootstrap_store: DataBootstrapEvidenceStore,
):  # type: ignore[no-untyped-def]
    if len(primary_source.evidence_ids) != 1:
        raise IntegrityFailure("primary reconciliation lineage is invalid")
    primary_id = primary_source.evidence_ids[0]
    primary_rows = market_repository.daily_bars(primary_id)
    primary = pd.DataFrame(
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
                "receipt_id": primary_id,
            }
            for row in primary_rows
        ]
    )
    secondary_frames: list[pd.DataFrame] = []
    for receipt_id in secondary_source.evidence_ids:
        receipt = bootstrap_repository.receipt(receipt_id)
        if receipt is None:
            raise IntegrityFailure("secondary reconciliation lineage is invalid")
        frame = bootstrap_store.load_normalized(receipt).copy()
        frame["receipt_id"] = receipt.id
        frame["currency"] = "USD"
        frame["adjustment"] = "raw"
        secondary_frames.append(frame)
    if not secondary_frames:
        raise IntegrityFailure("secondary reconciliation evidence is empty")
    return MarketEvidenceReconciler().reconcile(
        primary,
        pd.concat(secondary_frames, ignore_index=True),
    )


def _runtime_report(runtime: Path, *, now: datetime) -> dict[str, object]:
    database_path = runtime / "quant.sqlite3"
    snapshots_path = runtime / "snapshots"
    evidence_path = runtime / "market-evidence"
    if not database_path.is_file() or not snapshots_path.is_dir():
        raise RuntimeUnavailable("runtime database or snapshots are unavailable")
    database = Database(f"sqlite:///{database_path.resolve()}")
    store = SnapshotStore(snapshots_path)
    authority_repository = DataAuthorityRepository()
    receipt_repository = DataBootstrapRepository(database)
    bootstrap_store = DataBootstrapEvidenceStore(runtime)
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
    aggregates: dict[str, object] = {}
    reconciliation_checksums: set[str] = set()
    for authority in authorities.values():
        assert authority is not None
        if (
            authority.schema_version != 2
            or authority.readiness is None
            or authority.readiness.state != "ready"
            or authority.universe is None
            or authority.universe.revision_timestamp > authority.as_of
            or len(authority.reconciliations) != 1
            or authority.reconciliations[0].outcome != "passed"
        ):
            raise IncompleteAuthority("v2 authority evidence is incomplete")
        aggregate_receipts = {
            (item.provider, item.dataset): item for item in authority.receipts
        }
        authority_reconciliation = authority.reconciliations[0]
        reconciliation_checksums.add(authority_reconciliation.checksum)
        if set(aggregate_receipts) != {
            tuple(identity.split("/", 1)) for identity in _REQUIRED_SOURCES
        }:
            raise IncompleteAuthority("v2 receipt roles are incomplete")
        if (
            authority_reconciliation.primary_receipt_id
            != aggregate_receipts[("alpaca_sip", "us_equity_daily_bars")].id
            or authority_reconciliation.secondary_receipt_id
            != aggregate_receipts[("twelve_data_bars", "us_equity_daily_bars")].id
        ):
            raise IntegrityFailure("v2 reconciliation receipt binding is invalid")
        for source in authority.sources:
            identity = f"{source.grant.provider}/{source.grant.dataset}"
            aggregate = aggregate_receipts.get(
                (source.grant.provider, source.grant.dataset)
            )
            if (
                aggregate is None
                or aggregate.license_ref != source.grant.license_attestation_id
                or aggregate.normalized_sha256 != source.content_checksum
                or aggregate.row_count != source.row_count
                or aggregate.available_at != source.latest_available_at
                or aggregate.received_at > authority.as_of
                or aggregate.available_at > authority.as_of
            ):
                raise IntegrityFailure("v2 source receipt binding is invalid")
            with database.session_factory() as session:
                attestation = session.get(
                    DataLicenseAttestationORM,
                    source.grant.license_attestation_id,
                )
            if (
                attestation is None
                or attestation.provider != source.grant.provider
                or not _sha(attestation.document_checksum)
                or attestation.expires_at is None
                or attestation.checksum != attestation.id
            ):
                raise IncompleteAuthority("source terms authority is incomplete")
            verified = True
            if identity in _MARKET_SOURCES:
                if market_repository is None:
                    raise IntegrityFailure("raw market evidence is unavailable")
                if (
                    _verified_market_rows(
                        source=source,
                        aggregate=aggregate,
                        market_repository=market_repository,
                        database=database,
                    )
                    != source.row_count
                ):
                    raise IntegrityFailure("market receipt row count is inconsistent")
            elif identity == "twelve_data_bars/us_equity_daily_bars":
                if (
                    _verified_twelve_rows(
                        source=source,
                        aggregate=aggregate,
                        repository=receipt_repository,
                        store=bootstrap_store,
                    )
                    != source.row_count
                ):
                    raise IntegrityFailure("Twelve Data row count is inconsistent")
            item = {
                "provider": source.grant.provider,
                "dataset": source.grant.dataset,
                "evidence_ids": list(source.evidence_ids),
                "content_checksum": source.content_checksum,
                "row_count": source.row_count,
                "grant_expires_at": source.grant.expires_at.isoformat(),
                "license_attestation_id": source.grant.license_attestation_id,
                "terms_checksum": attestation.document_checksum,
                "receipt_checksum": aggregate.checksum,
                "parser_version": aggregate.parser_version,
                "received_at": aggregate.received_at.isoformat(),
                "latest_available_at": aggregate.available_at.isoformat(),
                "verified": verified,
            }
            if identity in receipts and receipts[identity] != item:
                raise IntegrityFailure("authority purposes disagree on source evidence")
            receipts[identity] = item
            sources.setdefault(identity, source)
            if identity in aggregates and aggregates[identity] != aggregate:
                raise IntegrityFailure("authority purposes disagree on source receipts")
            aggregates.setdefault(identity, aggregate)

    metadata = manifest["metadata"]
    bars = store.read_frame(manifest, "bars")
    fundamentals = store.read_frame(manifest, "fundamentals")
    history_frame = store.read_frame(manifest, "universe_history")
    listings = store.read_frame(manifest, "listings")
    market = store.read_frame(manifest, "market")
    rates = store.read_frame(manifest, "rates")
    facts = store.read_frame(manifest, "sec_facts")
    for identity, frame in (
        ("nasdaq_trader/us_equity_listings", listings),
        ("wikimedia_sp500/historical_membership", history_frame),
        ("us_treasury/daily_rates", rates),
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
    _verify_realized_volatility(bars=bars, market=market)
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
    sec_aggregate = aggregates.get("sec_edgar/company_facts")
    if (
        sec_aggregate is None
        or sec_aggregate.raw_sha256
        != canonical_checksum([page["sha256"] for page in sec_identity["pages"]])
        or sec_receipt.get("row_count") != len(facts)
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
    historical_authority = authorities["historical_backtest"]
    live_authority = authorities["live_decision"]
    metadata_exclusions = {(item["ticker"], item["code"]) for item in exclusions}
    if market_repository is None:
        raise IntegrityFailure("market reconciliation evidence is unavailable")
    secondary = sources.get("twelve_data_bars/us_equity_daily_bars")
    if primary is None or secondary is None:
        raise IntegrityFailure("market reconciliation sources are unavailable")
    recomputed_reconciliation = _verify_reconciliation(
        primary_source=primary,
        secondary_source=secondary,
        market_repository=market_repository,
        bootstrap_repository=receipt_repository,
        bootstrap_store=bootstrap_store,
    )
    recomputed_maximum = max(
        (
            value
            for value in recomputed_reconciliation.maximum_difference_by_symbol.values()
            if value is not None
        ),
        default=0.0,
    )
    if (
        historical_authority is None
        or live_authority is None
        or set(historical_authority.exclusions) != metadata_exclusions
        or not set(live_authority.exclusions) <= metadata_exclusions
        or len(reconciliation_checksums) != 1
        or reconciliation.get("checksum") != recomputed_reconciliation.checksum
        or reconciliation.get("coverage_ratio")
        != recomputed_reconciliation.coverage_ratio
        or reconciliation.get("maximum_difference") != recomputed_maximum
        or not set(recomputed_reconciliation.exclusions) <= metadata_exclusions
    ):
        raise IntegrityFailure("snapshot authority metadata is inconsistent")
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
