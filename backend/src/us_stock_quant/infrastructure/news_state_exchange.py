from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import stat
import tempfile
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from us_stock_quant.application.news_ai import NewsAnalysisPayload
from us_stock_quant.application.news_processing import classify_importance
from us_stock_quant.domain.news import ImportanceContribution, NewsImportance
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.news_provider_base import PROVIDER_DISPLAY_ORDER
from us_stock_quant.infrastructure.orm import (
    NewsAiAnalysisORM,
    NewsEventORM,
    NewsEventReviewORM,
    NewsEventSourceORM,
    NewsEventSymbolORM,
    NewsIngestionRunORM,
    NewsProviderCursorORM,
    NewsProviderRunItemORM,
    NewsSourceItemORM,
    NewsUniverseSnapshotORM,
    NewsUniverseSymbolORM,
    ScreeningORM,
)

SCHEMA_VERSION = 1
MAX_COMPRESSED_BYTES = 64 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
MAX_RECORDS = 100_000
_ORDER = {
    name: index
    for index, name in enumerate(
        (
            "universe",
            "source",
            "event",
            "event_source",
            "event_symbol",
            "analysis",
            "run",
            "provider_run",
            "cursor",
            "review",
        )
    )
}
_DATA_FIELDS = {
    "universe": frozenset(
        {
            "id",
            "screening_id",
            "market_snapshot_id",
            "mode",
            "source_state",
            "symbol_count",
            "created_at",
            "identities",
        }
    ),
    "source": frozenset(
        {
            "id",
            "provider",
            "provider_item_id",
            "idempotency_key",
            "source_name",
            "canonical_url",
            "title",
            "excerpt",
            "published_at",
            "event_at",
            "fetched_at",
            "content_hash",
            "is_official",
            "metadata_json",
        }
    ),
    "event": frozenset(
        {
            "id",
            "cluster_id",
            "version",
            "title",
            "summary",
            "event_type",
            "importance",
            "importance_score",
            "importance_reasons_json",
            "official",
            "conflicting_sources",
            "low_confidence",
            "published_at",
            "event_at",
            "first_seen_at",
            "last_seen_at",
            "created_at",
        }
    ),
    "event_source": frozenset({"event_id", "source_item_id"}),
    "event_symbol": frozenset(
        {"event_id", "ticker", "confidence", "match_basis", "is_holding", "is_top30"}
    ),
    "analysis": frozenset(
        {
            "id",
            "event_id",
            "event_version",
            "prompt_version",
            "model",
            "state",
            "analysis_json",
            "safe_error_json",
            "created_at",
        }
    ),
    "run": frozenset(
        {
            "id",
            "generic_run_id",
            "phase",
            "mode",
            "slot",
            "scheduled_for",
            "started_at",
            "completed_at",
            "status",
            "universe_id",
            "requested_providers_json",
            "source_count",
            "event_count",
            "symbol_count",
            "unmatched_count",
            "report_id",
            "error_summary_json",
        }
    ),
    "provider_run": frozenset(
        {
            "run_id",
            "provider",
            "status",
            "requests_used",
            "items_received",
            "items_added",
            "symbols_polled",
            "symbols_pending",
            "cursor_before",
            "cursor_after",
            "last_success_at",
            "retry_after",
            "error_json",
        }
    ),
    "cursor": frozenset(
        {
            "provider",
            "scope",
            "cursor",
            "last_success_at",
            "budget_date",
            "requests_used",
            "consecutive_failures",
            "circuit_open_until",
            "updated_at",
        }
    ),
    "review": frozenset(
        {"id", "event_id", "review_kind", "before_json", "after_json", "reason", "created_at"}
    ),
}
_UNIVERSE_IDENTITY_FIELDS = frozenset(
    {"ticker", "name", "sector", "cik", "rank", "is_top30", "is_holding"}
)
_HASH = re.compile(r"^[0-9a-f]{64}$")
_CREDENTIAL_KEY = re.compile(r"secret|token|authorization|bearer", re.IGNORECASE)
_PUBLIC_KEY = re.compile(r"position|shares|cost_basis", re.IGNORECASE)
_CREDENTIAL_VALUE = re.compile(
    r"(?:authorization\s*:|bearer\s+[A-Za-z0-9._~+/-]{12,}|(?:secret|token)\s*[:=])",
    re.IGNORECASE,
)
_URL_CREDENTIAL_KEY = re.compile(
    r"(?:api[_-]?key|secret|token|authorization|password|signature)", re.IGNORECASE
)
_ANALYSIS_KEYS = frozenset(
    {
        "summary_zh",
        "confirmed_facts",
        "impact_direction",
        "horizon",
        "catalysts",
        "risks",
        "uncertainties",
        "needs_human_review",
    }
)
_ANALYSIS_LIST_KEYS = frozenset(
    {"confirmed_facts", "catalysts", "risks", "uncertainties", "needs_human_review"}
)
_ANALYSIS_ERROR_PAIRS = frozenset(
    {
        ("invalid_ai_response", False),
        ("ai_auth_failed", False),
        ("ai_rate_limited", True),
        ("ai_unavailable", True),
        ("ai_request_failed", False),
        ("ai_analysis_failed", False),
    }
)
_RUN_FAILURE_STATES = frozenset({"failed", "unavailable", "rate_limited", "degraded"})
_PROVIDER_NAMES = frozenset((*PROVIDER_DISPLAY_ORDER, "demo"))
_PROVIDER_REASON_CODES = frozenset(
    {
        "calendar_closed",
        "circuit_open",
        "daily_budget_exhausted",
        "per_run_budget_exhausted",
        "per_second_budget_exhausted",
    }
)
_PROVIDER_ERROR_CATEGORIES = frozenset(
    {
        "authentication",
        "invalid_response",
        "provider_error",
        "rate_limited",
        "schema_changed",
        "unavailable",
        "validation",
    }
)


