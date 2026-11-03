from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any

import pandas as pd
from sqlalchemy import select

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import (
    DUAL_SOURCE_CORPORATE_ACTION_SOURCE,
    FORMAL_CORPORATE_ACTION_SOURCE,
    LEGACY_CORPORATE_ACTION_SOURCE,
    CorporateActionMatch,
    CorporateActionRecord,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import FACTOR_PROMOTION_V1
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import (
    BarEvidence,
    BenchmarkInput,
    CalendarEvidence,
    CorporateAction,
    CorporateActionEvidence,
    MembershipEvidence,
    PortfolioBacktestEvidenceBundle,
    SimulationBounds,
    _repository_evidence_bundle,
)
from us_stock_quant.domain.universe_history import (
    POINT_IN_TIME_LOOKBACK_SESSIONS,
    POINT_IN_TIME_MINIMUM_MEMBER_COVERAGE,
    POINT_IN_TIME_MINIMUM_OBSERVATION_RATIO,
    POINT_IN_TIME_TARGET_SIZE,
    build_point_in_time_liquid_membership,
    membership_by_session,
    point_in_time_liquid_membership_policy,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.orm import (
    CorporateActionEventORM,
    CorporateActionMatchORM,
    DataSnapshotORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore, SnapshotValidationError

_CONTEXT_KEYS = frozenset(
    {
        "schema_version",
        "mode",
        "run_id",
        "created_at",
        "snapshot_id",
        "snapshot_checksum",
        "latest_session",
        "strategy_id",
        "strategy_status",
        "strategy_evidence",
        "factor_studies",
        "portfolio",
        "include_trading_reports",
        "trading_reports",
        "question",
        "market_data",
        "files",
        "publication",
        "context_checksum",
    }
)
_MARKET_DATA_KEYS = frozenset(
    {
        "symbols",
        "prediction_assets",
        "benchmark",
        "common_sessions",
        "calendar",
        "expected_sessions",
        "first_session",
        "last_session",
        "price_basis",
        "volume_basis",
        "adjusted_close_basis",
        "corporate_action_evidence",
        "benchmark_source",
        "membership_manifest",
    }
)
_OPTIONAL_MARKET_DATA_KEYS = frozenset(
    {
        "vwap_evidence",
        "vwap_receipt_id",
        "benchmark_evidence",
        "corporate_action_match_checksums",
        "partitions",
        "security_identity_manifest",
        "risk_exposure_manifest",
    }
)
_FILE_KEYS = frozenset({"path", "rows", "bytes", "sha256"})
_BAR_COLUMNS = ["date", "open", "high", "low", "close", "adjusted_close", "volume"]
_VWAP_COLUMNS = ["date", "ticker", "vwap", "vwap_provider", "vwap_available_at"]
_BENCHMARK_COLUMNS = ["date", "level", "available_at"]
_REQUIRED_BENCHMARKS = frozenset(("SPY", "QQQ", "formal_strategy"))
_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024


def _strict_json(data: bytes, *, field: str) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate {field} keys")
            result[key] = value
        return result

    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{field} is unreadable") from error
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return value


def _relative_path(value: object, *, field: str) -> PurePosixPath:
    if type(value) is not str:
        raise ValueError(f"{field} is invalid")
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"{field} is invalid")
    return path


def _regular_bytes(root: Path, relative: PurePosixPath, *, field: str) -> bytes:
    current = root
    for part in relative.parts[:-1]:
        current /= part
        try:
            metadata = os.lstat(current)
        except OSError:
            raise ValueError(f"{field} is missing") from None
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise ValueError(f"{field} path is unsafe")
    path = root.joinpath(*relative.parts)
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ValueError(f"{field} is missing") from None
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_nlink != 1
        or metadata.st_size > _MAX_ARTIFACT_BYTES
    ):
        raise ValueError(f"{field} path is unsafe")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        data = b""
        while len(data) <= _MAX_ARTIFACT_BYTES:
            block = os.read(descriptor, min(1024 * 1024, _MAX_ARTIFACT_BYTES + 1 - len(data)))
            if not block:
                break
            data += block
    finally:
        os.close(descriptor)
    if len(data) > _MAX_ARTIFACT_BYTES:
        raise ValueError(f"{field} is too large")
    return data


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _date(value: object, *, field: str) -> date:
    if type(value) is not str:
        raise ValueError(f"{field} is invalid")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{field} is invalid") from None
    return parsed


def _optional_date(value: object, *, field: str) -> date | None:
    if value is None:
        return None
    return _date(value, field=field)


def _aware(value: object, *, field: str) -> datetime:
    if type(value) is not str:
        raise ValueError(f"{field} is invalid")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{field} is invalid") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} is invalid")
    return parsed.astimezone(UTC)


