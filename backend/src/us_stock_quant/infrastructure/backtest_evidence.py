from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.models import DataMode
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
from us_stock_quant.domain.universe_history import membership_by_session
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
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
_FILE_KEYS = frozenset({"path", "rows", "bytes", "sha256"})
_BAR_COLUMNS = ["date", "open", "high", "low", "close", "adjusted_close", "volume"]
_VWAP_COLUMNS = ["date", "ticker", "vwap", "vwap_provider", "vwap_available_at"]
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


def _session_close(calendar: TradingCalendar, session: date) -> datetime:
    return (
        calendar._calendar.session_close(pd.Timestamp(session))  # noqa: SLF001
        .to_pydatetime()
        .astimezone(UTC)
    )


def _csv(data: bytes, *, field: str) -> pd.DataFrame:
    try:
        return pd.read_csv(pd.io.common.BytesIO(data))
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
    ) -> None:
        self.database = database
        self.snapshot_store = snapshot_store
        self.context_root = context_root.resolve()

    def load(self, context_snapshot_id: str) -> PortfolioBacktestEvidenceBundle:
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
            }
            run_row = {"id": run.id, "mode": run.mode, "context_id": run.context_id}
            source_row = (
                None
                if source is None
                else {
                    "id": source.id,
                    "mode": source.mode,
                    "latest_session": source.latest_session,
                    "manifest": dict(source.manifest_json),
                    "checksum": source.checksum,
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
        )

    def _context_authority(
        self,
        row: Mapping[str, object],
        run: Mapping[str, object],
    ) -> tuple[dict[str, Any], Path, dict[str, bytes], dict[str, Mapping[str, object]]]:
        run_id = row["run_id"]
        if run["id"] != run_id or run["mode"] != "live" or run["context_id"] != row["id"]:
            raise ValueError("backtest evidence requires a bound LIVE research context")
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
        _aware(manifest["created_at"], field="research context created_at")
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
                or item["rows"] < 1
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
                elif name == "corporate-actions.json":
                    rows = len(value.get("actions", []))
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
        if (
            source["id"] != context["snapshot_id"]
            or source["checksum"] != context["snapshot_checksum"]
        ):
            raise ValueError("research context source snapshot identity mismatch")
        try:
            disk_manifest = self.snapshot_store.manifest_for(DataMode.LIVE, str(source["id"]))
            frames = self.snapshot_store.read_frames(
                disk_manifest, {"bars", "market", "universe_history"}
            )
        except SnapshotValidationError as error:
            raise ValueError("source snapshot artifact validation failed") from error
        if disk_manifest != source["manifest"] or disk_manifest["checksum"] != source["checksum"]:
            raise ValueError("source snapshot manifest disagrees with its database row")
        cutoff = _date(context["latest_session"], field="research context cutoff")
        if cutoff > source["latest_session"]:  # type: ignore[operator]
            raise ValueError("research context cutoff exceeds its source snapshot")
        return disk_manifest, frames

    def _materialize(
        self,
        row: Mapping[str, object],
        manifest: Mapping[str, object],
        authority: Path,
        artifacts: Mapping[str, bytes],
        records: Mapping[str, Mapping[str, object]],
        source_manifest: Mapping[str, object],
        source_frames: Mapping[str, pd.DataFrame],
    ) -> PortfolioBacktestEvidenceBundle:
        del authority
        market_data = manifest.get("market_data")
        if not isinstance(market_data, dict) or set(market_data) not in {
            _MARKET_DATA_KEYS,
            _MARKET_DATA_KEYS | {"vwap_evidence"},
        }:
            raise ValueError("research context market data manifest is invalid")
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
            artifacts, source_frames["universe_history"], sessions, tuple(symbols)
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
        bars_frame = self._trusted_vwap(artifacts, market_data, bars_frame)
        corporate_actions = self._corporate_actions(
            artifacts,
            market_data["corporate_action_evidence"],
            tuple(symbols),
            min(bars_frame["session"]),
            max(bars_frame["session"]),
        )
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
        benchmarks = self._benchmarks(
            artifacts,
            records,
            source_frames["market"],
            sessions,
            calendar,
        )
        calendar_evidence = CalendarEvidence.from_calendar(
            calendar,
            SimulationBounds(sessions[0], calendar.next_session(sessions[-1])),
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
        sessions: tuple[date, ...],
        symbols: tuple[str, ...],
    ) -> tuple[dict[date, set[str]], str]:
        try:
            data = artifacts["development-membership.json"]
        except KeyError:
            raise ValueError("research context membership artifact is missing") from None
        value = _strict_json(data, field="development membership")
        if set(value) != {
            "schema_version",
            "calendar",
            "first_session",
            "last_session",
            "asset_union",
            "membership",
        } or value != {
            "schema_version": 1,
            "calendar": "XNYS",
            "first_session": sessions[0].isoformat(),
            "last_session": sessions[-1].isoformat(),
            "asset_union": list(symbols),
            "membership": value.get("membership"),
        }:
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
        for session, members in result.items():
            applicable = [effective for effective in history if effective <= session]
            if not applicable or history[max(applicable)] - {"SPY"} != members:
                raise ValueError("research context membership disagrees with source snapshot")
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

    @staticmethod
    def _trusted_vwap(
        artifacts: Mapping[str, bytes],
        market_data: Mapping[str, object],
        bars: pd.DataFrame,
    ) -> pd.DataFrame:
        raw = market_data.get("vwap_evidence")
        if raw is None:
            return bars
        if (
            not isinstance(raw, dict)
            or set(raw) != {"status", "artifact", "provider"}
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
        if set(frame[["session", "ticker"]].itertuples(index=False, name=None)) != set(
            bars[["session", "ticker"]].itertuples(index=False, name=None)
        ):
            raise ValueError("VWAP provider artifact does not cover exact bar rows")
        return bars.merge(frame, on=["session", "ticker"], validate="one_to_one")

    @staticmethod
    def _corporate_actions(
        artifacts: Mapping[str, bytes],
        raw: object,
        symbols: tuple[str, ...],
        start: date,
        end: date,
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
        if (
            not isinstance(raw, dict)
            or set(raw) != {"status", "source", "artifact"}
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
        if (
            set(value) != {"schema_version", "source", "actions"}
            or value.get("source") != raw["source"]
        ):
            raise ValueError("corporate action provenance is invalid")
        actions: list[CorporateAction] = []
        for item in value["actions"]:
            if not isinstance(item, dict):
                raise ValueError("corporate action artifact row is invalid")
            common = {
                "ticker": item.get("ticker"),
                "ex_session": _date(item.get("ex_session"), field="corporate action ex session"),
                "record_session": _date(
                    item.get("record_session"), field="corporate action record session"
                ),
                "available_at": _aware(
                    item.get("available_at"), field="corporate action available_at"
                ),
            }
            if item.get("kind") == "split" and set(item) == {
                "kind",
                "ticker",
                "ex_session",
                "record_session",
                "available_at",
                "ratio",
            }:
                actions.append(CorporateAction.split(ratio=item["ratio"], **common))
            elif item.get("kind") == "cash_dividend" and set(item) == {
                "kind",
                "ticker",
                "ex_session",
                "record_session",
                "available_at",
                "cash_per_share",
            }:
                actions.append(
                    CorporateAction.cash_dividend(cash_per_share=item["cash_per_share"], **common)
                )
            else:
                raise ValueError("corporate action artifact row is invalid")
        return CorporateActionEvidence.complete(
            source=str(raw["source"]),
            source_checksum=_sha256(data),
            symbols=symbols,
            start_session=start,
            end_session=end,
            actions=tuple(actions),
        )

    @staticmethod
    def _benchmarks(
        artifacts: Mapping[str, bytes],
        records: Mapping[str, Mapping[str, object]],
        source: pd.DataFrame,
        sessions: tuple[date, ...],
        calendar: TradingCalendar,
    ) -> dict[str, BenchmarkInput]:
        required = {"session", "series", "value"}
        if not required <= set(source):
            raise ValueError("source snapshot benchmark schema is invalid")
        normalized = source.copy()
        normalized["session"] = pd.to_datetime(normalized["session"]).dt.date
        normalized["series"] = normalized["series"].astype(str).str.upper()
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