def _json_default(value: object) -> object:
    if isinstance(value, datetime):
        normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return normalized.isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("archive value is not JSON serializable")


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("archive contains duplicate JSON keys")
        result[key] = value
    return result


def _strict_json(raw: bytes) -> dict[str, Any]:
    def reject_constant(_value: str) -> None:
        raise ValueError("archive contains a non-finite value")

    value = json.loads(
        raw,
        object_pairs_hook=_unique_object,
        parse_constant=reject_constant,
    )
    if not isinstance(value, dict):
        raise ValueError("archive line must be an object")
    return value


def _validate_safe(value: object, *, public: bool) -> None:
    if value is None or isinstance(value, (bool, int)):
        return
    if isinstance(value, (datetime, date)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("archive contains a non-finite value")
        return
    if isinstance(value, str):
        if _CREDENTIAL_VALUE.search(value):
            raise ValueError("archive contains credential-like data")
        return
    if isinstance(value, list):
        for item in value:
            _validate_safe(item, public=public)
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("archive keys must be strings")
            if _CREDENTIAL_KEY.search(key) or (public and _PUBLIC_KEY.search(key)):
                raise ValueError("archive contains a forbidden field")
            _validate_safe(item, public=public)
        return
    raise ValueError("archive contains an unsupported value")


def _validate_http_url(value: object) -> None:
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise ValueError("archive source URL is invalid")
    if any(ord(character) < 32 or character.isspace() for character in value):
        raise ValueError("archive source URL is invalid")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise ValueError("archive source URL is invalid") from error
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or port is not None
        and not 1 <= port <= 65535
        or any(_URL_CREDENTIAL_KEY.search(key) for key, _value in parse_qsl(parsed.query))
    ):
        raise ValueError("archive source URL is invalid")


def _validate_analysis(data: Mapping[str, Any]) -> None:
    state = data["state"]
    analysis = data["analysis_json"]
    safe_error = data["safe_error_json"]
    if state == "succeeded":
        if (
            not isinstance(analysis, dict)
            or set(analysis) != _ANALYSIS_KEYS
            or safe_error is not None
        ):
            raise ValueError("archive analysis payload is invalid")
        if any(
            type(analysis[field]) is not str
            for field in ("summary_zh", "impact_direction", "horizon")
        ) or any(
            type(analysis[field]) is not list
            or any(type(item) is not str for item in analysis[field])
            for field in _ANALYSIS_LIST_KEYS
        ):
            raise ValueError("archive analysis payload is invalid")
        try:
            NewsAnalysisPayload.model_validate(analysis)
        except ValidationError as error:
            raise ValueError("archive analysis payload is invalid") from error
        return
    if state != "failed" or analysis != {} or not isinstance(safe_error, dict):
        raise ValueError("archive analysis payload is invalid")
    if set(safe_error) != {"code", "retryable"} or type(safe_error["retryable"]) is not bool:
        raise ValueError("archive analysis error is invalid")
    if (safe_error["code"], safe_error["retryable"]) not in _ANALYSIS_ERROR_PAIRS:
        raise ValueError("archive analysis error is invalid")


def _validate_run_error(value: object) -> None:
    if value is None:
        return
    if not isinstance(value, dict) or set(value) != {"failures"}:
        raise ValueError("archive run error is invalid")
    failures = value["failures"]
    if not isinstance(failures, list) or not failures:
        raise ValueError("archive run error is invalid")
    providers: set[str] = set()
    for failure in failures:
        if (
            not isinstance(failure, dict)
            or set(failure) != {"provider", "provider_state"}
            or not isinstance(failure["provider"], str)
            or not failure["provider"]
            or failure["provider"] in providers
            or failure["provider_state"] not in _RUN_FAILURE_STATES
        ):
            raise ValueError("archive run error is invalid")
        providers.add(failure["provider"])