def _database_aware(value: object, *, field: str) -> datetime:
    if type(value) is not datetime:
        raise ValueError(f"{field} is invalid")
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _persisted_aware(value: object, *, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError(f"{field} is invalid")
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _session_close(calendar: TradingCalendar, session: date) -> datetime:
    return (
        calendar._calendar.session_close(pd.Timestamp(session))  # noqa: SLF001
        .to_pydatetime()
        .astimezone(UTC)
    )


def _csv(data: bytes, *, field: str) -> pd.DataFrame:
    try:
        return pd.read_csv(pd.io.common.BytesIO(data), float_precision="round_trip")
    except Exception as error:
        raise ValueError(f"{field} CSV is invalid") from error


def _csv_bytes(frame: pd.DataFrame) -> bytes:
    return frame.to_csv(index=False, lineterminator="\n").encode()


class ResearchContextBacktestEvidenceRepository:
    """Loads portfolio evidence from one persisted LIVE research context."""

    def __init__(
        self,
        database: Database,
        snapshot_store: SnapshotStore,
        context_root: Path,
        *,
        market_evidence: MarketEvidenceRepository | None = None,
    ) -> None:
        self.database = database
        self.snapshot_store = snapshot_store
        self.context_root = context_root.resolve()
        self.market_evidence = market_evidence

    def load(self, context_snapshot_id: str) -> PortfolioBacktestEvidenceBundle:
        return self._load(context_snapshot_id, development_only=False)

    def load_exploration(self, context_snapshot_id: str) -> PortfolioBacktestEvidenceBundle:
        return self._load(context_snapshot_id, development_only=True)

    def _load(
        self, context_snapshot_id: str, *, development_only: bool
    ) -> PortfolioBacktestEvidenceBundle:
        if (
            type(context_snapshot_id) is not str
            or not context_snapshot_id
            or len(context_snapshot_id) > 64
        ):
            raise ValueError("context snapshot id is invalid")
        with self.database.session_factory() as session:
            context = session.get(ResearchContextSnapshotORM, context_snapshot_id)
            if context is None:
                raise KeyError(context_snapshot_id)
            run = session.get(QuantResearchRunORM, context.run_id)
            if run is None:
                raise ValueError("research context run is missing")
            source_id = context.manifest_json.get("snapshot_id")
            source = session.get(DataSnapshotORM, source_id) if type(source_id) is str else None
            row = {
                "id": context.id,
                "run_id": context.run_id,
                "checksum": context.checksum,
                "relative_path": context.relative_path,
                "manifest": dict(context.manifest_json),
                "created_at": context.created_at,
            }
            run_row = {
                "id": run.id,
                "mode": run.mode,
                "state": run.state,
                "formal_state": run.formal_state,
                "context_id": run.context_id,
                "created_at": run.created_at,
            }
            source_row = (
                None
                if source is None
                else {
                    "id": source.id,
                    "mode": source.mode,
                    "state": source.state,
                    "latest_session": source.latest_session,
                    "manifest": dict(source.manifest_json),
                    "checksum": source.checksum,
                    "created_at": source.created_at,
                }
            )
        manifest, authority, artifacts, records = self._context_authority(row, run_row)
        source_manifest, source_frames = self._source_authority(manifest, source_row)
        return self._materialize(
            row,
            manifest,
            authority,
            artifacts,
            records,
            source_manifest,
            source_frames,
            development_only=development_only,
        )

    def _context_authority(
        self,
        row: Mapping[str, object],
        run: Mapping[str, object],
    ) -> tuple[dict[str, Any], Path, dict[str, bytes], dict[str, Mapping[str, object]]]:
        run_id = row["run_id"]
        if run["id"] != run_id or run["mode"] != "live" or run["context_id"] != row["id"]:
            raise ValueError("backtest evidence requires a bound LIVE research context")
        if run["state"] != "succeeded" or run["formal_state"] != "completed":
            raise ValueError("backtest evidence research run state is invalid")
        expected_relative = f"authorities/{run_id}/context/manifest.json"
        if row["relative_path"] != expected_relative:
            raise ValueError("research context artifact path is invalid")
        relative = _relative_path(row["relative_path"], field="research context artifact path")
        manifest_bytes = _regular_bytes(
            self.context_root, relative, field="research context manifest"
        )
        manifest = _strict_json(manifest_bytes, field="research context manifest")
        if set(manifest) != _CONTEXT_KEYS or manifest != row["manifest"]:
            raise ValueError("research context manifest disagrees with its database row")
        without_checksum = dict(manifest)
        checksum = without_checksum.pop("context_checksum", None)
        if (
            manifest.get("schema_version") != 1
            or manifest.get("mode") != "live"
            or manifest.get("run_id") != run_id
            or checksum != row["checksum"]
            or canonical_checksum(without_checksum) != checksum
            or row["id"] != f"context-{str(checksum)[:24]}"
        ):
            raise ValueError("research context must be an exact LIVE content-addressed manifest")
        manifest_created_at = _aware(manifest["created_at"], field="research context created_at")
        persisted_created_at = _persisted_aware(
            row["created_at"], field="persisted research context created_at"
        )
        if (
            manifest["created_at"] != persisted_created_at.isoformat()
            or manifest_created_at != persisted_created_at
        ):
            raise ValueError("research context manifest created_at disagrees with persistence")
        run_created_at = _persisted_aware(
            run["created_at"], field="persisted research run created_at"
        )
        if run_created_at > persisted_created_at:
            raise ValueError("research run created_at follows its bound research context")
        authority = self.context_root.joinpath(*relative.parts[:-1])
        raw_files = manifest.get("files")
        publication = manifest.get("publication")
        if (
            not isinstance(raw_files, list)
            or not raw_files
            or not isinstance(publication, dict)
            or set(publication) != {"authority_files_checksum", "agent_context_sha256"}
            or publication["authority_files_checksum"] != canonical_checksum(raw_files)
        ):
            raise ValueError("research context publication manifest is invalid")
        artifacts: dict[str, bytes] = {}
        records: dict[str, Mapping[str, object]] = {}
        for item in raw_files:
            if not isinstance(item, dict) or set(item) != _FILE_KEYS:
                raise ValueError("research context artifact row is invalid")
            artifact_relative = _relative_path(item["path"], field="research context artifact path")
            name = artifact_relative.as_posix()
            if name in artifacts:
                raise ValueError("research context artifact rows are duplicated")
            data = _regular_bytes(authority, artifact_relative, field=f"artifact {name}")
            if (
                type(item["rows"]) is not int
                or item["rows"] < 0
                or item["bytes"] != len(data)
                or item["sha256"] != _sha256(data)
            ):
                raise ValueError(f"research context artifact checksum or rows mismatch: {name}")
            artifacts[name] = data
            records[name] = item
        expected = {"manifest.json", *artifacts}
        actual: set[str] = set()
        for path in authority.rglob("*"):
            metadata = os.lstat(path)
            if stat.S_ISLNK(metadata.st_mode):
                raise ValueError("research context artifact path is unsafe")
            if stat.S_ISREG(metadata.st_mode):
                actual.add(path.relative_to(authority).as_posix())
        if actual != expected:
            raise ValueError("research context artifact members are invalid")
        self._validate_artifact_rows(artifacts, records)
        return manifest, authority, artifacts, records

    @staticmethod
    def _validate_artifact_rows(
        artifacts: Mapping[str, bytes],
        records: Mapping[str, Mapping[str, object]],
    ) -> None:
        for name, data in artifacts.items():
            if name.endswith(".csv"):
                rows = len(_csv(data, field=name))
            else:
                value = _strict_json(data, field=name)
                if name == "development-membership.json":
                    rows = len(value.get("membership", []))
                elif name == "dataset-package.json":
                    rows = len(value.get("assets", []))
                elif name == "research-request.json":
                    rows = 1
                elif name == "news-evidence.json":
                    rows = len(value.get("events", [])) + len(value.get("provider_runs", []))
                elif name in {
                    "corporate-actions.json",
                    "market-evidence/corporate-actions.json",
                }:
                    rows = len(value.get("actions", []))
                elif name in {
                    "vwap/provider-vwap-receipt.json",
                    "market-evidence/vwap-receipt.json",
                }:
                    rows = 1
                else:
                    raise ValueError(f"research context artifact is not allowlisted: {name}")
            if rows != records[name]["rows"]:
                raise ValueError(f"research context artifact rows mismatch: {name}")

    def _source_authority(
        self,
        context: Mapping[str, object],
        source: Mapping[str, object] | None,
    ) -> tuple[dict[str, Any], dict[str, pd.DataFrame]]:
        if source is None or source["mode"] != "live":
            raise ValueError("research context source snapshot must be LIVE")
        if source["state"] not in {"fresh", "partial"}:
            raise ValueError("research context source snapshot state is invalid")
        persisted_manifest = source.get("manifest")
        manifest_checksum = (
            persisted_manifest.get("checksum") if isinstance(persisted_manifest, Mapping) else None
        )
        metadata = (
            persisted_manifest.get("metadata") if isinstance(persisted_manifest, Mapping) else None
        )
        dataset_checksum = (
            metadata.get("dataset_checksum") if isinstance(metadata, Mapping) else None
        )
        if (
            source["id"] != context["snapshot_id"]
            or manifest_checksum != context["snapshot_checksum"]
            or source["checksum"] not in {manifest_checksum, dataset_checksum}
        ):
            raise ValueError("research context source snapshot identity mismatch")
        try:
            disk_manifest = self.snapshot_store.manifest_for(DataMode.LIVE, str(source["id"]))
            frames = self.snapshot_store.read_frames(
                disk_manifest, {"bars", "market", "universe_history"}
            )
        except SnapshotValidationError as error:
            raise ValueError("source snapshot artifact validation failed") from error
        if (
            disk_manifest != persisted_manifest
            or disk_manifest["checksum"] != context["snapshot_checksum"]
        ):
            raise ValueError("source snapshot manifest disagrees with its database row")
        cutoff = _date(context["latest_session"], field="research context cutoff")
        raw_source_cutoff = source["latest_session"]
        if type(raw_source_cutoff) is not date:
            raise ValueError("source snapshot cutoff is invalid")
        source_cutoff = raw_source_cutoff
        context_created_at = _aware(context["created_at"], field="research context created_at")
        source_created_at = _persisted_aware(
            source["created_at"], field="persisted source snapshot created_at"
        )
        disk_created_at = _aware(
            disk_manifest["created_at"], field="source snapshot manifest created_at"
        )
        if source_created_at > context_created_at or disk_created_at > context_created_at:
            raise ValueError("source snapshot created_at follows its research context")
        self._validate_source_cutoff(frames, source_cutoff)
        self._validate_hidden_holdout(frames["market"], cutoff, source_cutoff)
        return disk_manifest, frames

    @staticmethod
    def _validate_source_cutoff(frames: Mapping[str, pd.DataFrame], cutoff: date) -> None:
        for name, column in (
            ("bars", "session"),
            ("market", "session"),
            ("universe_history", "effective_date"),
        ):
            frame = frames[name]
            if column not in frame:
                raise ValueError(f"source snapshot {name} as-of column is missing")
            try:
                observed = tuple(pd.Timestamp(value).date() for value in frame[column])
            except (TypeError, ValueError):
                raise ValueError(f"source snapshot {name} as-of values are invalid") from None
            if any(value > cutoff for value in observed):
                raise ValueError(f"source snapshot {name} content exceeds the context cutoff")

    @staticmethod
    def _validate_hidden_holdout(market: pd.DataFrame, cutoff: date, source_cutoff: date) -> None:
        if not {"session", "series"} <= set(market):
            raise ValueError("source snapshot market cutoff evidence is missing")
        try:
            spy = market.loc[market["series"].astype(str).str.upper().eq("SPY"), "session"].map(
                lambda value: pd.Timestamp(value).date()
            )
        except (TypeError, ValueError):
            raise ValueError("source snapshot market cutoff evidence is invalid") from None
        sessions = tuple(spy.sort_values(kind="stable"))
        if (
            not sessions
            or len(sessions) != len(set(sessions))
            or sessions[-1] != source_cutoff
            or cutoff not in sessions
        ):
            raise ValueError("source snapshot market cutoff evidence is invalid")
        calendar = TradingCalendar()
        expected = tuple(
            item.date()
            for item in calendar._calendar.sessions_in_range(  # noqa: SLF001
                sessions[0], sessions[-1]
            )
        )
        if sessions != expected:
            raise ValueError("source snapshot SPY calendar axis is incomplete")
        hidden = sessions[sessions.index(cutoff) + 1 :]
        if hidden and len(hidden) != FACTOR_PROMOTION_V1.holdout_sessions:
            raise ValueError("research context hidden source holdout is not exact")

    def _materialize(
        self,
        row: Mapping[str, object],
        manifest: Mapping[str, object],
        authority: Path,
        artifacts: Mapping[str, bytes],
        records: Mapping[str, Mapping[str, object]],
        source_manifest: Mapping[str, object],
        source_frames: Mapping[str, pd.DataFrame],
        *,
        development_only: bool,
    ) -> PortfolioBacktestEvidenceBundle:
        del authority
        market_data = manifest.get("market_data")
        if (
            not isinstance(market_data, dict)
            or not _MARKET_DATA_KEYS.issubset(market_data)
            or not set(market_data).issubset(_MARKET_DATA_KEYS | _OPTIONAL_MARKET_DATA_KEYS)
        ):
            raise ValueError("research context market data manifest is invalid")
        for key, expected_path in (
            ("security_identity_manifest", "security-identities.csv"),
            ("risk_exposure_manifest", "risk-exposures.csv"),
        ):
            reference = market_data.get(key)
            artifact_present = expected_path in artifacts
            if reference is None:
                if artifact_present:
                    raise ValueError(f"research context {key} artifact is unbound")
            elif reference != expected_path or not artifact_present:
                raise ValueError(f"research context {key} artifact is incomplete")
        if (
            market_data["calendar"] != "XNYS"
            or market_data["price_basis"] != "raw_tradeable"
            or market_data["volume_basis"] != "raw_shares"
            or market_data["adjusted_close_basis"] != "split_and_dividend_adjusted"
            or market_data["benchmark"] != "SPY"
            or market_data["benchmark_source"] != "snapshot.market.SPY.adjusted_close"
            or market_data["membership_manifest"] != "development-membership.json"
        ):
            raise ValueError("research context market data provenance is invalid")
        raw_sessions = market_data["expected_sessions"]
        if not isinstance(raw_sessions, list) or not raw_sessions:
            raise ValueError("research context calendar axis is invalid")
        sessions = tuple(_date(item, field="research context session") for item in raw_sessions)
        if len(sessions) != len(set(sessions)) or sessions != tuple(sorted(sessions)):
            raise ValueError("research context calendar axis is invalid")
        cutoff = _date(manifest["latest_session"], field="research context cutoff")
        if (
            market_data["first_session"] != sessions[0].isoformat()
            or market_data["last_session"] != sessions[-1].isoformat()
            or cutoff != sessions[-1]
        ):
            raise ValueError("research context as-of cutoff is invalid")
        calendar = TradingCalendar()
        expected_axis = tuple(
            item.date()
            for item in calendar._calendar.sessions_in_range(  # noqa: SLF001
                sessions[0], sessions[-1]
            )
        )
        if sessions != expected_axis:
            raise ValueError("research context calendar axis is not exact XNYS")
        symbols = market_data["symbols"]
        if (
            not isinstance(symbols, list)
            or not symbols
            or symbols != sorted(symbols)
            or len(symbols) != len(set(symbols))
            or market_data["prediction_assets"] != symbols
        ):
            raise ValueError("research context symbols are invalid")
        membership, membership_checksum = self._membership(
            artifacts,
            source_frames["universe_history"],
            source_frames["bars"],
            source_frames["market"],
            sessions,
            tuple(symbols),
            market_partitions=market_data.get("partitions"),
        )
        provider = self._provider(artifacts, source_manifest, tuple(symbols), cutoff)
        bars_frame = self._bars(
            artifacts,
            records,
            source_frames["bars"],
            membership,
            sessions,
            tuple(symbols),
            cutoff,
        )
        context_created_at = _aware(manifest["created_at"], field="research context created_at")
        bars_frame = self._vwap(
            artifacts,
            market_data,
            bars_frame,
            cutoff=cutoff,
            context_created_at=context_created_at,
        )
        corporate_actions = self._corporate_actions(
            artifacts,
            market_data["corporate_action_evidence"],
            tuple(symbols),
            min(bars_frame["session"]),
            max(bars_frame["session"]),
            context_created_at,
        )
        benchmarks = self._benchmarks(
            artifacts,
            records,
            source_frames["market"],
            sessions,
            calendar,
            market_data=market_data,
            strategy_id=str(manifest["strategy_id"]),
            context_created_at=context_created_at,
        )
        output_sessions = sessions
        if development_only:
            if len(sessions) <= 252:
                raise ValueError("development evidence axis is unavailable")
            output_sessions = sessions[:-252]
            visible = set(output_sessions)
            membership = {
                session: members for session, members in membership.items() if session in visible
            }
            bars_frame = bars_frame.loc[bars_frame["session"].isin(visible)].copy()
            action_symbols = tuple(sorted(str(item) for item in bars_frame["ticker"].unique()))
            actions = tuple(
                item
                for item in corporate_actions.actions
                if item.ex_session in visible and item.ticker in action_symbols
            )
            if corporate_actions.status == "complete":
                corporate_actions = CorporateActionEvidence.complete(
                    source=corporate_actions.source,
                    source_checksum=corporate_actions.source_checksum,
                    symbols=action_symbols,
                    start_session=output_sessions[0],
                    end_session=output_sessions[-1],
                    actions=actions,
                )
            else:
                corporate_actions = CorporateActionEvidence.unavailable(
                    source=corporate_actions.source,
                    source_checksum=corporate_actions.source_checksum,
                    symbols=action_symbols,
                    start_session=output_sessions[0],
                    end_session=output_sessions[-1],
                    reason=corporate_actions.reason or "corporate_action_evidence_unavailable",
                )
            redacted_benchmarks: dict[str, BenchmarkInput] = {}
            for name, benchmark in benchmarks.items():
                levels = tuple(item for item in benchmark.levels_data if item.session in visible)
                series = pd.Series(
                    [item.value for item in levels],
                    index=[item.session for item in levels],
                    dtype=float,
                )
                redacted_benchmarks[name] = BenchmarkInput.levels(
                    series,
                    available_at={item.session: item.available_at for item in levels},
                    source=benchmark.source,
                    source_checksum=benchmark.source_checksum,
                    price_basis=benchmark.price_basis,
                )
            benchmarks = redacted_benchmarks
        bars = BarEvidence.from_snapshot(
            bars_frame,
            provider=provider,
            snapshot_id=str(manifest["snapshot_id"]),
            snapshot_checksum=str(manifest["snapshot_checksum"]),
            corporate_actions=corporate_actions,
        )
        membership_evidence = MembershipEvidence.from_snapshot(
            membership,
            available_at={session: _session_close(calendar, session) for session in membership},
            source="research-context-development-membership",
            source_checksum=membership_checksum,
        )
        calendar_evidence = CalendarEvidence.from_calendar(
            calendar,
            SimulationBounds(output_sessions[0], calendar.next_session(output_sessions[-1])),
        )
        return _repository_evidence_bundle(
            context_snapshot_id=str(row["id"]),
            context_checksum=str(row["checksum"]),
            mode="live",
            bars=bars,
            membership=membership_evidence,
            benchmarks=benchmarks,
            calendar=calendar_evidence,
        )

    @staticmethod
    def _membership(
        artifacts: Mapping[str, bytes],
        source: pd.DataFrame,
        source_bars: pd.DataFrame,
        source_market: pd.DataFrame,
        sessions: tuple[date, ...],
        symbols: tuple[str, ...],
        *,
        market_partitions: object = None,
    ) -> tuple[dict[date, set[str]], str]:
        try:
            data = artifacts["development-membership.json"]
        except KeyError:
            raise ValueError("research context membership artifact is missing") from None
        value = _strict_json(data, field="development membership")
        common_keys = {
            "schema_version",
            "calendar",
            "first_session",
            "last_session",
            "asset_union",
            "membership",
        }
        if value.get("schema_version") == 1:
            if set(value) != common_keys or market_partitions is not None:
                raise ValueError("research context membership manifest is invalid")
            selection: dict[str, object] = {"method": "exact_historical_membership"}
        elif value.get("schema_version") == 2:
            if (
                set(value) != common_keys | {"selection"}
                or not isinstance(value.get("selection"), dict)
                or market_partitions is not None
            ):
                raise ValueError("research context membership manifest is invalid")
            selection = value["selection"]
        elif value.get("schema_version") == 3:
            partition_keys = (
                "warmup_sessions",
                "development_sessions",
                "factor_holdout_sessions",
                "factor_to_strategy_embargo_sessions",
                "strategy_holdout_sessions",
            )
            partitions = value.get("partitions")
            if (
                set(value) != common_keys | {"selection", "partitions"}
                or not isinstance(value.get("selection"), dict)
                or not isinstance(partitions, dict)
                or set(partitions) != set(partition_keys)
                or partitions != market_partitions
            ):
                raise ValueError("research context membership partition authority is invalid")
            partition_axis: list[str] = []
            for key in partition_keys:
                raw_partition = partitions[key]
                if (
                    not isinstance(raw_partition, list)
                    or not raw_partition
                    or not all(type(item) is str for item in raw_partition)
                ):
                    raise ValueError("research context membership partition authority is invalid")
                partition_axis.extend(raw_partition)
            if partition_axis != [session.isoformat() for session in sessions]:
                raise ValueError("research context membership partition authority is invalid")
            selection = value["selection"]
        else:
            raise ValueError("research context membership manifest is invalid")
        if (
            value.get("calendar") != "XNYS"
            or value.get("first_session") != sessions[0].isoformat()
            or value.get("last_session") != sessions[-1].isoformat()
            or value.get("asset_union") != list(symbols)
        ):
            raise ValueError("research context membership manifest is invalid")
        rows = value["membership"]
        if not isinstance(rows, list) or len(rows) != len(sessions):
            raise ValueError("research context membership axis is invalid")
        result: dict[date, set[str]] = {}
        for expected, item in zip(sessions, rows, strict=True):
            if (
                not isinstance(item, dict)
                or set(item) != {"session", "symbols"}
                or item["session"] != expected.isoformat()
                or not isinstance(item["symbols"], list)
                or item["symbols"] != sorted(item["symbols"])
                or not item["symbols"]
                or not set(item["symbols"]).issubset(symbols)
            ):
                raise ValueError("research context membership row is invalid")
            result[expected] = set(item["symbols"])
        if sorted({symbol for members in result.values() for symbol in members}) != list(symbols):
            raise ValueError("research context membership asset union is invalid")
        history = membership_by_session(source)
        if selection == {"method": "exact_historical_membership"}:
            for session, members in result.items():
                applicable = [effective for effective in history if effective <= session]
                if not applicable or history[max(applicable)] - {"SPY"} != members:
                    raise ValueError("research context membership disagrees with source snapshot")
        elif selection == point_in_time_liquid_membership_policy():
            if not {"session", "series"} <= set(source_market):
                raise ValueError("research context membership source calendar is invalid")
            source_axis = source_market.loc[
                source_market["series"].astype(str).str.upper().eq("SPY"), "session"
            ]
            source_sessions = tuple(
                sorted(
                    {
                        pd.Timestamp(item).date()
                        for item in source_axis
                        if pd.Timestamp(item).date() <= sessions[-1]
                    }
                )
            )
            if (
                len(source_sessions) <= POINT_IN_TIME_LOOKBACK_SESSIONS
                or sessions[0] not in source_sessions
            ):
                raise ValueError("research context membership source calendar is invalid")
            selected = build_point_in_time_liquid_membership(
                history,
                source_sessions,
                source_bars,
                target_size=POINT_IN_TIME_TARGET_SIZE,
                lookback_sessions=POINT_IN_TIME_LOOKBACK_SESSIONS,
                minimum_observation_ratio=POINT_IN_TIME_MINIMUM_OBSERVATION_RATIO,
                minimum_member_coverage=POINT_IN_TIME_MINIMUM_MEMBER_COVERAGE,
            )
            expected = {
                session: set(selected[session]) for session in sessions if session in selected
            }
            if expected != result:
                raise ValueError("research context membership disagrees with source snapshot")
        else:
            raise ValueError("research context membership selection policy is invalid")
        return result, _sha256(data)

    @staticmethod
    def _provider(
        artifacts: Mapping[str, bytes],
        source_manifest: Mapping[str, object],
        symbols: tuple[str, ...],
        cutoff: date,
    ) -> str:
        try:
            package = _strict_json(artifacts["dataset-package.json"], field="dataset package")
            provider = package["provider"]["name"]
            assets = package["assets"]
            source_provider = source_manifest["metadata"].get("provider", "northstar-live")  # type: ignore[union-attr]
        except (KeyError, TypeError, AttributeError):
            raise ValueError("research context provider provenance is invalid") from None
        if (
            provider != source_provider
            or package.get("priceAdjustment") != "raw"
            or package.get("version") != cutoff.isoformat()
            or not isinstance(assets, list)
            or [item.get("symbol") for item in assets if isinstance(item, dict)] != list(symbols)
            or [item.get("path") for item in assets if isinstance(item, dict)]
            != [f"ohlcv/{symbol}.csv" for symbol in symbols]
        ):
            raise ValueError("research context provider provenance is invalid")
        return str(provider)

    @staticmethod
    def _bars(
        artifacts: Mapping[str, bytes],
        records: Mapping[str, Mapping[str, object]],
        source: pd.DataFrame,
        membership: Mapping[date, set[str]],
        sessions: tuple[date, ...],
        symbols: tuple[str, ...],
        cutoff: date,
    ) -> pd.DataFrame:
        required = {"session", "ticker", "open", "high", "low", "close", "adjusted_close", "volume"}
        if not required <= set(source):
            raise ValueError("source snapshot bars schema is invalid")
        normalized = source.copy()
        normalized["session"] = pd.to_datetime(normalized["session"]).dt.date
        normalized["ticker"] = normalized["ticker"].astype(str).str.upper()
        member_grid = {
            (session, symbol) for session, members in membership.items() for symbol in members
        }
        normalized = normalized.loc[
            [
                (session, ticker) in member_grid
                for session, ticker in normalized[["session", "ticker"]].itertuples(
                    index=False, name=None
                )
            ]
        ]
        frames: list[pd.DataFrame] = []
        for symbol in symbols:
            name = f"ohlcv/{symbol}.csv"
            if name not in artifacts:
                raise ValueError("research context bar artifact is missing")
            actual = _csv(artifacts[name], field=name)
            if list(actual.columns) != _BAR_COLUMNS:
                if any(column.startswith("vwap") for column in actual.columns):
                    raise ValueError("VWAP is accepted only from a trusted provider artifact")
                raise ValueError("research context bar artifact schema is invalid")
            actual_sessions = tuple(_date(value, field="bar session") for value in actual["date"])
            if any(session > cutoff for session in actual_sessions):
                raise ValueError("research context bar row exceeds the as-of cutoff")
            expected_source = normalized.loc[normalized["ticker"].eq(symbol)].sort_values(
                "session", kind="stable"
            )
            expected = pd.DataFrame(
                {
                    "date": expected_source["session"].astype(str),
                    "open": expected_source["open"],
                    "high": expected_source["high"],
                    "low": expected_source["low"],
                    "close": expected_source["close"],
                    "adjusted_close": expected_source["adjusted_close"],
                    "volume": expected_source["volume"],
                }
            )
            if artifacts[name] != _csv_bytes(expected) or records[name]["rows"] != len(expected):
                raise ValueError("research context bars disagree with source snapshot")
            actual.insert(1, "ticker", symbol)
            actual = actual.rename(columns={"date": "session"})
            actual["session"] = list(actual_sessions)
            frames.append(actual)
        result = pd.concat(frames, ignore_index=True)
        if result.empty or not set(result["session"]).issubset(sessions):
            raise ValueError("research context bars are outside the exact calendar axis")
        return result

    def _vwap(
        self,
        artifacts: Mapping[str, bytes],
        market_data: Mapping[str, object],
        bars: pd.DataFrame,
        *,
        cutoff: date,
        context_created_at: datetime,
    ) -> pd.DataFrame:
        raw = market_data.get("vwap_evidence")
        if raw is None:
            return bars
        if isinstance(raw, dict) and raw.get("status") == "unavailable":
            if (
                set(raw) != {"status", "reason", "retryable"}
                or type(raw.get("reason")) is not str
                or type(raw.get("retryable")) is not bool
            ):
                raise ValueError("VWAP provider provenance is invalid")
            return bars
        legacy = isinstance(raw, dict) and set(raw) == {"status", "artifact", "provider"}
        if (
            not isinstance(raw, dict)
            or set(raw)
            not in (
                {"status", "artifact", "provider"},
                {"status", "artifact", "provider", "receipt_artifact", "receipt_id"},
            )
            or raw["status"] != "complete"
            or type(raw["artifact"]) is not str
            or type(raw["provider"]) is not str
        ):
            raise ValueError("VWAP provider provenance is invalid")
        try:
            frame = _csv(artifacts[raw["artifact"]], field="VWAP artifact")
        except KeyError:
            raise ValueError("VWAP provider artifact is missing") from None
        if list(frame.columns) != _VWAP_COLUMNS or set(frame["vwap_provider"]) != {raw["provider"]}:
            raise ValueError("VWAP provider provenance is invalid")
        frame["date"] = frame["date"].map(lambda value: _date(value, field="VWAP session"))
        frame["vwap_available_at"] = frame["vwap_available_at"].map(
            lambda value: _aware(value, field="VWAP available_at")
        )
        frame = frame.rename(columns={"date": "session"})
        if frame.duplicated(["session", "ticker"]).any():
            raise ValueError("VWAP provider artifact rows are duplicated")
        for value in frame["vwap"]:
            if isinstance(value, bool):
                raise ValueError("VWAP artifact values are invalid")
            try:
                normalized = float(value)
            except (TypeError, ValueError):
                raise ValueError("VWAP artifact values are invalid") from None
            if not math.isfinite(normalized) or normalized <= 0:
                raise ValueError("VWAP artifact values are invalid")
        if any(frame["session"] > cutoff) or any(frame["vwap_available_at"] > context_created_at):
            raise ValueError("VWAP artifact content exceeds the research context as-of")
        calendar = TradingCalendar()
        for session, available_at in frame[["session", "vwap_available_at"]].itertuples(
            index=False, name=None
        ):
            next_open = (
                calendar._calendar.session_open(  # noqa: SLF001
                    pd.Timestamp(calendar.next_session(session))
                )
                .to_pydatetime()
                .astimezone(UTC)
            )
            if not _session_close(calendar, session) <= available_at < next_open:
                raise ValueError("VWAP artifact availability is outside the exact session")
        if set(frame[["session", "ticker"]].itertuples(index=False, name=None)) != set(
            bars[["session", "ticker"]].itertuples(index=False, name=None)
        ):
            raise ValueError("VWAP provider artifact does not cover exact bar rows")
        if legacy:
            return bars
        if (
            self.market_evidence is None
            or raw["provider"] != "alpaca-sip-vwap"
            or market_data.get("vwap_receipt_id") != raw["receipt_id"]
            or type(raw["receipt_artifact"]) is not str
            or type(raw["receipt_id"]) is not str
        ):
            raise ValueError("VWAP evidence authority is invalid")
        try:
            receipt_payload = _strict_json(
                artifacts[raw["receipt_artifact"]], field="VWAP receipt artifact"
            )
            receipt = self.market_evidence.receipt(raw["receipt_id"])
            request = self.market_evidence.request(raw["receipt_id"])
            stored_rows = self.market_evidence.daily_bars(raw["receipt_id"])
        except (KeyError, LookupError, ValueError):
            raise ValueError("VWAP evidence authority is invalid") from None
        expected_receipt = {
            "schema_version": 1,
            "receipt_id": receipt.id,
            "request_checksum": request.checksum,
            "content_checksum": receipt.content_checksum,
            "page_checksums": list(receipt.page_checksums),
            "row_checksums": list(receipt.row_checksums),
            "parser_version": receipt.parser_version,
            "received_at": receipt.received_at.isoformat(),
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
        }
        if receipt_payload != expected_receipt:
            raise ValueError("VWAP evidence authority is invalid")
        if (
            request.provider != "alpaca_sip"
            or request.kind != "daily_bars"
            or request.feed != "sip"
            or request.timeframe != "1Day"
            or request.adjustment != "raw"
            or request.symbols != tuple(sorted(str(item) for item in bars["ticker"].unique()))
            or request.start != min(bars["session"])
            or request.end != max(bars["session"])
            or receipt.received_at > context_created_at
        ):
            raise ValueError("VWAP evidence authority is invalid")
        bar_keys = set(bars[["session", "ticker"]].itertuples(index=False, name=None))
        row_by_key = {
            (row.session, row.ticker): row
            for row in stored_rows
            if (row.session, row.ticker) in bar_keys
        }
        if set(row_by_key) != bar_keys:
            raise ValueError("VWAP evidence authority is invalid")
        for session, ticker, vwap, available_at in frame[
            ["session", "ticker", "vwap", "vwap_available_at"]
        ].itertuples(index=False, name=None):
            stored = row_by_key[(session, ticker)]
            if float(vwap) != stored.vwap or available_at != stored.available_at:
                raise ValueError("VWAP evidence authority is invalid")
        merged = bars.merge(
            frame,
            on=["session", "ticker"],
            how="left",
            validate="one_to_one",
        )
        return merged

    def _corporate_actions(
        self,
        artifacts: Mapping[str, bytes],
        raw: object,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        context_created_at: datetime,
    ) -> CorporateActionEvidence:
        if raw == {
            "status": "unavailable",
            "reason": "source_does_not_publish_point_in_time_actions",
        }:
            checksum = canonical_checksum(raw)
            return CorporateActionEvidence.unavailable(
                source="research-context-manifest",
                source_checksum=checksum,
                symbols=symbols,
                start_session=start,
                end_session=end,
                reason="source_does_not_publish_point_in_time_actions",
            )
        if isinstance(raw, dict) and raw.get("status") == "unavailable":
            if set(raw) == {"status", "reason", "retryable"}:
                valid = type(raw.get("reason")) is str and type(raw.get("retryable")) is bool
            elif set(raw) == {"status", "reason", "match_checksums"}:
                checksums = raw.get("match_checksums")
                valid = (
                    type(raw.get("reason")) is str
                    and isinstance(checksums, list)
                    and checksums == sorted(checksums)
                    and len(checksums) == len(set(checksums))
                )
            else:
                valid = False
            if not valid:
                raise ValueError("corporate action provenance is invalid")
            return CorporateActionEvidence.unavailable(
                source="research-context-manifest",
                source_checksum=canonical_checksum(raw),
                symbols=symbols,
                start_session=start,
                end_session=end,
                reason="source_does_not_publish_point_in_time_actions",
            )
        legacy = isinstance(raw, dict) and set(raw) == {"status", "source", "artifact"}
        exact_keys = {
            "status",
            "source",
            "artifact",
            "match_checksums",
            "receipt_ids",
        }
        if (
            not isinstance(raw, dict)
            or set(raw) not in ({"status", "source", "artifact"}, exact_keys)
            or raw["status"] != "complete"
            or type(raw["source"]) is not str
            or type(raw["artifact"]) is not str
        ):
            raise ValueError("corporate action provenance is invalid")
        try:
            data = artifacts[raw["artifact"]]
        except KeyError:
            raise ValueError("corporate action artifact is missing") from None
        value = _strict_json(data, field="corporate action artifact")
        legacy_payload = set(value) == {"schema_version", "source", "actions"}
        exact_payload_keys = {
            "schema_version",
            "source",
            "symbols",
            "start",
            "end",
            "receipt_ids",
            "match_checksums",
            "actions",
        }
        if (
            (legacy and not legacy_payload)
            or (not legacy and set(value) != exact_payload_keys)
            or value.get("source") != raw["source"]
        ):
            raise ValueError("corporate action provenance is invalid")
        if not legacy:
            self._validate_corporate_action_authority(
                raw,
                value,
                symbols=symbols,
                start=start,
                end=end,
                context_created_at=context_created_at,
            )
        raw_actions = value["actions"]
        if not isinstance(raw_actions, list):
            raise ValueError("corporate action artifact rows are invalid")
        actions: list[CorporateAction] = []
        for item in raw_actions:
            if not isinstance(item, dict):
                raise ValueError("corporate action artifact row is invalid")
            common = {
                "ticker": item.get("ticker"),
                "ex_session": _date(item.get("ex_session"), field="corporate action ex session"),
                "record_session": _optional_date(
                    item.get("record_session"), field="corporate action record session"
                ),
                "available_at": _aware(
                    item.get("available_at"), field="corporate action available_at"
                ),
            }
            legacy_split = {
                "kind",
                "ticker",
                "ex_session",
                "record_session",
                "available_at",
                "ratio",
            }
            exact_action = {
                "match_checksum",
                "kind",
                "ticker",
                "ex_session",
                "record_session",
                "payable_date",
                "available_at",
                "ratio",
                "cash_per_share",
            }
            if item.get("kind") == "split" and set(item) in (legacy_split, exact_action):
                ratio = float(item["ratio"]) if set(item) == exact_action else item["ratio"]
                actions.append(CorporateAction.split(ratio=ratio, **common))
            elif item.get("kind") == "cash_dividend" and set(item) in (
                {
                    "kind",
                    "ticker",
                    "ex_session",
                    "record_session",
                    "available_at",
                    "cash_per_share",
                },
                exact_action,
            ):
                actions.append(
                    CorporateAction.cash_dividend(
                        cash_per_share=(
                            float(item["cash_per_share"])
                            if set(item) == exact_action
                            else item["cash_per_share"]
                        ),
                        **common,
                    )
                )
            else:
                raise ValueError("corporate action artifact row is invalid")
        if any(
            action.ex_session > end
            or (action.record_session is not None and action.record_session > end)
            or action.available_at > context_created_at
            for action in actions
        ):
            raise ValueError("corporate action artifact exceeds the research context as-of")
        return CorporateActionEvidence.complete(
            source=str(raw["source"]),
            source_checksum=_sha256(data),
            symbols=symbols,
            start_session=start,
            end_session=end,
            actions=tuple(actions),
        )

    def _validate_corporate_action_authority(
        self,
        raw: Mapping[str, object],
        value: Mapping[str, object],
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        context_created_at: datetime,
    ) -> None:
        if self.market_evidence is None:
            raise ValueError("corporate action evidence authority is invalid")
        receipt_ids = raw.get("receipt_ids")
        match_checksums = raw.get("match_checksums")
        source = raw.get("source")
        if (
            source
            not in {
                LEGACY_CORPORATE_ACTION_SOURCE,
                FORMAL_CORPORATE_ACTION_SOURCE,
                DUAL_SOURCE_CORPORATE_ACTION_SOURCE,
            }
            or not isinstance(receipt_ids, list)
            or receipt_ids != sorted(receipt_ids)
            or len(receipt_ids)
            != (
                2
                if source in {LEGACY_CORPORATE_ACTION_SOURCE, DUAL_SOURCE_CORPORATE_ACTION_SOURCE}
                else 1
            )
            or len(set(receipt_ids)) != len(receipt_ids)
            or not isinstance(match_checksums, list)
            or match_checksums != sorted(match_checksums)
            or len(match_checksums) != len(set(match_checksums))
            or value.get("receipt_ids") != receipt_ids
            or value.get("match_checksums") != match_checksums
            or value.get("symbols") != list(symbols)
            or value.get("start") != start.isoformat()
            or value.get("end") != end.isoformat()
        ):
            raise ValueError("corporate action evidence authority is invalid")
        requests = []
        for receipt_id in receipt_ids:
            try:
                receipt = self.market_evidence.receipt(receipt_id)
                request = self.market_evidence.request(receipt_id)
            except (LookupError, ValueError):
                raise ValueError("corporate action evidence authority is invalid") from None
            if receipt.received_at > context_created_at:
                raise ValueError("corporate action evidence authority is invalid")
            requests.append(request)
        expected_providers = (
            {"alpaca_corporate_actions", "massive_corporate_actions"}
            if source in {LEGACY_CORPORATE_ACTION_SOURCE, DUAL_SOURCE_CORPORATE_ACTION_SOURCE}
            else {"alpaca_corporate_actions"}
        )
        if {request.provider for request in requests} != expected_providers or any(
            request.kind != "corporate_actions"
            or request.symbols != symbols
            or request.start != start
            or request.end != end
            for request in requests
        ):
            raise ValueError("corporate action evidence authority is invalid")
        with self.database.session_factory() as session:
            match_rows = (
                []
                if not match_checksums
                else session.scalars(
                    select(CorporateActionMatchORM).where(
                        CorporateActionMatchORM.checksum.in_(match_checksums)
                    )
                ).all()
            )
            event_checksums = tuple(
                sorted(
                    {checksum for row in match_rows for checksum in row.source_event_checksums_json}
                )
            )
            event_rows = (
                []
                if not event_checksums
                else session.scalars(
                    select(CorporateActionEventORM).where(
                        CorporateActionEventORM.checksum.in_(event_checksums)
                    )
                ).all()
            )
        if sorted(row.checksum for row in match_rows) != match_checksums:
            raise ValueError("corporate action evidence authority is invalid")
        records = {row.checksum: self._corporate_action_record(row) for row in event_rows}
        restored_matches: dict[str, CorporateActionMatch] = {}
        primary_records: dict[str, CorporateActionRecord] = {}
        for row in match_rows:
            if _database_aware(row.created_at, field="corporate action match created_at") > (
                context_created_at
            ):
                raise ValueError("corporate action evidence authority is invalid")
            if source == LEGACY_CORPORATE_ACTION_SOURCE:
                if row.status != "confirmed":
                    raise ValueError("corporate action evidence authority is invalid")
                try:
                    sources = tuple(records[item] for item in row.source_event_checksums_json)
                except KeyError:
                    raise ValueError("corporate action evidence authority is invalid") from None
                restored = CorporateActionMatch.create("confirmed", sources)
                primary_records[row.checksum] = sources[0]
            else:
                source_records = tuple(
                    sorted(
                        (
                            records[checksum]
                            for checksum in row.source_event_checksums_json
                            if checksum in records
                        ),
                        key=lambda item: item.checksum,
                    )
                )
                allowed_providers = (
                    {"alpaca_corporate_actions", "massive_corporate_actions"}
                    if source == DUAL_SOURCE_CORPORATE_ACTION_SOURCE
                    else {"alpaca_corporate_actions"}
                )
                if (
                    not source_records
                    or not any(
                        item.provider == "alpaca_corporate_actions" for item in source_records
                    )
                    or any(item.provider not in allowed_providers for item in source_records)
                ):
                    raise ValueError("corporate action evidence authority is invalid")
                primary = next(
                    item for item in source_records if item.provider == "alpaca_corporate_actions"
                )
                support = tuple(
                    checksum
                    for checksum in row.source_event_checksums_json
                    if checksum != primary.checksum
                )
                if primary.action_type == "dividend":
                    providers = {item.provider: item for item in source_records}
                    if source == DUAL_SOURCE_CORPORATE_ACTION_SOURCE:
                        if row.status != "confirmed" or set(providers) != {
                            "alpaca_corporate_actions",
                            "massive_corporate_actions",
                        }:
                            raise ValueError("corporate action evidence authority is invalid")
                        restored = CorporateActionMatch.confirmed_dividend(
                            providers["alpaca_corporate_actions"],
                            providers["massive_corporate_actions"],
                        )
                    elif (
                        row.status != "confirmed_primary"
                        or primary.cash is None
                        or primary.cash <= 0
                        or primary.currency != "USD"
                    ):
                        raise ValueError("corporate action evidence authority is invalid")
                elif primary.action_type == "split":
                    non_event_support = set(row.source_event_checksums_json) - set(records)
                    if (
                        row.status not in {"confirmed", "confirmed_primary"}
                        or primary.ratio is None
                        or primary.ratio <= 0
                        or (row.status == "confirmed" and not non_event_support)
                        or (row.status == "confirmed_primary" and bool(non_event_support))
                    ):
                        raise ValueError("corporate action evidence authority is invalid")
                else:
                    raise ValueError("corporate action evidence authority is invalid")
                if not (
                    primary.action_type == "dividend"
                    and source == DUAL_SOURCE_CORPORATE_ACTION_SOURCE
                ):
                    restored = CorporateActionMatch.from_primary(
                        status=row.status,
                        record=primary,
                        supporting_checksums=support,
                    )
                primary_records[row.checksum] = primary
            if restored.checksum != row.checksum:
                raise ValueError("corporate action evidence authority is invalid")
            restored_matches[row.checksum] = restored
        raw_actions = value.get("actions")
        if not isinstance(raw_actions, list) or len(raw_actions) != len(restored_matches):
            raise ValueError("corporate action evidence authority is invalid")
        calendar = TradingCalendar()
        for item in raw_actions:
            if not isinstance(item, dict) or item.get("match_checksum") not in restored_matches:
                raise ValueError("corporate action evidence authority is invalid")
            match = restored_matches[item["match_checksum"]]
            if source == LEGACY_CORPORATE_ACTION_SOURCE:
                sources = tuple(records[value] for value in match.source_event_checksums)
                first, second = sources
                if (
                    first.record_date != second.record_date
                    or first.payable_date != second.payable_date
                ):
                    raise ValueError("corporate action evidence authority is invalid")
                if first.record_date is None or first.payable_date is None:
                    raise ValueError("corporate action settlement dates are incomplete")
                primary = first
            else:
                primary = primary_records[match.checksum]
            record_date = primary.record_date
            payable_date = primary.payable_date
            if source == DUAL_SOURCE_CORPORATE_ACTION_SOURCE:
                source_records = tuple(
                    records[checksum]
                    for checksum in match.source_event_checksums
                    if checksum in records
                )
                record_dates = {record.record_date for record in source_records}
                payable_dates = {record.payable_date for record in source_records}
                record_date = next(iter(record_dates)) if len(record_dates) == 1 else None
                payable_date = next(iter(payable_dates)) if len(payable_dates) == 1 else None
            expected = {
                "match_checksum": match.checksum,
                "kind": "split" if match.action_type == "split" else "cash_dividend",
                "ticker": match.ticker,
                "ex_session": match.effective_date.isoformat(),
                "record_session": None if record_date is None else record_date.isoformat(),
                "payable_date": None if payable_date is None else payable_date.isoformat(),
                "available_at": calendar.session_open(match.effective_date).isoformat(),
                "ratio": None if match.ratio is None else str(match.ratio),
                "cash_per_share": None if match.cash is None else str(match.cash),
            }
            if item != expected:
                raise ValueError("corporate action evidence authority is invalid")

    @staticmethod
    def _corporate_action_record(row: CorporateActionEventORM) -> CorporateActionRecord:
        common = {
            "provider": row.provider,
            "provider_event_id": row.provider_event_id,
            "ticker": row.ticker,
            "declaration_date": row.declaration_date,
            "effective_date": row.effective_date,
            "record_date": row.record_date,
            "payable_date": row.payable_date,
            "received_at": _database_aware(row.received_at, field="corporate action received_at"),
            "receipt_id": row.receipt_id,
        }
        if row.action_type == "split" and row.ratio is not None:
            restored = CorporateActionRecord.split(ratio=Decimal(row.ratio), **common)
        elif row.action_type == "dividend" and row.cash is not None:
            restored = CorporateActionRecord.dividend(
                cash=Decimal(row.cash), currency=row.currency, **common
            )
        else:
            raise ValueError("corporate action evidence authority is invalid")
        if restored.checksum != row.checksum:
            raise ValueError("corporate action evidence authority is invalid")
        return restored

    @staticmethod
    def _benchmarks(
        artifacts: Mapping[str, bytes],
        records: Mapping[str, Mapping[str, object]],
        source: pd.DataFrame,
        sessions: tuple[date, ...],
        calendar: TradingCalendar,
        *,
        market_data: Mapping[str, object],
        strategy_id: str,
        context_created_at: datetime,
    ) -> dict[str, BenchmarkInput]:
        required = {"session", "series", "value"}
        if not required <= set(source):
            raise ValueError("source snapshot benchmark schema is invalid")
        normalized = source.copy()
        normalized["session"] = pd.to_datetime(normalized["session"]).dt.date
        normalized["series"] = normalized["series"].astype(str).str.upper()
        exact = market_data.get("benchmark_evidence")
        if exact is not None:
            return ResearchContextBacktestEvidenceRepository._complete_benchmarks(
                artifacts,
                records,
                normalized,
                sessions,
                calendar,
                exact=exact,
                strategy_id=strategy_id,
                context_created_at=context_created_at,
            )
        name = "benchmarks/SPY.csv"
        if name not in artifacts:
            raise ValueError("research context SPY benchmark artifact is missing")
        actual = _csv(artifacts[name], field=name)
        if list(actual.columns) != ["date", "close"]:
            raise ValueError("research context benchmark schema is invalid")
        expected_source = normalized.loc[
            normalized["series"].eq("SPY") & normalized["session"].isin(sessions)
        ].sort_values("session", kind="stable")
        expected = pd.DataFrame(
            {"date": expected_source["session"].astype(str), "close": expected_source["value"]}
        )
        if artifacts[name] != _csv_bytes(expected) or records[name]["rows"] != len(expected):
            raise ValueError("research context benchmark disagrees with source snapshot")
        benchmark_sessions = tuple(
            _date(value, field="benchmark session") for value in actual["date"]
        )
        if benchmark_sessions != sessions:
            raise ValueError("research context benchmark axis is invalid")
        series = pd.Series(
            actual["close"].astype(float).tolist(),
            index=pd.Index(benchmark_sessions, name="session"),
        )
        return {
            "SPY": BenchmarkInput.levels(
                series,
                available_at={session: _session_close(calendar, session) for session in sessions},
                source="research-context-benchmark-SPY",
                source_checksum=_sha256(artifacts[name]),
                price_basis="adjusted_close",
            )
        }

    @staticmethod
    def _complete_benchmarks(
        artifacts: Mapping[str, bytes],
        records: Mapping[str, Mapping[str, object]],
        source: pd.DataFrame,
        sessions: tuple[date, ...],
        calendar: TradingCalendar,
        *,
        exact: object,
        strategy_id: str,
        context_created_at: datetime,
    ) -> dict[str, BenchmarkInput]:
        if (
            not isinstance(exact, dict)
            or set(exact) != {"status", "items"}
            or exact["status"] != "complete"
            or not isinstance(exact["items"], list)
        ):
            raise ValueError("research context benchmark evidence is invalid")
        items = exact["items"]
        by_name: dict[str, Mapping[str, object]] = {}
        for item in items:
            if (
                not isinstance(item, dict)
                or set(item) != {"name", "artifact", "source", "price_basis"}
                or type(item["name"]) is not str
                or item["name"] in by_name
            ):
                raise ValueError("research context benchmark evidence item is invalid")
            by_name[item["name"]] = item
        if set(by_name) != _REQUIRED_BENCHMARKS:
            raise ValueError("research context benchmark evidence is incomplete")

        result: dict[str, BenchmarkInput] = {}
        for benchmark_name in sorted(_REQUIRED_BENCHMARKS):
            item = by_name[benchmark_name]
            artifact_name = f"benchmarks/{benchmark_name}.levels.csv"
            expected_source = (
                f"research-context.strategy.{strategy_id}.nav"
                if benchmark_name == "formal_strategy"
                else f"snapshot.market.{benchmark_name}.adjusted_close"
            )
            expected_basis = (
                "strategy_nav" if benchmark_name == "formal_strategy" else "adjusted_close"
            )
            if (
                item["artifact"] != artifact_name
                or item["source"] != expected_source
                or item["price_basis"] != expected_basis
            ):
                raise ValueError("research context benchmark provenance is invalid")
            try:
                data = artifacts[artifact_name]
                row_manifest = records[artifact_name]
            except KeyError:
                raise ValueError("research context benchmark artifact is missing") from None
            frame = _csv(data, field=artifact_name)
            if list(frame.columns) != _BENCHMARK_COLUMNS:
                raise ValueError("research context benchmark schema is invalid")
            benchmark_sessions = tuple(
                _date(value, field="benchmark session") for value in frame["date"]
            )
            if benchmark_sessions != sessions or row_manifest["rows"] != len(frame):
                raise ValueError("research context benchmark axis is invalid")
            available_at = tuple(
                _aware(value, field="benchmark available_at") for value in frame["available_at"]
            )
            expected_available_at = tuple(_session_close(calendar, session) for session in sessions)
            if available_at != expected_available_at or any(
                observed > context_created_at for observed in available_at
            ):
                raise ValueError("research context benchmark availability is invalid")
            if benchmark_name != "formal_strategy":
                expected_levels = source.loc[
                    source["series"].eq(benchmark_name) & source["session"].isin(sessions)
                ].sort_values("session", kind="stable")
                if tuple(expected_levels["session"]) != sessions or list(
                    expected_levels["value"]
                ) != list(frame["level"]):
                    raise ValueError("research context benchmark disagrees with source snapshot")
            series = pd.Series(
                frame["level"].tolist(),
                index=pd.Index(benchmark_sessions, name="session"),
            )
            result[benchmark_name] = BenchmarkInput.levels(
                series,
                available_at=dict(zip(sessions, available_at, strict=True)),
                source=expected_source,
                source_checksum=_sha256(data),
                price_basis=expected_basis,
            )
        return result