def _validate_provider_error(value: object) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        raise ValueError("archive provider error is invalid")
    if set(value) == {"reason_code"}:
        if value["reason_code"] not in _PROVIDER_REASON_CODES:
            raise ValueError("archive provider error is invalid")
        return
    if set(value) not in (
        {"category", "retryable"},
        {"category", "retryable", "status_code"},
    ):
        raise ValueError("archive provider error is invalid")
    if value["category"] not in _PROVIDER_ERROR_CATEGORIES or type(value["retryable"]) is not bool:
        raise ValueError("archive provider error is invalid")
    status_code = value.get("status_code")
    if "status_code" in value and (type(status_code) is not int or not 100 <= status_code <= 599):
        raise ValueError("archive provider error is invalid")


def _validate_importance_reasons(value: object) -> None:
    if not isinstance(value, list):
        raise ValueError("archive event importance reasons are invalid")
    for item in value:
        if (
            not isinstance(item, dict)
            or set(item) != {"rule", "points", "reason"}
            or type(item["rule"]) is not str
            or type(item["points"]) is not int
            or type(item["reason"]) is not str
        ):
            raise ValueError("archive event importance reasons are invalid")
        try:
            ImportanceContribution(item["rule"], item["points"], item["reason"])
        except ValueError as error:
            raise ValueError("archive event importance reasons are invalid") from error


def _validate_requested_providers(value: object) -> None:
    if (
        not isinstance(value, list)
        or not value
        or any(type(provider) is not str or provider not in _PROVIDER_NAMES for provider in value)
        or len(value) != len(set(value))
    ):
        raise ValueError("archive requested providers are invalid")


def _dt(value: object, field: str, *, optional: bool = False) -> datetime | None:
    if value is None and optional:
        return None
    if not isinstance(value, str):
        raise ValueError(f"archive {field} is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError(f"archive {field} is invalid") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"archive {field} is invalid")
    normalized = parsed.astimezone(UTC)
    if normalized.isoformat().replace("+00:00", "Z") != value:
        raise ValueError(f"archive {field} is not canonical")
    return normalized


def _record(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"type": kind, "data": data, "sha256": _digest(data)}


def _rows(session: Session, model: type[Any], *order: Any) -> list[Any]:
    return list(session.scalars(select(model).order_by(*order)).all())


def _screening_tickers(session: Session, screening_id: str | None) -> frozenset[str] | None:
    if screening_id is None:
        return None
    screening = session.get(ScreeningORM, screening_id)
    if screening is None or not isinstance(screening.payload_json, dict):
        return None
    rows = screening.payload_json.get("rows")
    if not isinstance(rows, list):
        return None
    tickers: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("ticker"), str):
            return None
        ticker = row["ticker"].strip().upper().replace(".", "-")
        if not ticker:
            return None
        tickers.add(ticker)
    return frozenset(tickers)


def _export_records(session: Session, *, public: bool) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    universe_rows = _rows(session, NewsUniverseSnapshotORM, NewsUniverseSnapshotORM.id)
    for row in universe_rows:
        base_tickers = _screening_tickers(session, row.screening_id) if public else None
        symbols = _rows(
            session,
            NewsUniverseSymbolORM,
            NewsUniverseSymbolORM.universe_id,
            NewsUniverseSymbolORM.ticker,
        )
        identities = [
            {
                "ticker": item.ticker,
                "name": item.name,
                "sector": item.sector,
                "cik": item.cik,
                "rank": item.rank,
                "is_top30": item.is_top30,
                "is_holding": False if public else item.is_holding,
            }
            for item in symbols
            if item.universe_id == row.id
            and (
                not public
                or (base_tickers is not None and item.ticker in base_tickers)
                or (base_tickers is None and not (item.is_holding and item.rank is None))
            )
        ]
        records.append(
            _record(
                "universe",
                {
                    "id": row.id,
                    "screening_id": None,
                    "market_snapshot_id": None,
                    "mode": row.mode,
                    "source_state": row.source_state,
                    "symbol_count": len(identities),
                    "created_at": row.created_at,
                    "identities": identities,
                },
            )
        )

    for row in _rows(session, NewsSourceItemORM, NewsSourceItemORM.id):
        records.append(
            _record(
                "source",
                {
                    "id": row.id,
                    "provider": row.provider,
                    "provider_item_id": row.provider_item_id,
                    "idempotency_key": row.idempotency_key,
                    "source_name": row.source_name,
                    "canonical_url": row.canonical_url,
                    "title": row.title,
                    "excerpt": row.excerpt,
                    "published_at": row.published_at,
                    "event_at": row.event_at,
                    "fetched_at": row.fetched_at,
                    "content_hash": row.content_hash,
                    "is_official": row.is_official,
                    "metadata_json": row.metadata_json,
                },
            )
        )

    event_symbols = _rows(
        session, NewsEventSymbolORM, NewsEventSymbolORM.event_id, NewsEventSymbolORM.ticker
    )
    public_eligible: set[str] = set()
    for row in _rows(session, NewsEventORM, NewsEventORM.id):
        reasons = list(row.importance_reasons_json)
        score = row.importance_score
        importance = row.importance
        symbols = [item for item in event_symbols if item.event_id == row.id]
        if public:
            reasons = [item for item in reasons if item.get("rule") != "holding"]
            score = min(100, max(0, sum(int(item["points"]) for item in reasons)))
            minimum_confidence = min((item.confidence for item in symbols), default=1.0)
            importance = classify_importance(score, minimum_confidence).value
        data = {
            "id": row.id,
            "cluster_id": row.cluster_id,
            "version": row.version,
            "title": row.title,
            "summary": row.summary,
            "event_type": row.event_type,
            "importance": importance,
            "importance_score": score,
            "importance_reasons_json": reasons,
            "official": row.official,
            "conflicting_sources": row.conflicting_sources,
            "low_confidence": row.low_confidence,
            "published_at": row.published_at,
            "event_at": row.event_at,
            "first_seen_at": row.first_seen_at,
            "last_seen_at": row.last_seen_at,
            "created_at": row.created_at,
        }
        records.append(_record("event", data))
        if importance in {NewsImportance.CRITICAL.value, NewsImportance.HIGH.value} or any(
            item.is_top30 for item in symbols
        ):
            public_eligible.add(row.id)

    for row in _rows(
        session, NewsEventSourceORM, NewsEventSourceORM.event_id, NewsEventSourceORM.source_item_id
    ):
        records.append(
            _record(
                "event_source",
                {"event_id": row.event_id, "source_item_id": row.source_item_id},
            )
        )
    for row in event_symbols:
        records.append(
            _record(
                "event_symbol",
                {
                    "event_id": row.event_id,
                    "ticker": row.ticker,
                    "confidence": row.confidence,
                    "match_basis": row.match_basis,
                    "is_holding": False if public else row.is_holding,
                    "is_top30": row.is_top30,
                },
            )
        )
    for row in _rows(session, NewsAiAnalysisORM, NewsAiAnalysisORM.id):
        if public and row.event_id not in public_eligible:
            continue
        records.append(
            _record(
                "analysis",
                {
                    "id": row.id,
                    "event_id": row.event_id,
                    "event_version": row.event_version,
                    "prompt_version": row.prompt_version,
                    "model": row.model,
                    "state": row.state,
                    "analysis_json": row.analysis_json,
                    "safe_error_json": row.safe_error_json,
                    "created_at": row.created_at,
                },
            )
        )
    for row in _rows(session, NewsIngestionRunORM, NewsIngestionRunORM.id):
        records.append(
            _record(
                "run",
                {
                    "id": row.id,
                    "generic_run_id": None,
                    "phase": row.phase,
                    "mode": row.mode,
                    "slot": row.slot,
                    "scheduled_for": row.scheduled_for,
                    "started_at": row.started_at,
                    "completed_at": row.completed_at,
                    "status": row.status,
                    "universe_id": row.universe_id,
                    "requested_providers_json": row.requested_providers_json,
                    "source_count": row.source_count,
                    "event_count": row.event_count,
                    "symbol_count": row.symbol_count,
                    "unmatched_count": row.unmatched_count,
                    "report_id": row.report_id,
                    "error_summary_json": row.error_summary_json,
                },
            )
        )
    for row in _rows(
        session,
        NewsProviderRunItemORM,
        NewsProviderRunItemORM.run_id,
        NewsProviderRunItemORM.provider,
    ):
        records.append(
            _record(
                "provider_run",
                {
                    "run_id": row.run_id,
                    "provider": row.provider,
                    "status": row.status,
                    "requests_used": row.requests_used,
                    "items_received": row.items_received,
                    "items_added": row.items_added,
                    "symbols_polled": row.symbols_polled,
                    "symbols_pending": row.symbols_pending,
                    "cursor_before": row.cursor_before,
                    "cursor_after": row.cursor_after,
                    "last_success_at": row.last_success_at,
                    "retry_after": row.retry_after,
                    "error_json": row.error_json,
                },
            )
        )
    for row in _rows(
        session, NewsProviderCursorORM, NewsProviderCursorORM.provider, NewsProviderCursorORM.scope
    ):
        records.append(
            _record(
                "cursor",
                {
                    "provider": row.provider,
                    "scope": row.scope,
                    "cursor": row.cursor,
                    "last_success_at": row.last_success_at,
                    "budget_date": row.budget_date,
                    "requests_used": row.requests_used,
                    "consecutive_failures": row.consecutive_failures,
                    "circuit_open_until": row.circuit_open_until,
                    "updated_at": row.updated_at,
                },
            )
        )
    if not public:
        for row in _rows(session, NewsEventReviewORM, NewsEventReviewORM.id):
            records.append(
                _record(
                    "review",
                    {
                        "id": row.id,
                        "event_id": row.event_id,
                        "review_kind": row.review_kind,
                        "before_json": row.before_json,
                        "after_json": row.after_json,
                        "reason": row.reason,
                        "created_at": row.created_at,
                    },
                )
            )
    for item in records:
        _validate_safe(item, public=public)
    return records


class NewsStateExchange:
    def __init__(self, database: Database, *, clock=lambda: datetime.now(UTC)) -> None:  # type: ignore[no-untyped-def]
        self.database = database
        self.clock = clock

    def export(self, output: Path, *, public: bool = False) -> dict[str, Any]:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            raise ValueError("archive output target is invalid")
        if path.exists() and not stat.S_ISREG(path.stat().st_mode):
            raise ValueError("archive output target is invalid")
        with self.database.session_factory() as session:
            records = _export_records(session, public=public)
        if len(records) > MAX_RECORDS:
            raise ValueError("archive record count is invalid")
        lines = [(_canonical(item) + "\n").encode("utf-8") for item in records]
        if any(len(line) > MAX_LINE_BYTES for line in lines):
            raise ValueError("archive record is too large")
        archive_hash = hashlib.sha256(b"".join(lines)).hexdigest()
        manifest = {
            "type": "manifest",
            "schema_version": SCHEMA_VERSION,
            "exported_at": self.clock(),
            "public": bool(public),
            "sha256": archive_hash,
        }
        _validate_safe(manifest, public=public)
        manifest_line = (_canonical(manifest) + "\n").encode("utf-8")
        if len(manifest_line) + sum(map(len, lines)) > MAX_UNCOMPRESSED_BYTES:
            raise ValueError("archive exceeds the uncompressed size limit")
        descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        os.close(descriptor)
        temporary_path = Path(temporary)
        try:
            with gzip.open(temporary_path, "wb") as stream:
                stream.write(manifest_line)
                for line in lines:
                    stream.write(line)
            if temporary_path.stat().st_size > MAX_COMPRESSED_BYTES:
                raise ValueError("archive exceeds the compressed size limit")
            os.replace(temporary_path, path)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()
        return {
            "schema_version": SCHEMA_VERSION,
            "public": bool(public),
            "record_count": len(records),
            "sha256": archive_hash,
            "path": str(path),
        }

    def import_archive(self, source: Path) -> dict[str, Any]:
        path = Path(source)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_COMPRESSED_BYTES:
            raise ValueError("archive input is invalid")
        try:
            with gzip.open(path, "rb") as stream:
                raw = stream.read(MAX_UNCOMPRESSED_BYTES + 1)
        except (OSError, EOFError) as error:
            raise ValueError("archive input is invalid") from error
        if len(raw) > MAX_UNCOMPRESSED_BYTES:
            raise ValueError("archive exceeds the uncompressed size limit")
        lines = raw.splitlines(keepends=True)
        if not lines or len(lines) - 1 > MAX_RECORDS:
            raise ValueError("archive record count is invalid")
        if any(not line.endswith(b"\n") or len(line) > MAX_LINE_BYTES for line in lines):
            raise ValueError("archive line is invalid")
        manifest = _strict_json(lines[0][:-1])
        if lines[0] != (_canonical(manifest) + "\n").encode("utf-8"):
            raise ValueError("archive manifest line is not canonical")
        if set(manifest) != {"type", "schema_version", "exported_at", "public", "sha256"}:
            raise ValueError("archive manifest fields are invalid")
        if (
            manifest["type"] != "manifest"
            or type(manifest["schema_version"]) is not int
            or manifest["schema_version"] != SCHEMA_VERSION
        ):
            raise ValueError("archive schema version is unsupported")
        if type(manifest["public"]) is not bool or not isinstance(manifest["sha256"], str):
            raise ValueError("archive manifest is invalid")
        _dt(manifest["exported_at"], "exported_at")
        if _HASH.fullmatch(manifest["sha256"]) is None:
            raise ValueError("archive manifest hash is invalid")
        if hashlib.sha256(b"".join(lines[1:])).hexdigest() != manifest["sha256"]:
            raise ValueError("archive manifest hash does not match")
        public = bool(manifest["public"])
        records: list[tuple[str, dict[str, Any]]] = []
        last_order = -1
        identities: set[tuple[str, ...]] = set()
        last_identity_by_kind: dict[str, tuple[str, ...]] = {}
        for line in lines[1:]:
            parsed = _strict_json(line[:-1])
            if line != (_canonical(parsed) + "\n").encode("utf-8"):
                raise ValueError("archive record line is not canonical")
            if set(parsed) != {"type", "data", "sha256"}:
                raise ValueError("archive record fields are invalid")
            kind = parsed["type"]
            data = parsed["data"]
            checksum = parsed["sha256"]
            if not isinstance(kind, str) or kind not in _ORDER or not isinstance(data, dict):
                raise ValueError("archive record type is invalid")
            if public and kind == "review":
                raise ValueError("public archive contains a forbidden record")
            if set(data) != _DATA_FIELDS[kind]:
                raise ValueError("archive record data fields are invalid")
            if kind == "universe":
                identities_data = data.get("identities")
                if not isinstance(identities_data, list) or any(
                    not isinstance(item, dict) or set(item) != _UNIVERSE_IDENTITY_FIELDS
                    for item in identities_data
                ):
                    raise ValueError("archive universe identities are invalid")
                tickers = [item["ticker"] for item in identities_data]
                if any(not isinstance(item, str) or not item for item in tickers) or len(
                    tickers
                ) != len(set(tickers)):
                    raise ValueError("archive universe identities are invalid")
                if tickers != sorted(tickers):
                    raise ValueError("archive universe identities are out of order")
            self._validate_record_shape(kind, data)
            if _ORDER[kind] < last_order:
                raise ValueError("archive record order is invalid")
            last_order = _ORDER[kind]
            if not isinstance(checksum, str) or _HASH.fullmatch(checksum) is None:
                raise ValueError("archive record hash is invalid")
            if _digest(data) != checksum:
                raise ValueError("archive record hash does not match")
            _validate_safe(data, public=public)
            if kind == "event_symbol":
                data = {**data, "confidence": float(data["confidence"])}
            identity = self._identity(kind, data)
            if identity in identities:
                raise ValueError("archive contains duplicate identities")
            previous_identity = last_identity_by_kind.get(kind)
            if previous_identity is not None and identity <= previous_identity:
                raise ValueError("archive records are out of order")
            identities.add(identity)
            last_identity_by_kind[kind] = identity
            records.append((kind, data))
        self._validate_references(records)
        if public:
            self._validate_public_transform(records)
        try:
            with self.database.session_factory.begin() as session:
                for kind, data in records:
                    self._import_record(session, kind, data)
        except (SQLAlchemyError, TypeError) as error:
            raise ValueError("archive immutable record conflicts") from error
        return {
            "schema_version": SCHEMA_VERSION,
            "public": public,
            "record_count": len(records),
            "sha256": manifest["sha256"],
            "path": str(path),
        }

    @staticmethod
    def _identity(kind: str, data: dict[str, Any]) -> tuple[str, ...]:
        keys = {
            "universe": ("id",),
            "source": ("id",),
            "event": ("id",),
            "event_source": ("event_id", "source_item_id"),
            "event_symbol": ("event_id", "ticker"),
            "analysis": ("id",),
            "run": ("id",),
            "provider_run": ("run_id", "provider"),
            "cursor": ("provider", "scope"),
            "review": ("id",),
        }[kind]
        try:
            values = tuple(data[key] for key in keys)
        except KeyError as error:
            raise ValueError("archive record identity is missing") from error
        if any(not isinstance(value, str) or not value for value in values):
            raise ValueError("archive record identity is invalid")
        return (kind, *values)

    @staticmethod
    def _validate_record_shape(kind: str, data: dict[str, Any]) -> None:
        boolean_fields = {
            "source": ("is_official",),
            "event": ("official", "conflicting_sources", "low_confidence"),
            "event_symbol": ("is_holding", "is_top30"),
        }.get(kind, ())
        if any(type(data[field]) is not bool for field in boolean_fields):
            raise ValueError("archive boolean field is invalid")
        integer_fields = {
            "universe": ("symbol_count",),
            "event": ("version", "importance_score"),
            "analysis": ("event_version",),
            "run": ("source_count", "event_count", "symbol_count", "unmatched_count"),
            "provider_run": (
                "requests_used",
                "items_received",
                "items_added",
                "symbols_polled",
                "symbols_pending",
            ),
            "cursor": ("requests_used", "consecutive_failures"),
        }.get(kind, ())
        if any(type(data[field]) is not int or data[field] < 0 for field in integer_fields):
            raise ValueError("archive integer field is invalid")
        datetime_fields = {
            "universe": ("created_at",),
            "source": ("published_at", "fetched_at"),
            "event": ("published_at", "first_seen_at", "last_seen_at", "created_at"),
            "analysis": ("created_at",),
            "run": ("started_at",),
            "cursor": ("updated_at",),
            "review": ("created_at",),
        }.get(kind, ())
        for field in datetime_fields:
            _dt(data[field], field)
        optional_datetime_fields = {
            "source": ("event_at",),
            "event": ("event_at",),
            "run": ("scheduled_for", "completed_at"),
            "provider_run": ("last_success_at", "retry_after"),
            "cursor": ("last_success_at", "circuit_open_until"),
        }.get(kind, ())
        for field in optional_datetime_fields:
            _dt(data[field], field, optional=True)
        if kind == "universe":
            if (
                data["screening_id"] is not None
                or data["market_snapshot_id"] is not None
                or data["mode"] not in {"demo", "live"}
                or data["source_state"] not in {"latest_screening", "previous_success"}
            ):
                raise ValueError("archive universe state is invalid")
            for item in data["identities"]:
                if (
                    type(item["is_top30"]) is not bool
                    or type(item["is_holding"]) is not bool
                    or (item["rank"] is not None and type(item["rank"]) is not int)
                ):
                    raise ValueError("archive universe identity is invalid")
        elif kind == "source":
            if not isinstance(data["metadata_json"], dict):
                raise ValueError("archive source metadata is invalid")
            _validate_http_url(data["canonical_url"])
        elif kind == "event":
            if (
                data["version"] < 1
                or not 0 <= data["importance_score"] <= 100
                or not isinstance(data["importance_reasons_json"], list)
            ):
                raise ValueError("archive event is invalid")
            _validate_importance_reasons(data["importance_reasons_json"])
        elif kind == "event_symbol":
            confidence = data["confidence"]
            if (
                isinstance(confidence, bool)
                or not isinstance(confidence, (int, float))
                or not 0 <= confidence <= 1
            ):
                raise ValueError("archive symbol confidence is invalid")
        elif kind == "analysis":
            _validate_analysis(data)
        elif kind == "run":
            if data["generic_run_id"] is not None or data["mode"] not in {"demo", "live"}:
                raise ValueError("archive run is invalid")
            _validate_requested_providers(data["requested_providers_json"])
            _validate_run_error(data["error_summary_json"])
        elif kind == "provider_run":
            _validate_provider_error(data["error_json"])
        elif kind == "cursor" and data["budget_date"] is not None:
            try:
                date.fromisoformat(data["budget_date"])
            except (TypeError, ValueError):
                raise ValueError("archive cursor budget date is invalid") from None

    @staticmethod
    def _validate_references(records: Iterable[tuple[str, dict[str, Any]]]) -> None:
        universes: set[str] = set()
        sources: set[str] = set()
        events: set[str] = set()
        runs: set[str] = set()
        for kind, data in records:
            if kind == "universe":
                universes.add(data["id"])
            elif kind == "source":
                sources.add(data["id"])
            elif kind == "event":
                events.add(data["id"])
            elif kind == "event_source" and (
                data["event_id"] not in events or data["source_item_id"] not in sources
            ):
                raise ValueError("archive event source reference is invalid")
            elif kind in {"event_symbol", "analysis", "review"} and data["event_id"] not in events:
                raise ValueError("archive event reference is invalid")
            elif kind == "run":
                if data.get("universe_id") not in universes:
                    raise ValueError("archive run universe reference is invalid")
                runs.add(data["id"])
            elif kind == "provider_run" and data["run_id"] not in runs:
                raise ValueError("archive provider run reference is invalid")

    @staticmethod
    def _validate_public_transform(records: Iterable[tuple[str, dict[str, Any]]]) -> None:
        events: dict[str, dict[str, Any]] = {}
        symbols: dict[str, list[dict[str, Any]]] = {}
        analysis_event_ids: list[str] = []
        for kind, data in records:
            if kind == "universe" and any(
                item.get("is_holding") is not False for item in data["identities"]
            ):
                raise ValueError("public archive contains holding data")
            if kind == "event":
                events[data["id"]] = data
            elif kind == "event_symbol":
                if data.get("is_holding") is not False:
                    raise ValueError("public archive contains holding data")
                symbols.setdefault(data["event_id"], []).append(data)
            elif kind == "analysis":
                analysis_event_ids.append(data["event_id"])
        for event_id, event in events.items():
            reasons = event.get("importance_reasons_json")
            if not isinstance(reasons, list) or any(
                not isinstance(reason, dict)
                or reason.get("rule") == "holding"
                or type(reason.get("points")) is not int
                for reason in reasons
            ):
                raise ValueError("public archive importance is invalid")
            score = min(100, max(0, sum(reason["points"] for reason in reasons)))
            event_symbols = symbols.get(event_id, [])
            confidences = [item.get("confidence") for item in event_symbols]
            if any(
                type(value) not in {int, float} or isinstance(value, bool) for value in confidences
            ):
                raise ValueError("public archive symbol confidence is invalid")
            minimum_confidence = min(confidences, default=1.0)
            expected = classify_importance(score, float(minimum_confidence)).value
            if event.get("importance_score") != score or event.get("importance") != expected:
                raise ValueError("public archive importance is invalid")
        for event_id in analysis_event_ids:
            event = events[event_id]
            eligible = event["importance"] in {
                NewsImportance.CRITICAL.value,
                NewsImportance.HIGH.value,
            } or any(item.get("is_top30") is True for item in symbols.get(event_id, []))
            if not eligible:
                raise ValueError("public archive contains holding-only analysis")

    def _import_record(self, session: Session, kind: str, data: dict[str, Any]) -> None:
        if kind == "universe":
            identities = data.get("identities")
            if not isinstance(identities, list) or data.get("symbol_count") != len(identities):
                raise ValueError("archive universe identities are invalid")
            values = {key: data[key] for key in ("id", "mode", "source_state", "symbol_count")}
            values.update(
                screening_id=None,
                market_snapshot_id=None,
                created_at=_dt(data["created_at"], "created_at"),
            )
            row = session.get(NewsUniverseSnapshotORM, data["id"])
            if row is None:
                session.add(NewsUniverseSnapshotORM(**values))
                session.flush()
                for item in identities:
                    session.add(NewsUniverseSymbolORM(universe_id=data["id"], **item))
                return
            existing = _export_records_for_universe(session, row.id)
            if _canonical(existing) != _canonical(
                {**data, "screening_id": None, "market_snapshot_id": None}
            ):
                raise ValueError("archive immutable universe conflicts")
            return
        model, values, key = self._model_values(kind, data)
        if kind == "event_source":
            existing = session.scalar(
                select(NewsEventSourceORM).where(
                    NewsEventSourceORM.event_id == data["event_id"],
                    NewsEventSourceORM.source_item_id == data["source_item_id"],
                )
            )
        elif kind == "event_symbol":
            existing = session.scalar(
                select(NewsEventSymbolORM).where(
                    NewsEventSymbolORM.event_id == data["event_id"],
                    NewsEventSymbolORM.ticker == data["ticker"],
                )
            )
        elif kind == "provider_run":
            existing = session.scalar(
                select(NewsProviderRunItemORM).where(
                    NewsProviderRunItemORM.run_id == data["run_id"],
                    NewsProviderRunItemORM.provider == data["provider"],
                )
            )
        elif kind == "cursor":
            existing = session.scalar(
                select(NewsProviderCursorORM).where(
                    NewsProviderCursorORM.provider == data["provider"],
                    NewsProviderCursorORM.scope == data["scope"],
                )
            )
            if existing is not None:
                imported_at = values["updated_at"]
                current_at = (
                    existing.updated_at.replace(tzinfo=UTC)
                    if existing.updated_at.tzinfo is None
                    else existing.updated_at.astimezone(UTC)
                )
                if imported_at < current_at:
                    return
                if imported_at == current_at:
                    if _canonical(_orm_data(existing, values)) != _canonical(values):
                        raise ValueError("archive cursor conflicts at equal timestamp")
                    return
                for field, value in values.items():
                    if field not in {"provider", "scope"}:
                        setattr(existing, field, value)
                return
        else:
            existing = session.get(model, key)
        if existing is None:
            session.add(model(**values))
            return
        if _canonical(_orm_data(existing, values)) != _canonical(values):
            raise ValueError("archive immutable record conflicts")

    @staticmethod
    def _model_values(kind: str, data: dict[str, Any]) -> tuple[type[Any], dict[str, Any], object]:
        datetime_fields = {
            "source": {"published_at", "event_at", "fetched_at"},
            "event": {"published_at", "event_at", "first_seen_at", "last_seen_at", "created_at"},
            "analysis": {"created_at"},
            "run": {"scheduled_for", "started_at", "completed_at"},
            "provider_run": {"last_success_at", "retry_after"},
            "cursor": {"last_success_at", "circuit_open_until", "updated_at"},
            "review": {"created_at"},
        }.get(kind, set())
        values = dict(data)
        for field in datetime_fields:
            values[field] = _dt(values.get(field), field, optional=values.get(field) is None)
        if kind == "cursor" and values.get("budget_date") is not None:
            values["budget_date"] = date.fromisoformat(values["budget_date"])
        models = {
            "source": NewsSourceItemORM,
            "event": NewsEventORM,
            "event_source": NewsEventSourceORM,
            "event_symbol": NewsEventSymbolORM,
            "analysis": NewsAiAnalysisORM,
            "run": NewsIngestionRunORM,
            "provider_run": NewsProviderRunItemORM,
            "cursor": NewsProviderCursorORM,
            "review": NewsEventReviewORM,
        }
        model = models[kind]
        if kind == "run":
            values["generic_run_id"] = None
        key: object = data.get("id")
        if kind == "event_source":
            key = (data["event_id"], data["source_item_id"])
        elif kind == "event_symbol":
            key = (data["event_id"], data["ticker"])
        elif kind == "provider_run":
            key = (data["run_id"], data["provider"])
        elif kind == "cursor":
            key = (data["provider"], data["scope"])
        return model, values, key


def _orm_data(row: Any, expected: Mapping[str, Any]) -> dict[str, Any]:
    return {key: getattr(row, key) for key in expected}


def _export_records_for_universe(session: Session, universe_id: str) -> dict[str, Any]:
    row = session.get(NewsUniverseSnapshotORM, universe_id)
    if row is None:
        raise ValueError("archive universe is missing")
    identities = [
        {
            "ticker": item.ticker,
            "name": item.name,
            "sector": item.sector,
            "cik": item.cik,
            "rank": item.rank,
            "is_top30": item.is_top30,
            "is_holding": item.is_holding,
        }
        for item in session.scalars(
            select(NewsUniverseSymbolORM)
            .where(NewsUniverseSymbolORM.universe_id == universe_id)
            .order_by(NewsUniverseSymbolORM.ticker)
        ).all()
    ]
    return {
        "id": row.id,
        "screening_id": None,
        "market_snapshot_id": None,
        "mode": row.mode,
        "source_state": row.source_state,
        "symbol_count": row.symbol_count,
        "created_at": row.created_at,
        "identities": identities,
    }
