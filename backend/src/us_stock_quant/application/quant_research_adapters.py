from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import median
from typing import Any
from uuid import uuid4

import exchange_calendars as xcals
import pandas as pd
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from us_stock_quant.application.corporate_action_evidence import CorporateActionCoverage
from us_stock_quant.application.desktop_agent_launcher import AgentRequest, DesktopAgentLauncher
from us_stock_quant.application.factor_research import AgentTrialLedger
from us_stock_quant.application.quant_research import HarnessResult, ResearchContextArtifact
from us_stock_quant.application.research_execution import (
    assert_execution_authority,
    current_execution_authority,
)
from us_stock_quant.application.sec_factor_research import materialize_sec_market_cap
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import (
    DUAL_SOURCE_CORPORATE_ACTION_SOURCE,
    FORMAL_CORPORATE_ACTION_SOURCE,
    LEGACY_CORPORATE_ACTION_SOURCE,
    CorporateActionMatch,
    CorporateActionRecord,
    EvidenceRequest,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import FACTOR_PROMOTION_V1
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import (
    POINT_IN_TIME_LOOKBACK_SESSIONS,
    POINT_IN_TIME_MINIMUM_MEMBER_COVERAGE,
    POINT_IN_TIME_MINIMUM_OBSERVATION_RATIO,
    POINT_IN_TIME_TARGET_SIZE,
    build_point_in_time_liquid_membership,
    membership_by_session,
    point_in_time_liquid_membership_policy,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.orm import (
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

MIN_COMMON_SESSIONS = 240
MAX_ASSETS = 80
MAX_ASSET_UNION = 256
MAX_CLI_BYTES = 4 * 1024 * 1024


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
        default=lambda item: item.isoformat() if isinstance(item, (date, datetime)) else str(item),
    )


def _checksum(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode()).hexdigest()


def _file_checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _feature_name(value: object) -> str:
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(value).strip())
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    if not text:
        raise ValueError("research feature identity is invalid")
    if len(text) > 72:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        text = f"{text[:55].rstrip('_')}_{digest}"
    return text


def _write_json(path: Path, value: object) -> None:
    path.write_text(_canonical_json(value) + "\n", encoding="utf-8")


def _database_time(value: datetime | None, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ValueError(f"{field} must be a datetime")
    normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value
    return normalized.astimezone(UTC)


def build_frozen_news_evidence(
    database: Database,
    tickers: list[str],
    *,
    first_available_at: datetime | None = None,
    last_available_at: datetime | None = None,
) -> dict[str, object]:
    normalized = tuple(sorted({ticker.strip().upper() for ticker in tickers if ticker.strip()}))
    if not normalized:
        return {"schema_version": 1, "mode": "live", "events": [], "provider_runs": []}
    first_bound = (
        _database_time(first_available_at, "first_available_at")
        if first_available_at is not None
        else None
    )
    last_bound = (
        _database_time(last_available_at, "last_available_at")
        if last_available_at is not None
        else None
    )
    with database.session_factory() as session:
        relevant_universes = select(NewsUniverseSymbolORM.universe_id).where(
            NewsUniverseSymbolORM.ticker.in_(normalized)
        )
        run_query = select(NewsIngestionRunORM).where(
            NewsIngestionRunORM.mode == DataMode.LIVE.value,
            NewsIngestionRunORM.universe_id.in_(relevant_universes),
            NewsIngestionRunORM.completed_at.is_not(None),
        )
        if first_bound is not None:
            run_query = run_query.where(NewsIngestionRunORM.completed_at >= first_bound)
        if last_bound is not None:
            run_query = run_query.where(NewsIngestionRunORM.completed_at <= last_bound)
        runs = session.scalars(run_query).all()
        run_ids = tuple(run.id for run in runs)
        universe_ids = tuple(sorted({run.universe_id for run in runs}))
        provider_items = (
            session.scalars(
                select(NewsProviderRunItemORM).where(NewsProviderRunItemORM.run_id.in_(run_ids))
            ).all()
            if run_ids
            else []
        )
        universe_snapshots = (
            session.scalars(
                select(NewsUniverseSnapshotORM).where(NewsUniverseSnapshotORM.id.in_(universe_ids))
            ).all()
            if universe_ids
            else []
        )
        universe_symbols = (
            session.scalars(
                select(NewsUniverseSymbolORM).where(
                    NewsUniverseSymbolORM.universe_id.in_(universe_ids)
                )
            ).all()
            if universe_ids
            else []
        )
        event_query = (
            select(
                NewsAiAnalysisORM,
                NewsEventORM,
                NewsEventSymbolORM,
                NewsSourceItemORM,
            )
            .select_from(NewsAiAnalysisORM)
            .join(
                NewsEventORM,
                and_(
                    NewsEventORM.id == NewsAiAnalysisORM.event_id,
                    NewsEventORM.version == NewsAiAnalysisORM.event_version,
                ),
            )
            .join(NewsEventSymbolORM, NewsEventSymbolORM.event_id == NewsEventORM.id)
            .join(NewsEventSourceORM, NewsEventSourceORM.event_id == NewsEventORM.id)
            .join(NewsSourceItemORM, NewsSourceItemORM.id == NewsEventSourceORM.source_item_id)
            .where(
                NewsAiAnalysisORM.state == "succeeded",
                NewsEventSymbolORM.ticker.in_(normalized),
                NewsSourceItemORM.provider != "demo",
            )
        )
        if first_bound is not None:
            event_query = event_query.where(
                or_(
                    NewsEventORM.published_at >= first_bound,
                    NewsAiAnalysisORM.created_at >= first_bound,
                )
            )
        if last_bound is not None:
            event_query = event_query.where(
                NewsEventORM.published_at <= last_bound,
                NewsAiAnalysisORM.created_at <= last_bound,
            )
        event_rows = session.execute(event_query).all()

    items_by_run: dict[str, list[NewsProviderRunItemORM]] = {}
    for item in provider_items:
        items_by_run.setdefault(item.run_id, []).append(item)
    symbols_by_universe: dict[str, list[str]] = {}
    for symbol in universe_symbols:
        symbols_by_universe.setdefault(symbol.universe_id, []).append(str(symbol.ticker).upper())
    snapshots_by_id = {snapshot.id: snapshot for snapshot in universe_snapshots}
    provider_runs: list[dict[str, object]] = []
    for run in sorted(runs, key=lambda value: value.id):
        started_at = _database_time(run.started_at, "news run started_at")
        completed_at = _database_time(run.completed_at, "news run completed_at")
        if started_at is None or completed_at is None:
            continue
        requested = run.requested_providers_json
        requested_providers = (
            sorted(requested)
            if isinstance(requested, list)
            and requested
            and len(set(requested)) == len(requested)
            and all(isinstance(value, str) and value for value in requested)
            else []
        )
        items = items_by_run.get(run.id, [])
        item_providers = [item.provider for item in items]
        provider_set_complete = (
            bool(requested_providers)
            and len(set(item_providers)) == len(item_providers)
            and set(item_providers) == set(requested_providers)
        )
        exact_tickers = tuple(sorted(set(symbols_by_universe.get(run.universe_id, []))))
        snapshot = snapshots_by_id.get(run.universe_id)
        exact_count = len(exact_tickers)
        universe_identity_complete = (
            snapshot is not None
            and snapshot.symbol_count == exact_count
            and run.symbol_count == exact_count
            and exact_count > 0
        )
        for provider in sorted(items, key=lambda value: value.provider):
            exact_coverage = (
                provider_set_complete
                and universe_identity_complete
                and run.status in {"succeeded", "partial"}
                and provider.status == "succeeded"
                and provider.symbols_pending == 0
                and provider.symbols_polled >= exact_count
            )
            provider_runs.append(
                {
                    "run_id": run.id,
                    "run_status": run.status,
                    "provider": provider.provider,
                    "started_at": started_at.isoformat(),
                    "completed_at": completed_at.isoformat(),
                    "provider_status": provider.status,
                    "last_success_at": (
                        value.isoformat()
                        if (value := _database_time(provider.last_success_at, "last_success_at"))
                        is not None
                        else None
                    ),
                    "requested_providers": requested_providers,
                    "symbols_polled": provider.symbols_polled,
                    "symbols_pending": provider.symbols_pending,
                    "universe_symbol_count": exact_count,
                    "universe_tickers": list(exact_tickers),
                    "universe_checksum": _checksum({"tickers": list(exact_tickers)}),
                    "exact_universe_coverage": exact_coverage,
                }
            )

    grouped_events: dict[tuple[str, int, str], dict[str, object]] = {}
    analysis_identities: dict[tuple[str, int, str], tuple[datetime, str]] = {}
    for analysis, event, symbol, source in event_rows:
        ticker = str(symbol.ticker).upper()
        identity = (event.id, event.version, ticker)
        published_at = _database_time(event.published_at, "news published_at")
        analysis_created_at = _database_time(analysis.created_at, "analysis created_at")
        if published_at is None or analysis_created_at is None:
            raise ValueError("frozen news event timestamps are required")
        payload = analysis.analysis_json
        direction = payload.get("impact_direction") if isinstance(payload, dict) else None
        if direction not in {"positive", "negative", "mixed", "uncertain"}:
            raise ValueError("frozen news impact direction is invalid")
        expected = {
            "analysis_id": analysis.id,
            "event_id": event.id,
            "event_version": event.version,
            "cluster_id": event.cluster_id,
            "ticker": ticker,
            "impact_direction": direction,
            "published_at": published_at.isoformat(),
            "analysis_created_at": analysis_created_at.isoformat(),
            "sources": [],
        }
        analysis_identity = (analysis_created_at, analysis.id)
        current_identity = analysis_identities.get(identity)
        if current_identity is None or analysis_identity > current_identity:
            grouped_events[identity] = expected
            analysis_identities[identity] = analysis_identity
        elif analysis_identity < current_identity:
            continue
        candidate = grouped_events[identity]
        source_identity = {"provider": source.provider, "source_id": source.id}
        sources = candidate["sources"]
        if not isinstance(sources, list):
            raise ValueError("frozen news sources are invalid")
        if source_identity in sources:
            raise ValueError("duplicate frozen news source identity")
        sources.append(source_identity)

    events = []
    for identity in sorted(grouped_events):
        event = grouped_events[identity]
        event["sources"] = sorted(
            event["sources"],  # type: ignore[arg-type]
            key=lambda item: (item["provider"], item["source_id"]),
        )
        events.append(event)
    return {
        "schema_version": 1,
        "mode": "live",
        "events": events,
        "provider_runs": provider_runs,
    }


class NorthstarResearchContextExporter:
    def __init__(
        self,
        runtime_root: Path,
        *,
        data: object,
        research: object,
        screenings: object,
        portfolios: object,
        trading_reports: Callable[..., list[dict[str, object]]] | None = None,
        database: Database | None = None,
        market_evidence: MarketEvidenceRepository | None = None,
        sip_provider: object | None = None,
        corporate_actions: object | None = None,
    ) -> None:
        self.runtime_root = runtime_root.resolve()
        self.data = data
        self.research = research
        self.screenings = screenings
        self.portfolios = portfolios
        self.trading_reports = trading_reports
        self.database = database
        self.market_evidence = market_evidence
        self.sip_provider = sip_provider
        self.corporate_actions = corporate_actions
        if self.database is not None:
            self._replay_discard_journals()

    @staticmethod
    def _validate_run_id(run_id: str) -> None:
        if (
            type(run_id) is not str
            or not run_id
            or len(run_id) > 64
            or any(
                character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
                for character in run_id
            )
        ):
            raise ValueError("invalid quantitative research run identity")

    def _context_paths(self, run_id: str) -> tuple[Path, Path, Path]:
        staging = self.runtime_root / ".research-context-staging" / run_id
        authority = self.runtime_root / "authorities" / run_id / "context"
        agent = self.runtime_root / "runs" / run_id / "context"
        return staging, authority, agent

    @staticmethod
    def _staging_owner_payload(run_id: str) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": 1,
            "authority": "northstar-research-context-staging-v1",
            "run_id": run_id,
        }
        payload["checksum"] = _checksum(payload)
        return payload

    @staticmethod
    def _staging_owner_path(staging: Path, run_id: str) -> Path:
        return staging.parent / f".{run_id}.owner.json"

    @staticmethod
    def _staging_owner_temporary_prefix(run_id: str) -> str:
        return f".{run_id}.owner.json.creating-"

    @classmethod
    def _require_owner_marker(cls, staging: Path, run_id: str) -> None:
        path = cls._staging_owner_path(staging, run_id)
        try:
            metadata = os.lstat(path)
        except OSError:
            raise RuntimeError("research context staging ownership is invalid") from None
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISREG(metadata.st_mode)
            or AutoQuantHarness._validated_json_file(path) != cls._staging_owner_payload(run_id)
        ):
            raise RuntimeError("research context staging ownership is invalid")
        if metadata.st_nlink == 2:
            linked_temporaries = []
            prefix = cls._staging_owner_temporary_prefix(run_id)
            for candidate in path.parent.iterdir():
                if not candidate.name.startswith(prefix):
                    continue
                candidate_metadata = os.lstat(candidate)
                if (
                    stat.S_ISREG(candidate_metadata.st_mode)
                    and candidate_metadata.st_dev == metadata.st_dev
                    and candidate_metadata.st_ino == metadata.st_ino
                ):
                    linked_temporaries.append(candidate)
            if len(linked_temporaries) != 1:
                raise RuntimeError("research context staging ownership is invalid")
            linked_temporaries[0].unlink()
            AutoQuantHarness._fsync_directory(path.parent)
            metadata = os.lstat(path)
        if metadata.st_nlink != 1:
            raise RuntimeError("research context staging ownership is invalid")
        AutoQuantHarness._fsync_directory(path.parent)

    @classmethod
    def _create_owner_marker(cls, staging: Path, run_id: str) -> None:
        path = cls._staging_owner_path(staging, run_id)
        if path.exists() or path.is_symlink():
            cls._require_owner_marker(staging, run_id)
            return
        encoded = (_canonical_json(cls._staging_owner_payload(run_id)) + "\n").encode()
        temporary = path.parent / (cls._staging_owner_temporary_prefix(run_id) + uuid4().hex)
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            written = 0
            while written < len(encoded):
                written += os.write(descriptor, encoded[written:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        AutoQuantHarness._fsync_directory(temporary.parent)
        try:
            try:
                os.link(temporary, path, follow_symlinks=False)
            except FileExistsError:
                cls._require_owner_marker(staging, run_id)
            else:
                AutoQuantHarness._fsync_directory(path.parent)
        finally:
            if temporary.exists() and not temporary.is_symlink():
                temporary.unlink()
                AutoQuantHarness._fsync_directory(temporary.parent)

    @classmethod
    def _require_owned_staging(
        cls,
        staging: Path,
        run_id: str,
        *,
        require_internal: bool = True,
    ) -> None:
        cls._require_owner_marker(staging, run_id)
        AutoQuantHarness._validate_owned_tree(staging)
        internal = staging / "owner.json"
        if require_internal:
            try:
                valid = AutoQuantHarness._validated_json_file(
                    internal
                ) == cls._staging_owner_payload(run_id)
            except RuntimeError:
                valid = False
            if not valid:
                raise RuntimeError("research context staging ownership is invalid")

    def _prepare_staging(self, run_id: str) -> tuple[Path, Path, Path]:
        staging, authority, agent = self._context_paths(run_id)
        AutoQuantHarness._ensure_safe_workspace_parent(staging.parent)
        if staging.exists() or staging.is_symlink():
            self._require_owned_staging(staging, run_id, require_internal=False)
            AutoQuantHarness._remove_owned_staging(staging)
            AutoQuantHarness._fsync_directory(staging.parent)
        else:
            self._create_owner_marker(staging, run_id)
        os.mkdir(staging, 0o700)
        AutoQuantHarness._fsync_directory(staging.parent)
        _write_json(staging / "owner.json", self._staging_owner_payload(run_id))
        os.mkdir(staging / "authority-context", 0o700)
        os.mkdir(staging / "agent-context", 0o700)
        return staging, authority, agent

    @staticmethod
    def _context_artifact(
        authority: Path,
        agent: Path,
        *,
        run_id: str,
        question: str,
        include_trading_reports: bool,
        publication_state: str = "unbound",
    ) -> ResearchContextArtifact:
        AutoQuantHarness._validate_owned_tree(authority)
        AutoQuantHarness._validate_owned_tree(agent)
        manifest = AutoQuantHarness._validated_json_file(authority / "manifest.json")
        agent_manifest = AutoQuantHarness._validated_json_file(agent / "agent-context.json")
        if (
            manifest.get("run_id") != run_id
            or manifest.get("question") != question
            or manifest.get("include_trading_reports") is not include_trading_reports
            or type(manifest.get("context_checksum")) is not str
        ):
            raise RuntimeError("research context publication identity is invalid")
        checksum = str(manifest["context_checksum"])
        without_checksum = dict(manifest)
        without_checksum.pop("context_checksum", None)
        if _checksum(without_checksum) != checksum:
            raise RuntimeError("research context publication checksum is invalid")
        files = manifest.get("files")
        if not isinstance(files, list):
            raise RuntimeError("research context publication manifest is invalid")
        expected = {"manifest.json"}
        for item in files:
            if not isinstance(item, dict) or set(item) != {"path", "rows", "bytes", "sha256"}:
                raise RuntimeError("research context publication manifest is invalid")
            relative = Path(str(item["path"]))
            if (
                relative.is_absolute()
                or not relative.parts
                or any(part in {"", ".", ".."} for part in relative.parts)
            ):
                raise RuntimeError("research context publication path is invalid")
            path = authority.joinpath(*relative.parts)
            metadata = os.lstat(path)
            if (
                stat.S_ISLNK(metadata.st_mode)
                or not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_size != item["bytes"]
                or _file_checksum(path) != item["sha256"]
            ):
                raise RuntimeError("research context publication file is invalid")
            expected.add(relative.as_posix())
        actual = {
            path.relative_to(authority).as_posix()
            for path in authority.rglob("*")
            if path.is_file()
        }
        if actual != expected:
            raise RuntimeError("research context publication members are invalid")
        agent_files = tuple(agent.iterdir())
        if len(agent_files) != 1 or agent_files[0].name != "agent-context.json":
            raise RuntimeError("research Agent context publication members are invalid")
        agent_path = agent / "agent-context.json"
        publication = manifest.get("publication")
        if not isinstance(publication, dict) or publication != {
            "authority_files_checksum": _checksum(files),
            "agent_context_sha256": _file_checksum(agent_path),
        }:
            raise RuntimeError("research context publication binding is invalid")
        execution = current_execution_authority(run_id)
        return ResearchContextArtifact(
            id=f"context-{checksum[:24]}",
            checksum=checksum,
            relative_path=f"authorities/{run_id}/context/manifest.json",
            manifest=manifest,
            agent_relative_path=f"runs/{run_id}/context/agent-context.json",
            agent_manifest=agent_manifest,
            execution_owner_id=None if execution is None else execution.owner_id,
            execution_fence=None if execution is None else execution.fence,
            publication_state=publication_state,
        )

    @staticmethod
    def _same_publication(
        left: ResearchContextArtifact,
        right: ResearchContextArtifact,
    ) -> bool:
        return (
            left.id,
            left.checksum,
            left.relative_path,
            left.manifest,
            left.agent_relative_path,
            left.agent_manifest,
        ) == (
            right.id,
            right.checksum,
            right.relative_path,
            right.manifest,
            right.agent_relative_path,
            right.agent_manifest,
        )

    @staticmethod
    def _durability_barrier(authority: Path, agent: Path) -> None:
        AutoQuantHarness._fsync_tree(authority)
        AutoQuantHarness._fsync_tree(agent)
        AutoQuantHarness._fsync_directory(authority.parent)
        AutoQuantHarness._fsync_directory(agent.parent)

    def _assert_publication_authority(self, run_id: str, operation) -> None:  # type: ignore[no-untyped-def]
        if self.database is None:
            operation()
            return
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                from us_stock_quant.infrastructure.orm import QuantResearchRunORM

                run = session.get(QuantResearchRunORM, run_id)
                if run is None or run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                assert_execution_authority(run)
                operation()
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def _publish_staging(
        self,
        staging: Path,
        authority: Path,
        agent: Path,
        *,
        run_id: str,
    ) -> None:
        self._require_owned_staging(staging, run_id)
        authority_stage = staging / "authority-context"
        agent_stage = staging / "agent-context"
        AutoQuantHarness._fsync_tree(authority_stage)
        AutoQuantHarness._fsync_tree(agent_stage)
        AutoQuantHarness._fsync_directory(staging)
        AutoQuantHarness._ensure_safe_workspace_parent(authority.parent)
        AutoQuantHarness._ensure_safe_workspace_parent(agent.parent)

        def publish() -> None:
            if authority.exists() or authority.is_symlink():
                raise RuntimeError("research context canonical authority conflict")
            os.replace(authority_stage, authority)
            AutoQuantHarness._fsync_directory(authority.parent)
            if agent.exists() or agent.is_symlink():
                raise RuntimeError("research Agent context canonical conflict")
            os.replace(agent_stage, agent)
            AutoQuantHarness._fsync_directory(agent.parent)

        self._assert_publication_authority(run_id, publish)
        (staging / "owner.json").unlink()
        os.rmdir(staging)
        self._staging_owner_path(staging, run_id).unlink()
        AutoQuantHarness._fsync_directory(staging.parent)

    def _finish_publication_staging(self, staging: Path, run_id: str) -> None:
        marker = self._staging_owner_path(staging, run_id)
        if staging.exists() or staging.is_symlink():
            self._require_owner_marker(staging, run_id)
            AutoQuantHarness._validate_owned_tree(staging)
            members = {item.name for item in staging.iterdir()}
            if members == {"owner.json"}:
                self._require_owned_staging(staging, run_id)
                (staging / "owner.json").unlink()
            elif members:
                raise RuntimeError("research context publication staging is ambiguous")
            os.rmdir(staging)
            AutoQuantHarness._fsync_directory(staging.parent)
        if marker.exists() or marker.is_symlink():
            self._require_owner_marker(staging, run_id)
            marker.unlink()
            AutoQuantHarness._fsync_directory(marker.parent)
        else:
            AutoQuantHarness._fsync_directory(staging.parent)

    def _database_binding_state(self, artifact: ResearchContextArtifact) -> str:
        if self.database is None:
            return "unbound"
        manifest = artifact.manifest
        run_id = manifest.get("run_id") if isinstance(manifest, dict) else None
        if type(run_id) is not str:
            return "conflict"
        with self.database.session_factory() as session:
            run = session.get(QuantResearchRunORM, run_id)
            stored = session.get(ResearchContextSnapshotORM, artifact.id)
            if (
                run is not None
                and stored is not None
                and run.context_id == artifact.id
                and stored.run_id == run_id
                and stored.checksum == artifact.checksum
                and stored.relative_path == artifact.relative_path
                and stored.manifest_json == artifact.manifest
                and artifact.agent_relative_path == f"runs/{run_id}/context/agent-context.json"
            ):
                return "bound"
            if run is not None and stored is None and run.context_id is None:
                return "unbound"
        return "conflict"

    def _recover_publication(
        self,
        run_id: str,
        *,
        question: str,
        include_trading_reports: bool,
    ) -> ResearchContextArtifact | None:
        staging, authority, agent = self._context_paths(run_id)
        if authority.exists() or authority.is_symlink():
            if not agent.exists() and not agent.is_symlink():
                self._require_owned_staging(staging, run_id)
                agent_stage = staging / "agent-context"
                AutoQuantHarness._fsync_tree(agent_stage)
                AutoQuantHarness._ensure_safe_workspace_parent(agent.parent)

                def publish_agent() -> None:
                    if agent.exists() or agent.is_symlink():
                        raise RuntimeError("research Agent context canonical conflict")
                    os.replace(agent_stage, agent)
                    AutoQuantHarness._fsync_directory(agent.parent)

                self._assert_publication_authority(run_id, publish_agent)
            self._durability_barrier(authority, agent)
            artifact = self._context_artifact(
                authority,
                agent,
                run_id=run_id,
                question=question,
                include_trading_reports=include_trading_reports,
                publication_state="recovered_unbound",
            )
            state = self._database_binding_state(artifact)
            if state == "conflict":
                raise RuntimeError("research context database publication authority conflicts")
            self._finish_publication_staging(staging, run_id)
            if state == "bound":
                return ResearchContextArtifact(
                    **{
                        **artifact.__dict__,
                        "publication_state": "recovered_bound",
                    }
                )
            return artifact
        if agent.exists() or agent.is_symlink():
            raise RuntimeError("research context publication is incomplete")
        return None

    def freeze(
        self,
        run_id: str,
        *,
        question: str,
        include_trading_reports: bool,
    ) -> ResearchContextArtifact:
        self._validate_run_id(run_id)
        recovered = self._recover_publication(
            run_id,
            question=question,
            include_trading_reports=include_trading_reports,
        )
        if recovered is not None:
            return recovered
        sec_facts: pd.DataFrame | None = None
        news_evidence: dict[str, object] | None = None
        exact_identity_required = False
        lock_method = getattr(self.data, "live_refresh_lock", None)
        guard = lock_method() if callable(lock_method) else nullcontext()
        with guard:
            snapshot = self.data.active_snapshot(DataMode.LIVE)  # type: ignore[attr-defined]
            if snapshot.mode is not DataMode.LIVE:
                raise ValueError("quantitative research requires a LIVE snapshot")
            exact_manifest = getattr(self.data, "manifest_for_snapshot", None)
            manifest = (
                exact_manifest(snapshot.id, DataMode.LIVE)
                if callable(exact_manifest)
                else self.data.manifest(DataMode.LIVE)  # type: ignore[attr-defined]
            )
            if manifest.get("snapshot_id") != snapshot.id:
                raise ValueError("LIVE snapshot manifest identity changed during freeze")
            strategy = self.research.strategy_evidence(DataMode.LIVE)  # type: ignore[attr-defined]
            if strategy.get("snapshot_id") != snapshot.id:
                raise ValueError("LIVE strategy identity changed during freeze")
            factors = [
                item
                for item in self.research.factor_studies(DataMode.LIVE)  # type: ignore[attr-defined]
                if item.get("snapshot_id") == snapshot.id
            ]
            portfolio = self.portfolios.default(DataMode.LIVE)  # type: ignore[attr-defined]
            trading_reports: list[dict[str, object]] = []
            exact_frame = getattr(self.data, "read_frame_for_snapshot", None)
            exact_identity_required = callable(exact_frame)
            manifest_files = manifest.get("files")
            sec_frame_name = None
            if isinstance(manifest_files, dict):
                if "sec_factor_facts" in manifest_files:
                    sec_frame_name = "sec_factor_facts"
                elif "sec_facts" in manifest_files:
                    sec_frame_name = "sec_facts"
            if callable(exact_frame):
                frame = exact_frame("bars", snapshot.id, DataMode.LIVE).copy()
                market = exact_frame("market", snapshot.id, DataMode.LIVE).copy()
                universe_history = exact_frame(
                    "universe_history", snapshot.id, DataMode.LIVE
                ).copy()
                if sec_frame_name is not None:
                    sec_facts = exact_frame(sec_frame_name, snapshot.id, DataMode.LIVE).copy()
            else:
                frame = self.data.read_frame("bars", DataMode.LIVE).copy()  # type: ignore[attr-defined]
                market = self.data.read_frame("market", DataMode.LIVE).copy()  # type: ignore[attr-defined]
                universe_history = self.data.read_frame(  # type: ignore[attr-defined]
                    "universe_history", DataMode.LIVE
                ).copy()
                if sec_frame_name is not None:
                    sec_facts = self.data.read_frame(  # type: ignore[attr-defined]
                        sec_frame_name, DataMode.LIVE
                    ).copy()

        frame["ticker"] = frame["ticker"].astype(str).str.upper()
        if exact_identity_required and "cik" not in frame:
            raise ValueError("LIVE snapshot bars require point-in-time CIK identity")
        if "cik" in frame:
            frame["cik"] = self._optional_cik_series(frame["cik"])
        required_market = {"session", "series", "value"}
        if not required_market <= set(market.columns):
            raise ValueError("LIVE research market data is missing required fields")
        market["series"] = market["series"].astype(str).str.upper()
        spy = market.loc[market["series"] == "SPY", ["session", "value"]].copy()
        if spy.empty:
            raise ValueError("LIVE research benchmark SPY is unavailable")
        frame["session"] = pd.to_datetime(frame["session"]).dt.date
        benchmark_price_frame = frame.copy()
        spy["session"] = pd.to_datetime(spy["session"]).dt.date
        if spy.duplicated("session").any():
            raise ValueError("LIVE research benchmark SPY has duplicate sessions")
        spy = spy.sort_values("session", kind="stable")
        calendar = xcals.get_calendar("XNYS")
        complete_sessions = tuple(
            timestamp.date()
            for timestamp in calendar.sessions_in_range(
                spy["session"].iloc[0], spy["session"].iloc[-1]
            )
        )
        if tuple(spy["session"]) != complete_sessions:
            raise ValueError("LIVE research benchmark SPY is not a complete XNYS session axis")
        feature_warmup_sessions = 252
        research_session_count = (
            FACTOR_PROMOTION_V1.minimum_price_market_sessions
            + FACTOR_PROMOTION_V1.holdout_sessions
            + FACTOR_PROMOTION_V1.purge_sessions
            + FACTOR_PROMOTION_V1.strategy_holdout_sessions
        )
        minimum_total = feature_warmup_sessions + research_session_count
        if len(complete_sessions) < minimum_total:
            raise ValueError(
                f"LIVE research history requires {minimum_total} sessions for warm-up and "
                "independent factor and strategy holdouts"
            )
        expected_sessions = complete_sessions
        research_sessions = expected_sessions[-research_session_count:]
        development_end = FACTOR_PROMOTION_V1.minimum_price_market_sessions
        factor_holdout_end = development_end + FACTOR_PROMOTION_V1.holdout_sessions
        factor_embargo_end = factor_holdout_end + FACTOR_PROMOTION_V1.purge_sessions
        development_sessions = research_sessions[:development_end]
        factor_holdout_sessions = research_sessions[development_end:factor_holdout_end]
        factor_to_strategy_embargo_sessions = research_sessions[
            factor_holdout_end:factor_embargo_end
        ]
        strategy_holdout_sessions = research_sessions[factor_embargo_end:]
        warmup_sessions = expected_sessions[:-research_session_count]
        history = membership_by_session(universe_history)
        exact_membership: dict[date, frozenset[str]] = {}
        for session in expected_sessions:
            applicable = [effective for effective in history if effective <= session]
            if not applicable:
                raise ValueError("historical universe has no applicable development membership")
            exact_membership[session] = frozenset(history[max(applicable)] - {"SPY"})
        if any(len(members) > MAX_ASSETS for members in exact_membership.values()):
            selected_membership = build_point_in_time_liquid_membership(
                history,
                expected_sessions,
                frame,
                target_size=POINT_IN_TIME_TARGET_SIZE,
                lookback_sessions=POINT_IN_TIME_LOOKBACK_SESSIONS,
                minimum_observation_ratio=POINT_IN_TIME_MINIMUM_OBSERVATION_RATIO,
                minimum_member_coverage=POINT_IN_TIME_MINIMUM_MEMBER_COVERAGE,
            )
            expected_sessions = tuple(selected_membership)
            selection_policy = point_in_time_liquid_membership_policy()
        else:
            selected_membership = exact_membership
            selection_policy = {"method": "exact_historical_membership"}
        # Liquidity selection intentionally drops the lookback-only prefix.  The
        # frozen partition authority must therefore be derived from the final
        # investable session axis, not from the pre-selection benchmark axis.
        if len(expected_sessions) < minimum_total:
            raise ValueError(
                f"LIVE research history requires {minimum_total} sessions after point-in-time "
                "universe selection"
            )
        research_sessions = expected_sessions[-research_session_count:]
        development_sessions = research_sessions[:development_end]
        factor_holdout_sessions = research_sessions[development_end:factor_holdout_end]
        factor_to_strategy_embargo_sessions = research_sessions[
            factor_holdout_end:factor_embargo_end
        ]
        strategy_holdout_sessions = research_sessions[factor_embargo_end:]
        warmup_sessions = expected_sessions[:-research_session_count]
        membership_rows = [
            {"session": session.isoformat(), "symbols": sorted(selected_membership[session])}
            for session in expected_sessions
        ]
        if any(not 5 <= len(item["symbols"]) <= MAX_ASSETS for item in membership_rows):  # type: ignore[arg-type]
            raise ValueError("historical development universe is outside the supported bound")
        symbols = sorted(
            {symbol for item in membership_rows for symbol in item["symbols"]}  # type: ignore[misc]
        )
        if not 5 <= len(symbols) <= MAX_ASSET_UNION:
            raise ValueError("historical development asset union is outside the supported bound")
        member_grid = {
            (date.fromisoformat(str(item["session"])), symbol)
            for item in membership_rows
            for symbol in item["symbols"]  # type: ignore[union-attr]
        }
        package_frame = benchmark_price_frame.loc[
            benchmark_price_frame["session"].isin(expected_sessions)
            & benchmark_price_frame["ticker"].isin(symbols)
        ].copy()
        frame = frame.loc[
            [
                (session, ticker) in member_grid
                for session, ticker in frame[["session", "ticker"]].itertuples(
                    index=False, name=None
                )
            ]
        ].copy()
        counts = frame.groupby("session")["ticker"].nunique()
        expected_counts = {
            date.fromisoformat(str(item["session"])): len(item["symbols"])  # type: ignore[arg-type]
            for item in membership_rows
        }
        common_sessions = sorted(
            session for session, count in counts.items() if count == expected_counts.get(session)
        )
        scored_research_sessions = (
            development_sessions + factor_holdout_sessions + strategy_holdout_sessions
        )
        complete_research_sessions = tuple(
            session for session in scored_research_sessions if session in set(common_sessions)
        )
        if len(complete_research_sessions) < len(scored_research_sessions):
            raise ValueError("LIVE research development history is below the fixed minimum")
        frame = frame.loc[frame["session"].isin(expected_sessions)].copy()
        spy = spy.loc[spy["session"].isin(expected_sessions)].copy()

        if include_trading_reports and self.trading_reports is not None:
            candidates = self.trading_reports(cutoff=development_sessions[-1])
            if not isinstance(candidates, list):
                raise ValueError("TradingAgents development summary is invalid")
            cutoff = development_sessions[-1].isoformat()
            for item in candidates[:20]:
                if not isinstance(item, dict):
                    continue
                ticker = item.get("ticker")
                analysis_date = item.get("analysis_date")
                signal = item.get("signal")
                if (
                    type(ticker) is str
                    and 0 < len(ticker.strip()) <= 16
                    and type(analysis_date) is str
                    and len(analysis_date) == 10
                    and analysis_date <= cutoff
                    and type(signal) is str
                    and 0 < len(signal.strip()) <= 80
                ):
                    trading_reports.append(
                        {
                            "ticker": ticker.strip().upper(),
                            "analysis_date": analysis_date,
                            "signal": signal.strip(),
                        }
                    )

        staging, authority_root, agent_canonical_root = self._prepare_staging(run_id)
        context_root = staging / "authority-context"
        ohlcv_root = context_root / "ohlcv"
        ohlcv_root.mkdir()
        assets: list[dict[str, str]] = []
        file_records: list[dict[str, object]] = []
        risk_exposure_manifest: str | None = None
        security_identity_manifest: str | None = None
        membership_manifest = {
            "schema_version": 3,
            "calendar": "XNYS",
            "first_session": expected_sessions[0].isoformat(),
            "last_session": expected_sessions[-1].isoformat(),
            "asset_union": symbols,
            "selection": selection_policy,
            "membership": membership_rows,
            "partitions": {
                "warmup_sessions": [session.isoformat() for session in warmup_sessions],
                "development_sessions": [session.isoformat() for session in development_sessions],
                "factor_holdout_sessions": [
                    session.isoformat() for session in factor_holdout_sessions
                ],
                "factor_to_strategy_embargo_sessions": [
                    session.isoformat() for session in factor_to_strategy_embargo_sessions
                ],
                "strategy_holdout_sessions": [
                    session.isoformat() for session in strategy_holdout_sessions
                ],
            },
        }
        membership_path = context_root / "development-membership.json"
        _write_json(membership_path, membership_manifest)
        file_records.append(
            {
                "path": "development-membership.json",
                "rows": len(membership_rows),
                "bytes": membership_path.stat().st_size,
                "sha256": _file_checksum(membership_path),
            }
        )
        if "cik" in package_frame:
            security_identities = self._security_identity_frame(package_frame)
            identity_path = context_root / "security-identities.csv"
            security_identities.to_csv(identity_path, index=False, lineterminator="\n")
            security_identity_manifest = "security-identities.csv"
            file_records.append(
                {
                    "path": security_identity_manifest,
                    "rows": len(security_identities),
                    "bytes": identity_path.stat().st_size,
                    "sha256": _file_checksum(identity_path),
                }
            )
        if sec_facts is not None and sec_frame_name == "sec_factor_facts":
            if "sector" not in frame:
                raise ValueError("LIVE research sector exposure is unavailable")
            risk_columns = ["session", "ticker", "close", "sector"]
            if "cik" in frame:
                risk_columns.insert(2, "cik")
            risk_features = frame[risk_columns].copy()
            risk_features["decision_at"] = risk_features["session"].map(
                lambda session: calendar.session_close(pd.Timestamp(session)).to_pydatetime()
            )
            risk_exposures = materialize_sec_market_cap(risk_features, sec_facts)
            risk_output_columns = ["session", "ticker"]
            if "cik" in risk_exposures:
                risk_output_columns.append("cik")
            risk_output_columns.extend(
                [
                    "sector",
                    "market_cap",
                    "market_cap_available_at",
                    "market_cap_period_end",
                    "market_cap_accession",
                ]
            )
            risk_exposures = risk_exposures[risk_output_columns].rename(columns={"session": "date"})
            if (
                len(risk_exposures) != len(member_grid)
                or risk_exposures.duplicated(["date", "ticker"]).any()
                or risk_exposures["sector"].isna().any()
                or risk_exposures["sector"].astype(str).str.strip().eq("").any()
            ):
                raise ValueError("LIVE research risk exposure grid is incomplete")
            risk_exposures = risk_exposures.sort_values(
                ["date", "ticker"], kind="stable", ignore_index=True
            )
            risk_path = context_root / "risk-exposures.csv"
            risk_exposures.to_csv(risk_path, index=False, lineterminator="\n")
            risk_exposure_manifest = "risk-exposures.csv"
            file_records.append(
                {
                    "path": risk_exposure_manifest,
                    "rows": len(risk_exposures),
                    "bytes": risk_path.stat().st_size,
                    "sha256": _file_checksum(risk_path),
                }
            )
        if self.database is not None:
            previous = calendar.previous_session(pd.Timestamp(expected_sessions[0]))
            news_evidence = build_frozen_news_evidence(
                self.database,
                symbols,
                first_available_at=calendar.session_close(previous).to_pydatetime(),
                last_available_at=calendar.session_close(
                    pd.Timestamp(expected_sessions[-1])
                ).to_pydatetime(),
            )
            news_path = context_root / "news-evidence.json"
            _write_json(news_path, news_evidence)
            file_records.append(
                {
                    "path": "news-evidence.json",
                    "rows": len(news_evidence["events"]) + len(news_evidence["provider_runs"]),
                    "bytes": news_path.stat().st_size,
                    "sha256": _file_checksum(news_path),
                }
            )
        for symbol in symbols:
            output = self._tradeable_asset_frame(
                package_frame.loc[package_frame["ticker"] == symbol]
            )
            path = ohlcv_root / f"{symbol}.csv"
            output.to_csv(path, index=False, lineterminator="\n")
            assets.append(
                {
                    "symbol": symbol,
                    "venue": "US-COMPOSITE",
                    "currency": "USD",
                    "path": f"ohlcv/{symbol}.csv",
                }
            )
            file_records.append(
                {
                    "path": f"ohlcv/{symbol}.csv",
                    "rows": len(output),
                    "bytes": path.stat().st_size,
                    "sha256": _file_checksum(path),
                }
            )

        benchmark_root = context_root / "benchmarks"
        benchmark_root.mkdir()
        benchmark = self._benchmark_close_frame(spy)
        benchmark_path = benchmark_root / "SPY.csv"
        benchmark.to_csv(benchmark_path, index=False, lineterminator="\n")
        file_records.append(
            {
                "path": "benchmarks/SPY.csv",
                "rows": len(benchmark),
                "bytes": benchmark_path.stat().st_size,
                "sha256": _file_checksum(benchmark_path),
            }
        )
        equal_weight = self._investable_equal_weight_frame(
            benchmark_price_frame,
            sessions=expected_sessions,
            memberships=membership_rows,
            calendar=calendar,
        )
        equal_weight_path = benchmark_root / "investable_equal_weight.levels.csv"
        equal_weight.to_csv(equal_weight_path, index=False, lineterminator="\n")
        file_records.append(
            {
                "path": "benchmarks/investable_equal_weight.levels.csv",
                "rows": len(equal_weight),
                "bytes": equal_weight_path.stat().st_size,
                "sha256": _file_checksum(equal_weight_path),
            }
        )

        dataset = {
            "schemaVersion": 4,
            "kind": "autoquant-ohlcv-dataset-package",
            "id": f"northstar-{snapshot.id}",
            "version": expected_sessions[-1].isoformat(),
            "assetClass": "equity",
            "frequency": "1d",
            "market": {
                "clock": "session",
                "calendar": "XNYS",
                "timezone": "America/New_York",
            },
            "priceAdjustment": "raw",
            "panelPolicy": {
                "alignment": "observed-only",
                "missingObservation": "absent-no-fill",
            },
            "provider": {
                "name": str(manifest.get("metadata", {}).get("provider", "northstar-live")),
                "retrievedAt": None,
                "sourceUri": None,
                "terms": "Private Northstar LIVE research snapshot; local research use only.",
            },
            "assets": assets,
        }
        dataset_path = context_root / "dataset-package.json"
        _write_json(dataset_path, dataset)
        file_records.append(
            {
                "path": "dataset-package.json",
                "rows": len(assets),
                "bytes": dataset_path.stat().st_size,
                "sha256": _file_checksum(dataset_path),
            }
        )

        prediction_assets = symbols
        request = {
            "schemaVersion": 1,
            "kind": "autoquant-research-request",
            "title": "Northstar bounded factor research",
            "question": question,
            "decisionContext": (
                "Evaluate a complementary factor for the current formal Northstar strategy; "
                "research does not change formal decisions or create orders."
            ),
            "assets": [
                {
                    "symbol": symbol,
                    "assetClass": "equity",
                    "venue": "US-COMPOSITE",
                    "positionRole": "long-only",
                }
                for symbol in symbols
            ],
            "direction": "long",
            "factorPolicy": {
                "claim": "decision-signal",
                "knownStyle": None,
                "outcome": "forward-return",
                "predictionAssets": prediction_assets,
            },
            "horizon": "one to four weeks",
            "hypotheses": [
                "A causal factor drawn only from frozen development price, market, SEC, or "
                "news evidence may add information not captured by the formal strategy."
            ],
            "constraints": [
                "Use only the frozen LIVE context.",
                "Use the exact development-membership manifest and member-day rows only.",
                "Do not change the universe, horizon, costs, Judge, or risk mandate.",
                "Treat the frozen SPY close series as read-only formal-strategy context.",
                "No live trading or order authority.",
            ],
            "deliverables": [
                "Immutable factor experiments judged by AutoQuant",
                "A bounded decision-support conclusion",
            ],
            "source": {
                "system": "local",
                "workspaceId": "northstar",
                "sessionId": run_id,
                "artifactPath": "context/manifest.json",
                "artifactRevision": f"sha256:{manifest.get('checksum', snapshot.id)}",
            },
        }
        request_path = context_root / "research-request.json"
        _write_json(request_path, request)
        file_records.append(
            {
                "path": "research-request.json",
                "rows": 1,
                "bytes": request_path.stat().st_size,
                "sha256": _file_checksum(request_path),
            }
        )

        market_evidence_manifest = self._export_market_evidence(
            context_root,
            file_records,
            symbols=tuple(symbols),
            member_grid=member_grid,
            start=expected_sessions[0],
            end=expected_sessions[-1],
        )

        raw_strategy_id = strategy.get("strategy")
        if type(raw_strategy_id) is not str or not raw_strategy_id:
            raise ValueError("LIVE research strategy identity is invalid")
        strategy_id = (
            raw_strategy_id
            if raw_strategy_id.startswith("strategy-")
            else f"strategy-{raw_strategy_id}"
        )
        market_evidence_manifest.update(
            self._export_benchmark_evidence(
                context_root,
                file_records,
                market=market,
                sessions=expected_sessions,
                calendar=calendar,
                snapshot_id=snapshot.id,
                strategy_id=strategy_id,
            )
        )
        development_member_rows = tuple(
            item
            for item in membership_rows
            if date.fromisoformat(str(item["session"])) in development_sessions
        )
        coverage_by_symbol = []
        for symbol in symbols:
            expected = sum(symbol in item["symbols"] for item in development_member_rows)  # type: ignore[operator]
            observed = frame.loc[
                frame["ticker"].eq(symbol) & frame["session"].isin(development_sessions),
                "session",
            ].nunique()
            if expected:
                coverage_by_symbol.append(float(observed) / float(expected))
        if not coverage_by_symbol:
            raise ValueError("LIVE research development membership is empty")
        feature_catalog: dict[str, list[str]] = {
            "price_volume": sorted(
                {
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
                }
            )
        }
        development_market = market.loc[
            pd.to_datetime(market["session"], errors="raise").dt.date.le(development_sessions[-1])
        ].copy()
        market_identity = pd.DataFrame(
            {
                "series": development_market["series"].astype(str),
                "feature": development_market["series"].map(
                    lambda series: f"market_{_feature_name(series)}"
                ),
            }
        ).drop_duplicates()
        unambiguous_market = market_identity.groupby("feature")["series"].nunique().eq(1)
        market_features = sorted(
            feature for feature, is_unambiguous in unambiguous_market.items() if is_unambiguous
        )
        if market_features:
            feature_catalog["market"] = market_features
        if sec_facts is not None:
            if not {"tag", "ticker", "available_at"} <= set(sec_facts):
                raise ValueError("LIVE SEC facts are missing their causal identity")
            development_close = calendar.session_close(pd.Timestamp(development_sessions[-1]))
            causal_facts = sec_facts.loc[
                pd.to_datetime(sec_facts["available_at"], utc=True, errors="raise").le(
                    development_close
                )
            ].copy()
            causal_facts["feature"] = causal_facts["tag"].map(
                lambda tag: f"sec_{_feature_name(tag)}"
            )
            tag_counts = causal_facts.groupby("feature")["tag"].nunique()
            causal_facts = causal_facts.loc[
                causal_facts["feature"].isin(tag_counts.loc[tag_counts.eq(1)].index)
            ]
            ranked = (
                causal_facts.groupby("feature")
                .agg(tickers=("ticker", "nunique"), observations=("feature", "size"))
                .reset_index()
                .sort_values(
                    ["tickers", "observations", "feature"],
                    ascending=[False, False, True],
                    kind="stable",
                )
            )
            sec_features = sorted(ranked["feature"].head(256).tolist())
            if sec_features:
                feature_catalog["sec"] = sec_features
        if news_evidence is not None and news_evidence.get("provider_runs"):
            feature_catalog["news_ai"] = [
                "news_ai_impact",
                "news_event_count",
            ]
        agent_manifest = {
            "schema_version": 1,
            "mode": "live",
            "strategy": {"id": strategy_id},
            "development": {
                "sources": sorted(feature_catalog),
                "coverage": {
                    "median": float(median(coverage_by_symbol)),
                    "minimum_fold": min(coverage_by_symbol),
                },
                "features": feature_catalog,
            },
            "trading_reports": trading_reports,
        }
        agent_bytes = (_canonical_json(agent_manifest) + "\n").encode()
        context_without_checksum = {
            "schema_version": 1,
            "mode": "live",
            "run_id": run_id,
            "created_at": datetime.now(UTC).isoformat(),
            "snapshot_id": snapshot.id,
            "snapshot_checksum": str(manifest.get("checksum", "")),
            "latest_session": expected_sessions[-1].isoformat(),
            "strategy_id": strategy_id,
            "strategy_status": strategy["status"],
            "strategy_evidence": strategy,
            "factor_studies": factors,
            "portfolio": portfolio,
            "include_trading_reports": include_trading_reports,
            "trading_reports": trading_reports,
            "question": question,
            "market_data": {
                "symbols": symbols,
                "prediction_assets": prediction_assets,
                "benchmark": "SPY",
                "common_sessions": len(complete_research_sessions),
                "calendar": "XNYS",
                "expected_sessions": [session.isoformat() for session in expected_sessions],
                "partitions": {
                    "warmup_sessions": [session.isoformat() for session in warmup_sessions],
                    "development_sessions": [
                        session.isoformat() for session in development_sessions
                    ],
                    "factor_holdout_sessions": [
                        session.isoformat() for session in factor_holdout_sessions
                    ],
                    "factor_to_strategy_embargo_sessions": [
                        session.isoformat() for session in factor_to_strategy_embargo_sessions
                    ],
                    "strategy_holdout_sessions": [
                        session.isoformat() for session in strategy_holdout_sessions
                    ],
                },
                "first_session": str(expected_sessions[0]),
                "last_session": str(expected_sessions[-1]),
                "price_basis": "raw_tradeable",
                "volume_basis": "raw_shares",
                "adjusted_close_basis": "split_and_dividend_adjusted",
                "corporate_action_evidence": {
                    "status": "unavailable",
                    "reason": "source_does_not_publish_point_in_time_actions",
                },
                "benchmark_source": "snapshot.market.SPY.adjusted_close",
                "membership_manifest": "development-membership.json",
                **(
                    {"security_identity_manifest": security_identity_manifest}
                    if security_identity_manifest is not None
                    else {}
                ),
                **(
                    {"risk_exposure_manifest": risk_exposure_manifest}
                    if risk_exposure_manifest is not None
                    else {}
                ),
                **market_evidence_manifest,
            },
            "files": file_records,
            "publication": {
                "authority_files_checksum": _checksum(file_records),
                "agent_context_sha256": hashlib.sha256(agent_bytes).hexdigest(),
            },
        }
        context_checksum = _checksum(context_without_checksum)
        context_manifest = json.loads(
            _canonical_json({**context_without_checksum, "context_checksum": context_checksum})
        )
        manifest_path = context_root / "manifest.json"
        _write_json(manifest_path, context_manifest)
        agent_root = staging / "agent-context"
        _write_json(agent_root / "agent-context.json", agent_manifest)
        self._publish_staging(
            staging,
            authority_root,
            agent_canonical_root,
            run_id=run_id,
        )
        return self._context_artifact(
            authority_root,
            agent_canonical_root,
            run_id=run_id,
            question=question,
            include_trading_reports=include_trading_reports,
            publication_state="new_unbound",
        )

    def _export_market_evidence(
        self,
        context_root: Path,
        file_records: list[dict[str, object]],
        *,
        symbols: tuple[str, ...],
        member_grid: set[tuple[date, str]],
        start: date,
        end: date,
    ) -> dict[str, object]:
        result: dict[str, object] = {}
        evidence_root = context_root / "market-evidence"
        if self.market_evidence is not None and self.sip_provider is not None:
            request = EvidenceRequest.sip_daily_bars(symbols, start, end)
            try:
                receipt = self.market_evidence.capture(request, self.sip_provider)
            except EvidenceProviderError as error:
                result["vwap_evidence"] = {
                    "status": "unavailable",
                    "reason": error.code,
                    "retryable": error.retryable,
                }
            else:
                rows = tuple(
                    row
                    for row in self.market_evidence.daily_bars(receipt.id)
                    if (row.session, row.ticker) in member_grid
                )
                if {(row.session, row.ticker) for row in rows} != member_grid:
                    result["vwap_evidence"] = {
                        "status": "unavailable",
                        "reason": "evidence_grid_incomplete",
                        "retryable": True,
                    }
                else:
                    evidence_root.mkdir(exist_ok=True)
                    vwap_path = evidence_root / "vwap.csv"
                    vwap_frame = pd.DataFrame(
                        [
                            {
                                "date": row.session.isoformat(),
                                "ticker": row.ticker,
                                "vwap": row.vwap,
                                "vwap_provider": "alpaca-sip-vwap",
                                "vwap_available_at": row.available_at.isoformat(),
                            }
                            for row in sorted(rows, key=lambda item: (item.session, item.ticker))
                        ]
                    )
                    vwap_frame.to_csv(vwap_path, index=False, lineterminator="\n")
                    receipt_path = evidence_root / "vwap-receipt.json"
                    receipt_payload = {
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
                    _write_json(receipt_path, receipt_payload)
                    for path, rows_count in ((vwap_path, len(rows)), (receipt_path, 1)):
                        self._append_file_record(context_root, file_records, path, rows_count)
                    result.update(
                        {
                            "vwap_receipt_id": receipt.id,
                            "vwap_evidence": {
                                "status": "complete",
                                "provider": "alpaca-sip-vwap",
                                "artifact": "market-evidence/vwap.csv",
                                "receipt_artifact": "market-evidence/vwap-receipt.json",
                                "receipt_id": receipt.id,
                            },
                        }
                    )
        if self.corporate_actions is not None:
            refresh = getattr(self.corporate_actions, "refresh", None)
            if not callable(refresh):
                raise ValueError("corporate action evidence service is invalid")
            try:
                coverage = refresh(symbols=symbols, start=start, end=end)
            except EvidenceProviderError as error:
                result["corporate_action_evidence"] = {
                    "status": "unavailable",
                    "reason": error.code,
                    "retryable": error.retryable,
                }
            else:
                if not isinstance(coverage, CorporateActionCoverage):
                    raise ValueError("corporate action evidence service is invalid")
                if not coverage.formal_available:
                    result["corporate_action_evidence"] = {
                        "status": "unavailable",
                        "reason": "corporate_action_sources_disagree",
                    }
                else:
                    evidence_root.mkdir(exist_ok=True)
                    action_path = evidence_root / "corporate-actions.json"
                    action_payload = self._corporate_action_payload(
                        coverage, symbols=symbols, start=start, end=end
                    )
                    _write_json(action_path, action_payload)
                    self._append_file_record(
                        context_root,
                        file_records,
                        action_path,
                        len(action_payload["actions"]),
                    )
                    match_checksums = sorted(item.checksum for item in coverage.matches)
                    result.update(
                        {
                            "corporate_action_match_checksums": match_checksums,
                            "corporate_action_evidence": {
                                "status": "complete",
                                "source": action_payload["source"],
                                "artifact": "market-evidence/corporate-actions.json",
                                "match_checksums": match_checksums,
                                "receipt_ids": sorted(coverage.receipt_ids),
                            },
                        }
                    )
        return result

    def _export_benchmark_evidence(
        self,
        context_root: Path,
        file_records: list[dict[str, object]],
        *,
        market: pd.DataFrame,
        sessions: tuple[date, ...],
        calendar: object,
        snapshot_id: str,
        strategy_id: str,
    ) -> dict[str, object]:
        load_strategy = getattr(self.research, "strategy_benchmark", None)
        if not callable(load_strategy):
            return {}
        formal = load_strategy(DataMode.LIVE)
        if not isinstance(formal, dict):
            return {}
        if (
            formal.get("snapshot_id") != snapshot_id
            or formal.get("strategy_version_id") != strategy_id
            or not isinstance(formal.get("points"), list)
        ):
            return {}

        normalized = market[["session", "series", "value"]].copy()
        normalized["session"] = pd.to_datetime(normalized["session"], errors="raise").dt.date
        normalized["series"] = normalized["series"].astype(str).str.upper()
        if normalized.duplicated(["session", "series"]).any():
            raise ValueError("LIVE benchmark evidence has duplicate sessions")
        market_levels: dict[str, list[float]] = {}
        for name in ("SPY", "QQQ"):
            selected = normalized.loc[
                normalized["series"].eq(name) & normalized["session"].isin(sessions)
            ].sort_values("session", kind="stable")
            if tuple(selected["session"]) != sessions:
                return {}
            market_levels[name] = selected["value"].astype(float).tolist()

        formal_frame = pd.DataFrame(formal["points"])
        if not {"session", "nav"} <= set(formal_frame):
            return {}
        formal_frame["session"] = pd.to_datetime(formal_frame["session"], errors="raise").dt.date
        if formal_frame.duplicated("session").any():
            raise ValueError("formal strategy benchmark has duplicate sessions")
        formal_frame = formal_frame.loc[formal_frame["session"].isin(sessions)].sort_values(
            "session", kind="stable"
        )
        if tuple(formal_frame["session"]) != sessions:
            return {}

        available_at = [calendar.session_close(pd.Timestamp(item)).isoformat() for item in sessions]
        level_sets = {
            **market_levels,
            "formal_strategy": formal_frame["nav"].astype(float).tolist(),
        }
        benchmark_root = context_root / "benchmarks"
        items: list[dict[str, str]] = []
        for name in ("SPY", "QQQ", "formal_strategy"):
            path = benchmark_root / f"{name}.levels.csv"
            pd.DataFrame(
                {
                    "date": [item.isoformat() for item in sessions],
                    "level": level_sets[name],
                    "available_at": available_at,
                }
            ).to_csv(path, index=False, lineterminator="\n")
            self._append_file_record(context_root, file_records, path, len(sessions))
            items.append(
                {
                    "name": name,
                    "artifact": f"benchmarks/{name}.levels.csv",
                    "source": (
                        f"research-context.strategy.{strategy_id}.nav"
                        if name == "formal_strategy"
                        else f"snapshot.market.{name}.adjusted_close"
                    ),
                    "price_basis": (
                        "strategy_nav" if name == "formal_strategy" else "adjusted_close"
                    ),
                }
            )
        return {"benchmark_evidence": {"status": "complete", "items": items}}

    @staticmethod
    def _investable_equal_weight_frame(
        source: pd.DataFrame,
        *,
        sessions: tuple[date, ...],
        memberships: list[dict[str, object]],
        calendar: object,
    ) -> pd.DataFrame:
        required = {"session", "ticker", "adjusted_close"}
        if not required <= set(source.columns) or len(memberships) != len(sessions):
            raise ValueError("LIVE investable equal-weight evidence is incomplete")
        prices = source.loc[
            source["session"].isin(sessions),
            ["session", "ticker", "adjusted_close"],
        ].copy()
        if prices.duplicated(["session", "ticker"]).any():
            raise ValueError("LIVE investable equal-weight evidence has duplicate prices")
        indexed = prices.set_index(["session", "ticker"])["adjusted_close"]
        levels = [1.0]
        for offset in range(1, len(sessions)):
            raw_members = memberships[offset].get("symbols")
            if not isinstance(raw_members, list) or not raw_members:
                raise ValueError("LIVE investable equal-weight membership is invalid")
            returns: list[float] = []
            for symbol in raw_members:
                if type(symbol) is not str:
                    raise ValueError("LIVE investable equal-weight membership is invalid")
                try:
                    previous = float(indexed.loc[(sessions[offset - 1], symbol)])
                    current = float(indexed.loc[(sessions[offset], symbol)])
                except KeyError:
                    raise ValueError(
                        "LIVE investable equal-weight evidence is incomplete"
                    ) from None
                if not math.isfinite(previous) or not math.isfinite(current) or previous <= 0:
                    raise ValueError("LIVE investable equal-weight price is invalid")
                returns.append(current / previous - 1.0)
            level = levels[-1] * (1.0 + math.fsum(returns) / len(returns))
            if not math.isfinite(level) or level <= 0:
                raise ValueError("LIVE investable equal-weight level is invalid")
            levels.append(level)
        return pd.DataFrame(
            {
                "date": [session.isoformat() for session in sessions],
                "available_at": [
                    calendar.session_close(pd.Timestamp(session)).isoformat()
                    for session in sessions
                ],
                "level": levels,
            }
        )

    @staticmethod
    def _append_file_record(
        context_root: Path,
        file_records: list[dict[str, object]],
        path: Path,
        rows: int,
    ) -> None:
        file_records.append(
            {
                "path": path.relative_to(context_root).as_posix(),
                "rows": rows,
                "bytes": path.stat().st_size,
                "sha256": _file_checksum(path),
            }
        )

    @staticmethod
    def _corporate_action_payload(
        coverage: CorporateActionCoverage,
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
    ) -> dict[str, object]:
        record_by_checksum = {record.checksum: record for record in coverage.records}
        record_providers = {record.provider for record in coverage.records}
        receipt_providers = {provider for provider, _receipt_id in coverage.receipt_by_provider}
        legacy_providers = {"alpaca_corporate_actions", "massive_corporate_actions"}
        dual_formal = (
            record_providers == legacy_providers
            and receipt_providers == legacy_providers
            and any(match.action_type == "dividend" for match in coverage.matches)
        )
        legacy = (
            not dual_formal
            and record_providers == legacy_providers
            and (not receipt_providers or receipt_providers == legacy_providers)
        )
        if dual_formal:
            source = DUAL_SOURCE_CORPORATE_ACTION_SOURCE
        elif legacy:
            source = LEGACY_CORPORATE_ACTION_SOURCE
        elif (
            record_providers <= {"alpaca_corporate_actions"}
            and receipt_providers <= {"alpaca_corporate_actions"}
            and len(coverage.receipt_ids) == 1
        ):
            source = FORMAL_CORPORATE_ACTION_SOURCE
        else:
            raise ValueError("corporate action evidence source is invalid")
        calendar = TradingCalendar()
        actions: list[dict[str, object]] = []
        ordered_matches = tuple(sorted(coverage.matches, key=lambda item: item.checksum))
        for match in ordered_matches:
            if legacy:
                if match.status != "confirmed" or len(match.source_event_checksums) != 2:
                    raise ValueError("corporate action evidence is not formally confirmed")
                try:
                    sources = tuple(
                        record_by_checksum[item] for item in match.source_event_checksums
                    )
                except KeyError:
                    raise ValueError("corporate action evidence records are incomplete") from None
                first, second = sources
                if (
                    first.record_date != second.record_date
                    or first.payable_date != second.payable_date
                ):
                    raise ValueError("corporate action source dates disagree")
                if first.record_date is None or first.payable_date is None:
                    raise ValueError("corporate action settlement dates are incomplete")
                primary = first
            else:
                primary = NorthstarResearchContextExporter._formal_primary_action_record(
                    match,
                    record_by_checksum,
                )
            source_records = tuple(
                record_by_checksum[checksum]
                for checksum in match.source_event_checksums
                if checksum in record_by_checksum
            )
            record_date = primary.record_date
            payable_date = primary.payable_date
            if source == DUAL_SOURCE_CORPORATE_ACTION_SOURCE:
                record_dates = {item.record_date for item in source_records}
                payable_dates = {item.payable_date for item in source_records}
                record_date = next(iter(record_dates)) if len(record_dates) == 1 else None
                payable_date = next(iter(payable_dates)) if len(payable_dates) == 1 else None
            actions.append(
                {
                    "match_checksum": match.checksum,
                    "kind": "split" if match.action_type == "split" else "cash_dividend",
                    "ticker": match.ticker,
                    "ex_session": match.effective_date.isoformat(),
                    "record_session": None if record_date is None else record_date.isoformat(),
                    "payable_date": None if payable_date is None else payable_date.isoformat(),
                    # Alpaca's current endpoint exposes process_date, not a
                    # guaranteed historical announcement timestamp. This event
                    # is therefore bound only to its mechanical ex-session open
                    # and is never exposed as a point-in-time alpha feature.
                    "available_at": calendar.session_open(match.effective_date).isoformat(),
                    "ratio": None if match.ratio is None else str(match.ratio),
                    "cash_per_share": None if match.cash is None else str(match.cash),
                }
            )
        return {
            "schema_version": 1,
            "source": source,
            "symbols": list(symbols),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "receipt_ids": sorted(coverage.receipt_ids),
            "match_checksums": [item.checksum for item in ordered_matches],
            "actions": actions,
        }

    @staticmethod
    def _formal_primary_action_record(
        match: CorporateActionMatch,
        record_by_checksum: dict[str, CorporateActionRecord],
    ) -> CorporateActionRecord:
        source_records = tuple(
            sorted(
                (
                    record_by_checksum[checksum]
                    for checksum in match.source_event_checksums
                    if checksum in record_by_checksum
                ),
                key=lambda item: item.checksum,
            )
        )
        if (
            not source_records
            or not any(record.provider == "alpaca_corporate_actions" for record in source_records)
            or any(
                record.provider not in {"alpaca_corporate_actions", "massive_corporate_actions"}
                for record in source_records
            )
        ):
            raise ValueError("corporate action primary record is invalid")
        primary = next(
            (record for record in source_records if record.provider == "alpaca_corporate_actions"),
            source_records[0],
        )
        supporting_checksums = tuple(
            checksum for checksum in match.source_event_checksums if checksum != primary.checksum
        )
        providers = {record.provider: record for record in source_records}
        if (
            match.action_type == "dividend"
            and match.status == "confirmed"
            and set(providers) == {"alpaca_corporate_actions", "massive_corporate_actions"}
        ):
            restored = CorporateActionMatch.confirmed_dividend(
                providers["alpaca_corporate_actions"],
                providers["massive_corporate_actions"],
            )
        else:
            restored = CorporateActionMatch.from_primary(
                status=match.status,
                record=primary,
                supporting_checksums=supporting_checksums,
            )
        if restored.checksum != match.checksum:
            raise ValueError("corporate action match authority is invalid")
        if match.action_type == "dividend":
            if (
                match.status not in {"confirmed", "confirmed_primary"}
                or match.cash is None
                or match.cash <= 0
                or match.currency != "USD"
            ):
                raise ValueError("corporate action evidence is not formally confirmed")
        elif match.action_type == "split":
            non_event_support = set(match.source_event_checksums) - set(record_by_checksum)
            if (
                match.status not in {"confirmed", "confirmed_primary"}
                or match.ratio is None
                or match.ratio <= 0
                or (match.status == "confirmed" and not non_event_support)
                or (match.status == "confirmed_primary" and bool(non_event_support))
            ):
                raise ValueError("corporate action evidence is not formally confirmed")
        else:
            raise ValueError("corporate action evidence is not formally confirmed")
        return primary

    def verify_publication(self, artifact: ResearchContextArtifact) -> None:
        manifest = artifact.manifest
        run_id = manifest.get("run_id") if isinstance(manifest, dict) else None
        question = manifest.get("question") if isinstance(manifest, dict) else None
        include = manifest.get("include_trading_reports") if isinstance(manifest, dict) else None
        if type(run_id) is not str or type(question) is not str or type(include) is not bool:
            raise RuntimeError("research context publication identity is invalid")
        _, authority, agent = self._context_paths(run_id)
        self._durability_barrier(authority, agent)
        exact = self._context_artifact(
            authority,
            agent,
            run_id=run_id,
            question=question,
            include_trading_reports=include,
            publication_state=artifact.publication_state,
        )
        if (
            not self._same_publication(exact, artifact)
            or exact.execution_owner_id != artifact.execution_owner_id
            or exact.execution_fence != artifact.execution_fence
        ):
            raise RuntimeError("research context publication changed before database binding")

    def _discard_journal_root(self) -> Path:
        return self.runtime_root / ".research-context-discard"

    def _discard_journal_path(self, run_id: str, context_id: str) -> Path:
        return self._discard_journal_root() / f"{run_id}-{context_id}.json"

    @staticmethod
    def _discard_journal_checksum(value: dict[str, Any]) -> str:
        payload = dict(value)
        payload.pop("journal_checksum", None)
        return _checksum(payload)

    def _discard_journal_payload(
        self,
        artifact: ResearchContextArtifact,
    ) -> dict[str, Any]:
        manifest = artifact.manifest
        run_id = manifest.get("run_id") if isinstance(manifest, dict) else None
        publication = manifest.get("publication") if isinstance(manifest, dict) else None
        if (
            type(run_id) is not str
            or artifact.execution_owner_id is None
            or artifact.execution_fence is None
            or not isinstance(publication, dict)
            or type(publication.get("agent_context_sha256")) is not str
            or artifact.agent_relative_path != f"runs/{run_id}/context/agent-context.json"
        ):
            raise RuntimeError("research context cleanup authority is incomplete")
        _, authority, agent = self._context_paths(run_id)
        tombstone_name = f".context.discard-{artifact.id[:24]}-{artifact.execution_fence}"
        payload: dict[str, Any] = {
            "schema_version": 1,
            "authority": "northstar-research-context-discard-v1",
            "run_id": run_id,
            "context_id": artifact.id,
            "execution_owner_id": artifact.execution_owner_id,
            "execution_fence": artifact.execution_fence,
            "context_checksum": artifact.checksum,
            "manifest": manifest,
            "authority_relative": authority.relative_to(self.runtime_root).as_posix(),
            "agent_relative": agent.relative_to(self.runtime_root).as_posix(),
            "authority_tombstone_relative": (
                authority.with_name(tombstone_name).relative_to(self.runtime_root).as_posix()
            ),
            "agent_tombstone_relative": (
                agent.with_name(tombstone_name).relative_to(self.runtime_root).as_posix()
            ),
            "agent_context_sha256": publication["agent_context_sha256"],
            "authority_moved": False,
            "agent_moved": False,
            "authority_deleted": False,
            "agent_deleted": False,
        }
        payload["journal_checksum"] = self._discard_journal_checksum(payload)
        return payload

    def _validate_discard_journal(self, value: object) -> dict[str, Any]:
        keys = {
            "schema_version",
            "authority",
            "run_id",
            "context_id",
            "execution_owner_id",
            "execution_fence",
            "context_checksum",
            "manifest",
            "authority_relative",
            "agent_relative",
            "authority_tombstone_relative",
            "agent_tombstone_relative",
            "agent_context_sha256",
            "authority_moved",
            "agent_moved",
            "authority_deleted",
            "agent_deleted",
            "journal_checksum",
        }
        if not isinstance(value, dict) or set(value) != keys:
            raise RuntimeError("research context discard journal is invalid")
        run_id = value["run_id"]
        context_id = value["context_id"]
        owner_id = value["execution_owner_id"]
        fence = value["execution_fence"]
        manifest = value["manifest"]
        checksum = value["context_checksum"]
        if (
            value["schema_version"] != 1
            or value["authority"] != "northstar-research-context-discard-v1"
            or type(run_id) is not str
            or type(context_id) is not str
            or type(owner_id) is not str
            or not owner_id
            or type(fence) is not int
            or fence < 1
            or type(checksum) is not str
            or len(checksum) != 64
            or not isinstance(manifest, dict)
            or manifest.get("run_id") != run_id
            or manifest.get("context_checksum") != checksum
            or context_id != f"context-{checksum[:24]}"
            or self._discard_journal_checksum(value) != value["journal_checksum"]
            or any(
                type(value[key]) is not bool for key in keys if key.endswith(("_moved", "_deleted"))
            )
            or value["authority_deleted"]
            and not value["authority_moved"]
            or value["agent_deleted"]
            and not value["agent_moved"]
        ):
            raise RuntimeError("research context discard journal is invalid")
        without_checksum = dict(manifest)
        without_checksum.pop("context_checksum", None)
        if _checksum(without_checksum) != checksum:
            raise RuntimeError("research context discard journal is invalid")
        publication = manifest.get("publication")
        agent_sha = value["agent_context_sha256"]
        if (
            not isinstance(publication, dict)
            or publication.get("agent_context_sha256") != agent_sha
            or type(agent_sha) is not str
            or len(agent_sha) != 64
        ):
            raise RuntimeError("research context discard journal is invalid")
        _, authority, agent = self._context_paths(run_id)
        tombstone_name = f".context.discard-{context_id[:24]}-{fence}"
        expected_paths = {
            "authority_relative": authority.relative_to(self.runtime_root).as_posix(),
            "agent_relative": agent.relative_to(self.runtime_root).as_posix(),
            "authority_tombstone_relative": (
                authority.with_name(tombstone_name).relative_to(self.runtime_root).as_posix()
            ),
            "agent_tombstone_relative": (
                agent.with_name(tombstone_name).relative_to(self.runtime_root).as_posix()
            ),
        }
        if any(value[key] != expected for key, expected in expected_paths.items()):
            raise RuntimeError("research context discard journal paths are invalid")
        return value

    def _load_discard_journal(self, path: Path) -> dict[str, Any]:
        try:
            metadata = os.lstat(path)
            if (
                stat.S_ISLNK(metadata.st_mode)
                or not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
            ):
                raise ValueError
            raw = path.read_bytes()
            value = json.loads(raw)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
            raise RuntimeError("research context discard journal is invalid") from None
        validated = self._validate_discard_journal(value)
        if path != self._discard_journal_path(validated["run_id"], validated["context_id"]):
            raise RuntimeError("research context discard journal path is invalid")
        if raw != (_canonical_json(validated) + "\n").encode():
            raise RuntimeError("research context discard journal is not canonical")
        return validated

    def _persist_discard_journal(self, value: dict[str, Any]) -> Path:
        payload = dict(value)
        payload["journal_checksum"] = self._discard_journal_checksum(payload)
        payload = self._validate_discard_journal(payload)
        value["journal_checksum"] = payload["journal_checksum"]
        root = self._discard_journal_root()
        AutoQuantHarness._ensure_safe_workspace_parent(root)
        path = self._discard_journal_path(payload["run_id"], payload["context_id"])
        if path.exists() or path.is_symlink():
            current = self._load_discard_journal(path)
            if not self._same_discard_identity(current, payload) or any(
                current[key] and not payload[key]
                for key in (
                    "authority_moved",
                    "agent_moved",
                    "authority_deleted",
                    "agent_deleted",
                )
            ):
                raise RuntimeError("research context discard journal update is invalid")
        temporary = root / f".{path.name}.creating"
        if temporary.exists() or temporary.is_symlink():
            raise RuntimeError("research context discard journal update is ambiguous")
        encoded = (_canonical_json(payload) + "\n").encode()
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            written = 0
            while written < len(encoded):
                written += os.write(descriptor, encoded[written:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        AutoQuantHarness._fsync_directory(root)
        try:
            os.replace(temporary, path)
            AutoQuantHarness._fsync_directory(root)
        finally:
            if temporary.exists() and not temporary.is_symlink():
                temporary.unlink()
                AutoQuantHarness._fsync_directory(root)
        return path

    @staticmethod
    def _same_discard_identity(left: dict[str, Any], right: dict[str, Any]) -> bool:
        state_keys = {
            "authority_moved",
            "agent_moved",
            "authority_deleted",
            "agent_deleted",
            "journal_checksum",
        }
        return {key: value for key, value in left.items() if key not in state_keys} == {
            key: value for key, value in right.items() if key not in state_keys
        }

    def _recover_discard_journal_temporaries(self, root: Path) -> None:
        for temporary in sorted(root.glob(".*.json.creating")):
            self._discard_journal_target_for_temporary(root, temporary)
            temporary.unlink()
            AutoQuantHarness._fsync_directory(root)

    def _discard_journal_target_for_temporary(self, root: Path, temporary: Path) -> Path:
        prefix = "."
        suffix = ".json.creating"
        if temporary.parent != root or not temporary.name.startswith(prefix):
            raise RuntimeError("research context discard journal member is invalid")
        identity = temporary.name[len(prefix) : -len(suffix)]
        try:
            run_id, checksum_prefix = identity.rsplit("-context-", 1)
            self._validate_run_id(run_id)
        except (ValueError, AttributeError):
            raise RuntimeError("research context discard journal member is invalid") from None
        if len(checksum_prefix) != 24 or any(
            character not in "0123456789abcdef" for character in checksum_prefix
        ):
            raise RuntimeError("research context discard journal member is invalid")
        target = self._discard_journal_path(run_id, f"context-{checksum_prefix}")
        if target.parent != root or temporary.name != f".{target.name}.creating":
            raise RuntimeError("research context discard journal member is invalid")
        return target

    def _journal_path(self, relative: str) -> Path:
        path = Path(relative)
        if (
            path.is_absolute()
            or not path.parts
            or any(part in {"", ".", ".."} for part in path.parts)
        ):
            raise RuntimeError("research context discard journal path is invalid")
        return self.runtime_root.joinpath(*path.parts)

    @staticmethod
    def _expected_discard_members(
        journal: dict[str, Any],
        kind: str,
    ) -> tuple[dict[str, str], set[str]]:
        if kind == "agent":
            files = {"agent-context.json": journal["agent_context_sha256"]}
        else:
            manifest = journal["manifest"]
            records = manifest.get("files")
            if not isinstance(records, list):
                raise RuntimeError("research context discard journal manifest is invalid")
            files = {
                "manifest.json": hashlib.sha256(
                    (_canonical_json(manifest) + "\n").encode()
                ).hexdigest()
            }
            for item in records:
                if (
                    not isinstance(item, dict)
                    or set(item) != {"path", "rows", "bytes", "sha256"}
                    or type(item["path"]) is not str
                    or type(item["sha256"]) is not str
                ):
                    raise RuntimeError("research context discard journal manifest is invalid")
                files[item["path"]] = item["sha256"]
        directories = {
            Path(relative).parent.as_posix()
            for relative in files
            if Path(relative).parent.as_posix() != "."
        }
        directories |= {
            parent.as_posix()
            for relative in tuple(directories)
            for parent in Path(relative).parents
            if parent.as_posix() != "."
        }
        return files, directories

    def _validate_discard_tree(
        self,
        root: Path,
        journal: dict[str, Any],
        kind: str,
        *,
        allow_partial: bool,
    ) -> None:
        try:
            root_metadata = os.lstat(root)
        except OSError:
            raise RuntimeError("research context discard tree is missing") from None
        if stat.S_ISLNK(root_metadata.st_mode) or not stat.S_ISDIR(root_metadata.st_mode):
            raise RuntimeError("research context discard tree is invalid")
        expected_files, expected_directories = self._expected_discard_members(journal, kind)
        actual_files: set[str] = set()
        actual_directories: set[str] = set()
        for path in sorted(root.rglob("*")):
            metadata = os.lstat(path)
            relative = path.relative_to(root).as_posix()
            if stat.S_ISLNK(metadata.st_mode):
                raise RuntimeError("research context discard tree contains a symlink")
            if stat.S_ISREG(metadata.st_mode):
                if (
                    metadata.st_nlink != 1
                    or relative not in expected_files
                    or _file_checksum(path) != expected_files[relative]
                ):
                    raise RuntimeError("research context discard tree contains an unknown file")
                actual_files.add(relative)
            elif stat.S_ISDIR(metadata.st_mode):
                if relative not in expected_directories:
                    raise RuntimeError(
                        "research context discard tree contains an unknown directory"
                    )
                actual_directories.add(relative)
            else:
                raise RuntimeError("research context discard tree contains a special file")
        if not allow_partial and (
            actual_files != set(expected_files) or actual_directories != expected_directories
        ):
            raise RuntimeError("research context discard tree members are invalid")

    def _journal_binding_state(
        self,
        session: Session,
        journal: dict[str, Any],
    ) -> str:
        run = session.get(QuantResearchRunORM, journal["run_id"])
        stored = session.get(ResearchContextSnapshotORM, journal["context_id"])
        if (
            run is not None
            and stored is not None
            and run.context_id == journal["context_id"]
            and stored.run_id == journal["run_id"]
            and stored.checksum == journal["context_checksum"]
            and stored.relative_path == journal["authority_relative"] + "/manifest.json"
            and stored.manifest_json == journal["manifest"]
        ):
            return "bound"
        if (
            run is not None
            and stored is None
            and run.context_id is None
            and run.execution_fence == journal["execution_fence"]
            and run.execution_owner_id in {None, journal["execution_owner_id"]}
        ):
            return "unbound"
        return "conflict"

    def _with_discard_database_lock(self, journal: dict[str, Any], operation) -> None:  # type: ignore[no-untyped-def]
        assert self.database is not None
        with self.database.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                operation(self._journal_binding_state(session, journal))
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def _move_discard_tree(
        self,
        source: Path,
        tombstone: Path,
        journal: dict[str, Any],
        kind: str,
    ) -> None:
        self._validate_discard_tree(source, journal, kind, allow_partial=False)
        if tombstone.exists() or tombstone.is_symlink():
            raise RuntimeError("research context discard tombstone conflict")
        os.replace(source, tombstone)
        AutoQuantHarness._fsync_directory(source.parent)

    def _delete_discard_tree(
        self,
        tombstone: Path,
        journal: dict[str, Any],
        kind: str,
    ) -> None:
        self._validate_discard_tree(tombstone, journal, kind, allow_partial=True)
        shutil.rmtree(tombstone)
        AutoQuantHarness._fsync_directory(tombstone.parent)

    def _remove_discard_journal(self, journal: dict[str, Any]) -> None:
        path = self._discard_journal_path(journal["run_id"], journal["context_id"])
        if path.exists() or path.is_symlink():
            exact = self._load_discard_journal(path)
            if exact != journal:
                raise RuntimeError("research context discard journal changed")
            path.unlink()
            AutoQuantHarness._fsync_directory(path.parent)

    def _restore_bound_discard(self, journal: dict[str, Any]) -> None:
        for kind in ("authority", "agent"):
            source = self._journal_path(journal[f"{kind}_relative"])
            tombstone = self._journal_path(journal[f"{kind}_tombstone_relative"])
            source_exists = source.exists() or source.is_symlink()
            tombstone_exists = tombstone.exists() or tombstone.is_symlink()
            if source_exists and not tombstone_exists:
                self._validate_discard_tree(source, journal, kind, allow_partial=False)
                continue
            if tombstone_exists and not source_exists:
                self._validate_discard_tree(tombstone, journal, kind, allow_partial=False)
                os.replace(tombstone, source)
                AutoQuantHarness._fsync_directory(source.parent)
                continue
            raise RuntimeError("bound research context discard state is inconsistent")
        self._remove_discard_journal(journal)

    def _move_discard_publication(self, journal: dict[str, Any]) -> dict[str, Any]:
        updated = dict(journal)
        for kind in ("authority", "agent"):
            source = self._journal_path(updated[f"{kind}_relative"])
            tombstone = self._journal_path(updated[f"{kind}_tombstone_relative"])
            source_exists = source.exists() or source.is_symlink()
            tombstone_exists = tombstone.exists() or tombstone.is_symlink()
            if source_exists and tombstone_exists:
                raise RuntimeError("research context discard move is ambiguous")
            if source_exists:
                self._move_discard_tree(source, tombstone, updated, kind)
            elif tombstone_exists:
                self._validate_discard_tree(tombstone, updated, kind, allow_partial=False)
            elif updated[f"{kind}_moved"]:
                updated[f"{kind}_deleted"] = True
            else:
                raise RuntimeError("research context discard source is missing")
            updated[f"{kind}_moved"] = True
            self._persist_discard_journal(updated)
        return updated

    def _delete_discard_publication(self, journal: dict[str, Any]) -> dict[str, Any]:
        updated = dict(journal)
        for kind in ("authority", "agent"):
            source = self._journal_path(updated[f"{kind}_relative"])
            tombstone = self._journal_path(updated[f"{kind}_tombstone_relative"])
            if source.exists() or source.is_symlink():
                raise RuntimeError("research context discard canonical tree reappeared")
            if tombstone.exists() or tombstone.is_symlink():
                self._delete_discard_tree(tombstone, updated, kind)
            elif not updated[f"{kind}_moved"]:
                raise RuntimeError("research context discard tombstone is missing")
            updated[f"{kind}_deleted"] = True
            self._persist_discard_journal(updated)
        return updated

    def _execute_discard_journal(self, journal: dict[str, Any]) -> None:
        journal = self._validate_discard_journal(journal)

        def move_or_restore(state: str) -> None:
            nonlocal journal
            if state == "bound":
                self._restore_bound_discard(journal)
                return
            if state != "unbound":
                raise RuntimeError("research context discard database authority conflicts")
            journal = self._move_discard_publication(journal)

        self._with_discard_database_lock(journal, move_or_restore)
        path = self._discard_journal_path(journal["run_id"], journal["context_id"])
        if not path.exists() and not path.is_symlink():
            return
        journal = self._load_discard_journal(path)

        def delete_or_restore(state: str) -> None:
            nonlocal journal
            if state == "bound":
                self._restore_bound_discard(journal)
                return
            if state != "unbound":
                raise RuntimeError("research context discard database authority conflicts")
            journal = self._delete_discard_publication(journal)
            self._remove_discard_journal(journal)

        self._with_discard_database_lock(journal, delete_or_restore)

    def _replay_discard_journals(self) -> None:
        root = self._discard_journal_root()
        if not root.exists() and not root.is_symlink():
            return
        metadata = os.lstat(root)
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise RuntimeError("research context discard journal root is invalid")
        for member in root.iterdir():
            member_metadata = os.lstat(member)
            regular_journal = member.name.endswith(".json") and not member.name.startswith(".")
            creating_journal = member.name.startswith(".") and member.name.endswith(
                ".json.creating"
            )
            if (
                stat.S_ISLNK(member_metadata.st_mode)
                or not stat.S_ISREG(member_metadata.st_mode)
                or member_metadata.st_nlink != 1
                or not (regular_journal or creating_journal)
            ):
                raise RuntimeError("research context discard journal member is invalid")
            if creating_journal:
                self._discard_journal_target_for_temporary(root, member)
        self._recover_discard_journal_temporaries(root)
        AutoQuantHarness._fsync_directory(root)
        journals = [self._load_discard_journal(path) for path in sorted(root.glob("*.json"))]
        for journal in journals:
            self._execute_discard_journal(journal)

    def discard(self, artifact: ResearchContextArtifact) -> None:
        manifest = artifact.manifest
        run_id = manifest.get("run_id") if isinstance(manifest, dict) else None
        question = manifest.get("question") if isinstance(manifest, dict) else None
        include = manifest.get("include_trading_reports") if isinstance(manifest, dict) else None
        if type(run_id) is not str or type(question) is not str or type(include) is not bool:
            raise RuntimeError("research context publication identity is invalid")
        _, authority, agent = self._context_paths(run_id)
        self._durability_barrier(authority, agent)
        exact = self._context_artifact(
            authority,
            agent,
            run_id=run_id,
            question=question,
            include_trading_reports=include,
            publication_state=artifact.publication_state,
        )
        if not self._same_publication(exact, artifact):
            raise RuntimeError("research context publication changed before cleanup")
        if self.database is None:
            raise RuntimeError("research context cleanup requires database authority")
        state = self._database_binding_state(artifact)
        if state == "bound":
            return
        if state != "unbound":
            raise RuntimeError("research context cleanup is not provably unbound")
        journal = self._discard_journal_payload(artifact)
        journal_path = self._discard_journal_path(run_id, artifact.id)
        if journal_path.exists() or journal_path.is_symlink():
            existing = self._load_discard_journal(journal_path)
            if not self._same_discard_identity(existing, journal):
                raise RuntimeError("research context discard journal authority conflicts")
            journal = existing
        else:
            self._persist_discard_journal(journal)
        self._execute_discard_journal(journal)

    @staticmethod
    def _tradeable_asset_frame(frame: pd.DataFrame) -> pd.DataFrame:
        required = {"session", "open", "high", "low", "close", "adjusted_close", "volume"}
        if not required <= set(frame.columns):
            raise ValueError("LIVE bars are missing required source OHLCV fields")
        ordered = frame.sort_values("session", kind="stable").copy()
        output = pd.DataFrame(
            {
                "date": ordered["session"].astype(str),
                "open": ordered["open"],
                "high": ordered["high"],
                "low": ordered["low"],
                "close": ordered["close"],
                "adjusted_close": ordered["adjusted_close"],
                "volume": ordered["volume"],
            }
        )
        numeric = output[["open", "high", "low", "close", "adjusted_close", "volume"]]
        if (
            not numeric.map(lambda value: math.isfinite(float(value))).all().all()
            or (numeric[["open", "high", "low", "close", "adjusted_close"]] <= 0).any().any()
            or (numeric["volume"] < 0).any()
        ):
            raise ValueError("LIVE tradeable OHLCV contains invalid values")
        if output["date"].duplicated().any():
            raise ValueError("LIVE tradeable OHLCV contains duplicate sessions")
        return output

    @staticmethod
    def _optional_cik_series(values: pd.Series) -> pd.Series:
        numeric = pd.to_numeric(values, errors="coerce")
        invalid = values.notna() & (numeric.isna() | numeric.le(0) | numeric.mod(1).ne(0))
        invalid |= values.map(lambda value: isinstance(value, bool))
        if invalid.any():
            raise ValueError("LIVE snapshot CIK identity must be a positive integer or null")
        return pd.Series(pd.array(numeric, dtype="Int64"), index=values.index, name="cik")

    @classmethod
    def _security_identity_frame(cls, frame: pd.DataFrame) -> pd.DataFrame:
        if not {"session", "ticker", "cik"} <= set(frame):
            raise ValueError("LIVE snapshot bars require point-in-time CIK identity")
        ordered = frame.loc[:, ["session", "ticker", "cik"]].copy()
        ordered["ticker"] = ordered["ticker"].astype(str).str.strip().str.upper()
        ordered["cik"] = cls._optional_cik_series(ordered["cik"])
        ordered = ordered.sort_values(["session", "ticker"], kind="stable", ignore_index=True)
        if (
            ordered.empty
            or ordered["ticker"].eq("").any()
            or ordered.duplicated(["session", "ticker"]).any()
        ):
            raise ValueError("LIVE snapshot point-in-time CIK keys are invalid")
        return ordered.rename(columns={"session": "date"})

    @staticmethod
    def _benchmark_close_frame(frame: pd.DataFrame) -> pd.DataFrame:
        ordered = frame.sort_values("session", kind="stable").copy()
        close = pd.to_numeric(ordered["value"], errors="coerce")
        output = pd.DataFrame(
            {
                "date": ordered["session"].astype(str),
                "close": close,
            }
        )
        if output.empty or not close.map(math.isfinite).all() or close.le(0).any():
            raise ValueError("LIVE research benchmark SPY contains invalid values")
        if output["date"].duplicated().any():
            raise ValueError("LIVE research benchmark SPY contains duplicate sessions")
        return output


Runner = Callable[..., subprocess.CompletedProcess[str]]


class AutoQuantHarness:
    def __init__(
        self,
        project_root: Path,
        runtime_root: Path,
        *,
        python_executable: Path | None = None,
        runner: Runner = subprocess.run,
        child_environment: Callable[[], dict[str, str]] | None = None,
        trial_ledger: AgentTrialLedger | None = None,
        database_path: Path | None = None,
        desktop_agent_launcher: DesktopAgentLauncher | None = None,
        researcher_command: tuple[str, ...] | None = None,
    ) -> None:
        self.project_root = project_root.resolve()
        self.runtime_root = runtime_root.resolve()
        self.vendor_root = self.project_root / "third_party" / "autoquant-v2"
        # Keep the virtual-environment launcher path. Resolving this symlink would
        # execute the base interpreter without the project's installed packages.
        self.python_executable = (python_executable or Path(sys.executable)).absolute()
        self.runner = runner
        self.child_environment = child_environment or (lambda: {})
        self.trial_ledger = trial_ledger
        self.database_path = None if database_path is None else database_path.absolute()
        self.desktop_agent_launcher = desktop_agent_launcher
        self.researcher_command = researcher_command
        if (trial_ledger is None) != (database_path is None):
            raise ValueError("AutoQuant durable trial dependencies must be configured together")
        self.researcher_script = (
            self.project_root / "backend" / "scripts" / "autoquant_model_researcher.py"
        )

    def run(
        self,
        context: ResearchContextArtifact,
        *,
        question: str,
        max_rounds: int,
        run_id: str,
    ) -> HarnessResult:
        if self.desktop_agent_launcher is not None:
            if self.database_path is None:
                raise RuntimeError("AutoQuant durable database is unavailable")
            authority_root = (self.runtime_root / context.relative_path).parent
            request_root = authority_root.parent / "agent-requests" / run_id
            request_root.mkdir(parents=True, exist_ok=True)
            request_path = request_root / "request.json"
            result_path = request_root / "result.json"
            request_path.write_text(
                _canonical_json(
                    {
                        "project_root": str(self.project_root),
                        "runtime_root": str(self.runtime_root),
                        "database_path": str(self.database_path),
                        "context": asdict(context),
                        "question": question,
                        "max_rounds": max_rounds,
                        "run_id": run_id,
                    }
                ),
                encoding="utf-8",
            )
            self.desktop_agent_launcher.submit(
                AgentRequest(
                    request_id=run_id,
                    operation="autoquant_campaign",
                    artifact_request_path=request_path,
                    result_path=result_path,
                )
            )
            try:
                value = json.loads(result_path.read_text(encoding="utf-8"))
                return HarnessResult(
                    campaign_id=str(value["campaign_id"]),
                    status=str(value["status"]),
                    reason=str(value["reason"]),
                    rounds_completed=int(value["rounds_completed"]),
                    verdicts={str(key): int(count) for key, count in value["verdicts"].items()},
                    report=dict(value["report"]),
                    trials=tuple(value["trials"]),
                )
            except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                raise RuntimeError("AutoQuant Agent result is invalid") from error
        if not (self.vendor_root / "autoquant").is_dir():
            raise RuntimeError("AutoQuant pinned source is unavailable")
        authority_root = (self.runtime_root / context.relative_path).parent
        agent_relative_path = getattr(context, "agent_relative_path", None) or context.relative_path
        agent_root = (self.runtime_root / agent_relative_path).parent
        request_path = authority_root / "research-request.json"
        dataset_path = authority_root / "dataset-package.json"
        if not request_path.is_file() or not dataset_path.is_file():
            raise RuntimeError("AutoQuant context package is incomplete")
        round_offset = 0
        if self.trial_ledger is not None:
            self._recover_continuation_results(
                authority_root,
                run_id=run_id,
                context_id=context.id,
            )
            states = self.trial_ledger.trial_states(run_id, context.id)
            round_offset = sum(item.completion is not None for item in states)
        else:
            states = ()
        if round_offset > max_rounds:
            raise RuntimeError("durable Agent round cursor exceeds the fixed budget")
        if round_offset == max_rounds:
            return self._replayed_result(states, max_rounds=max_rounds)
        execution_owner_id = getattr(context, "execution_owner_id", None)
        execution_fence = getattr(context, "execution_fence", None)
        workspace_relative = (
            "autoquant-workspace"
            if round_offset == 0
            else f"autoquant-workspace/continuations/round-{round_offset + 1:04d}"
        )
        if self.trial_ledger is None:
            boundary = None
            workspace = authority_root.parent / workspace_relative
        else:
            boundary = self.trial_ledger.prepare_continuation(
                run_id,
                context.id,
                round_offset,
                workspace_relative,
            )
            workspace = authority_root.parent / boundary.workspace_relative
            self._write_continuation_cache(authority_root, boundary, session=None)
        staging_workspace = (
            workspace.with_name(f".{workspace.name}.staging")
            if boundary is None
            else authority_root.parent / boundary.staging_relative
        )
        self._ensure_workspace(
            workspace,
            staging_workspace=staging_workspace,
            request_path=request_path,
            dataset_path=dataset_path,
            boundary=boundary,
        )
        session_id = self._resume_or_start_session(workspace, boundary=boundary)
        agent_command = shlex.join(
            [
                *(
                    self.researcher_command
                    or (str(self.python_executable), str(self.researcher_script))
                ),
                "--context-root",
                str(agent_root),
            ]
            + (
                [
                    "--database-path",
                    str(self.database_path),
                    "--run-id",
                    run_id,
                    "--context-id",
                    context.id,
                    "--round-offset",
                    str(round_offset),
                    "--quant-research-root",
                    str(self.runtime_root),
                    "--snapshot-root",
                    str(self.runtime_root.parent / "snapshots"),
                    *(
                        [
                            "--execution-owner-id",
                            str(execution_owner_id),
                            "--execution-fence",
                            str(execution_fence),
                        ]
                        if execution_owner_id is not None and execution_fence is not None
                        else []
                    ),
                ]
                if self.database_path is not None
                else []
            )
        )
        if boundary is not None:
            assert self.trial_ledger is not None
            session_boundary = self.trial_ledger.bind_continuation_session(boundary.id, session_id)
            self._write_continuation_cache(
                authority_root,
                boundary,
                session=session_boundary,
            )
        else:
            self._write_continuation_boundary(
                authority_root,
                workspace=workspace,
                run_id=run_id,
                context_id=context.id,
                session_id=session_id,
                round_offset=round_offset,
            )
        campaign_payload = self._run_cli(
            "research",
            "run",
            str(workspace),
            "--project",
            "northstar",
            "--session",
            session_id,
            "--agent-command",
            agent_command,
            "--max-turns",
            str(max_rounds - round_offset),
            "--max-wall-seconds",
            "1800",
            "--turn-timeout-seconds",
            "240",
            timeout=1900,
        )
        data = campaign_payload.get("data")
        result = data.get("result") if isinstance(data, dict) else None
        parsed = self._parse_campaign_result(result, max_rounds=max_rounds - round_offset)
        if self.trial_ledger is not None:
            self._complete_durable_trials(
                workspace,
                run_id=run_id,
                context_id=context.id,
                session_id=session_id,
                campaign_id=parsed["id"],
                turns_completed=parsed["turnsCompleted"],
                round_offset=round_offset,
            )
        trials = self._read_trials(
            workspace,
            session_id=session_id,
            campaign_id=parsed["id"],
            experiment_ids=parsed["experiments"],
            run_id=run_id,
            context_id=context.id,
            trial_ledger=self.trial_ledger,
            round_offset=round_offset,
        )
        prior_trials = self._durable_trials(states)
        trials = [*prior_trials, *trials]
        verdicts = {
            verdict: sum(item.get("verdict") == verdict for item in trials)
            for verdict in ("KEEP", "REVERT", "CRASH")
        }
        completed_rounds = round_offset + parsed["turnsCompleted"]
        keeps = verdicts["KEEP"]
        conclusion = (
            f"AutoQuant completed {completed_rounds} bounded rounds. "
            f"The fixed Judge kept {keeps} candidate(s), reverted "
            f"{verdicts['REVERT']}, and recorded "
            f"{verdicts['CRASH']} crash(es). Stop reason: {parsed['reason']}"
        )
        return HarnessResult(
            campaign_id=parsed["id"],
            status=parsed["status"],
            reason=parsed["reason"],
            rounds_completed=completed_rounds,
            verdicts=verdicts,
            report={"conclusion": conclusion, "shadow_strategy_id": None},
            trials=tuple(trials),
        )

    @staticmethod
    def _validated_json_file(path: Path) -> dict[str, Any]:
        try:
            metadata = os.lstat(path)
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
                raise ValueError
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
            raise RuntimeError("AutoQuant workspace cache is incomplete") from None
        if not isinstance(value, dict):
            raise RuntimeError("AutoQuant workspace cache is incomplete")
        return value

    def _ensure_workspace(
        self,
        workspace: Path,
        *,
        staging_workspace: Path,
        request_path: Path,
        dataset_path: Path,
        boundary: object | None,
    ) -> None:
        if workspace.exists() or workspace.is_symlink():
            identity = self._validate_complete_workspace(workspace)
            self._fsync_tree(workspace)
            self._fsync_directory(workspace.parent)
            if boundary is not None:
                assert self.trial_ledger is not None
                self.trial_ledger.publish_continuation_workspace(boundary.id, identity)
            return
        self._ensure_safe_workspace_parent(workspace.parent)
        if staging_workspace.exists() or staging_workspace.is_symlink():
            self._remove_owned_staging(staging_workspace)
        self._run_cli("workspace", "init", str(staging_workspace))
        self._run_cli(
            "project",
            "intake",
            str(staging_workspace),
            "northstar",
            "--request",
            str(request_path),
            "--dataset",
            str(dataset_path),
            "--template",
            "ohlcv-factor-lab",
        )
        identity = self._validate_complete_workspace(staging_workspace)
        self._fsync_tree(staging_workspace)
        if workspace.exists() or workspace.is_symlink():
            raise RuntimeError("AutoQuant canonical workspace publication conflict")
        os.replace(staging_workspace, workspace)
        self._fsync_directory(workspace.parent)
        if boundary is not None:
            assert self.trial_ledger is not None
            self.trial_ledger.publish_continuation_workspace(boundary.id, identity)

    @staticmethod
    def _ensure_safe_workspace_parent(parent: Path) -> None:
        missing: list[Path] = []
        cursor = parent
        while not cursor.exists() and not cursor.is_symlink():
            missing.append(cursor)
            cursor = cursor.parent
        metadata = os.lstat(cursor)
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise RuntimeError("AutoQuant workspace parent is invalid")
        for directory in reversed(missing):
            os.mkdir(directory)
            metadata = os.lstat(directory)
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise RuntimeError("AutoQuant workspace parent is invalid")
            AutoQuantHarness._fsync_directory(directory.parent)

    @staticmethod
    def _validate_owned_tree(root: Path) -> None:
        try:
            root_metadata = os.lstat(root)
        except OSError:
            raise RuntimeError("AutoQuant owned staging is invalid") from None
        if stat.S_ISLNK(root_metadata.st_mode) or not stat.S_ISDIR(root_metadata.st_mode):
            raise RuntimeError("AutoQuant owned staging is invalid")
        for path in sorted(root.rglob("*")):
            metadata = os.lstat(path)
            if stat.S_ISLNK(metadata.st_mode):
                raise RuntimeError("AutoQuant owned staging contains a symlink")
            if stat.S_ISREG(metadata.st_mode):
                if metadata.st_nlink != 1:
                    raise RuntimeError("AutoQuant owned staging contains a hardlink")
            elif not stat.S_ISDIR(metadata.st_mode):
                raise RuntimeError("AutoQuant owned staging contains a special file")

    @classmethod
    def _remove_owned_staging(cls, root: Path) -> None:
        cls._validate_owned_tree(root)
        shutil.rmtree(root)

    @classmethod
    def _validate_complete_workspace(cls, workspace: Path) -> str:
        cls._validate_owned_tree(workspace)
        manifest = cls._validated_json_file(workspace / "autoquant-workspace.json")
        schema_version = manifest.get("schemaVersion", manifest.get("schema_version"))
        projects_directory = manifest.get("projectsDirectory", manifest.get("projects_directory"))
        projects = workspace / "projects"
        if schema_version != 1 or projects_directory not in {None, "projects"}:
            raise RuntimeError("AutoQuant workspace cache is invalid")
        projects_metadata = os.lstat(projects)
        if stat.S_ISLNK(projects_metadata.st_mode) or not stat.S_ISDIR(projects_metadata.st_mode):
            raise RuntimeError("AutoQuant workspace cache is invalid")
        project = projects / "northstar"
        project_metadata = os.lstat(project)
        if stat.S_ISLNK(project_metadata.st_mode) or not stat.S_ISDIR(project_metadata.st_mode):
            raise RuntimeError("AutoQuant project cache is invalid")
        project_manifest = cls._validated_json_file(project / "autoquant.json")
        intake = cls._validated_json_file(project / "intake.json")
        study = cls._validated_json_file(
            project / "studies" / "ohlcv-factor-quality" / "study.json"
        )
        project_schema = project_manifest.get(
            "schemaVersion", project_manifest.get("schema_version")
        )
        intake_schema = intake.get("schemaVersion", intake.get("schema_version"))
        if project_schema != 1 or project_manifest.get("id") != "northstar" or intake_schema != 1:
            raise RuntimeError("AutoQuant project cache is invalid")
        judge = study.get("judge")
        if (
            study.get("schema_version") != 1
            or study.get("id") != "ohlcv-factor-quality"
            or not isinstance(judge, dict)
            or judge.get("kind") != "python"
            or judge.get("entrypoint") != "judges/ohlcv_factor.py"
            or judge.get("timeout_seconds") != 180
        ):
            raise RuntimeError("AutoQuant fixed Judge authority is invalid")
        identity = {
            "workspace_manifest": _file_checksum(workspace / "autoquant-workspace.json"),
            "project_manifest": _file_checksum(project / "autoquant.json"),
            "intake_manifest": _file_checksum(project / "intake.json"),
            "factor_study_manifest": _file_checksum(
                project / "studies" / "ohlcv-factor-quality" / "study.json"
            ),
        }
        return _checksum(identity)

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @classmethod
    def _fsync_tree(cls, root: Path) -> None:
        cls._validate_owned_tree(root)
        directories = [root]
        for path in sorted(root.rglob("*")):
            if path.is_dir():
                directories.append(path)
            else:
                descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        for directory in reversed(directories):
            cls._fsync_directory(directory)

    def _resume_or_start_session(self, workspace: Path, *, boundary: object | None) -> str:
        project = workspace / "projects" / "northstar"
        if boundary is not None:
            assert self.trial_ledger is not None
            stored = self.trial_ledger.continuation_session(boundary.id)  # type: ignore[attr-defined]
            if stored is not None:
                self._require_session(project, stored.session_id)
                return stored.session_id
        sessions_root = project / "sessions"
        completed_sessions = []
        if sessions_root.is_dir():
            completed_sessions = sorted(
                item.name
                for item in sessions_root.iterdir()
                if item.is_dir() and not item.is_symlink() and item.name.startswith("session-")
            )
        if len(completed_sessions) > 1:
            raise RuntimeError("AutoQuant continuation has ambiguous sessions")
        if completed_sessions:
            session_id = completed_sessions[0]
            self._require_session(project, session_id)
            return session_id
        session_payload = self._run_cli(
            "session",
            "start",
            str(workspace),
            "--project",
            "northstar",
            "--study",
            "ohlcv-factor-quality",
        )
        session_data = session_payload.get("data")
        session = session_data.get("session") if isinstance(session_data, dict) else None
        session_id = session.get("id") if isinstance(session, dict) else None
        if type(session_id) is not str or not session_id.startswith("session-"):
            raise RuntimeError("AutoQuant did not return a valid session")
        return session_id

    def _require_session(self, project: Path, session_id: str) -> None:
        value = self._validated_json_file(project / "sessions" / session_id / "session.json")
        if value.get("schemaVersion") != 1 or value.get("id") != session_id:
            raise RuntimeError("AutoQuant session cache is invalid")

    def _run_cli(self, *arguments: str, timeout: int = 300) -> dict[str, Any]:
        command = [
            str(self.python_executable),
            "-m",
            "autoquant.cli",
            *arguments,
            "--json",
        ]
        environment = {
            key: value
            for key, value in self.child_environment().items()
            if type(key) is str and type(value) is str
        }
        environment.update(
            {
                "PYTHONPATH": str(self.vendor_root),
                "PYTHONNOUSERSITE": "1",
                "PYTHONUTF8": "1",
            }
        )
        process = self.runner(
            command,
            cwd=str(self.project_root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            shell=False,
            env=environment,
        )
        if process.returncode != 0:
            raise RuntimeError("AutoQuant command failed at a safe boundary")
        if len(process.stdout.encode()) > MAX_CLI_BYTES:
            raise RuntimeError("AutoQuant command output exceeded the safe bound")
        try:
            payload = json.loads(process.stdout)
        except json.JSONDecodeError:
            raise RuntimeError("AutoQuant command returned invalid JSON") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            raise RuntimeError("AutoQuant command returned an invalid envelope")
        return payload

    @staticmethod
    def _parse_campaign_result(value: object, *, max_rounds: int) -> dict[str, Any]:
        required = {
            "id",
            "status",
            "reason",
            "turnsCompleted",
            "experiments",
            "verdicts",
        }
        if not isinstance(value, dict) or not required <= set(value):
            raise RuntimeError("AutoQuant campaign result is incomplete")
        campaign_id = value["id"]
        status = value["status"]
        reason = value["reason"]
        turns = value["turnsCompleted"]
        experiments = value["experiments"]
        verdicts = value["verdicts"]
        valid = (
            type(campaign_id) is str
            and campaign_id.startswith("campaign-")
            and status in {"stopped", "budget_exhausted", "failed"}
            and type(reason) is str
            and 0 < len(reason) <= 1000
            and type(turns) is int
            and 0 <= turns <= max_rounds
            and isinstance(experiments, list)
            and all(type(item) is str and item.startswith("exp-") for item in experiments)
            and isinstance(verdicts, dict)
            and set(verdicts) == {"KEEP", "REVERT", "CRASH"}
            and all(type(item) is int and item >= 0 for item in verdicts.values())
            and sum(verdicts.values()) == len(experiments)
        )
        if not valid:
            raise RuntimeError("AutoQuant campaign result failed validation")
        return {
            "id": campaign_id,
            "status": status,
            "reason": reason,
            "turnsCompleted": turns,
            "experiments": experiments,
            "verdicts": verdicts,
        }

    @staticmethod
    def _read_trials(
        workspace: Path,
        *,
        session_id: str,
        campaign_id: str,
        experiment_ids: list[str],
        run_id: str,
        context_id: str,
        trial_ledger: AgentTrialLedger | None,
        round_offset: int = 0,
    ) -> list[dict[str, Any]]:
        campaign_root = (
            workspace
            / "projects"
            / "northstar"
            / "sessions"
            / session_id
            / "campaigns"
            / campaign_id
            / "turns"
        )
        trials: list[dict[str, Any]] = []
        for index, experiment_id in enumerate(experiment_ids, start=1):
            absolute_round = round_offset + index
            turn_root = campaign_root / f"turn-{index:04d}"
            try:
                response = json.loads((turn_root / "response.json").read_text())
                result = json.loads((turn_root / "result.json").read_text())
            except (OSError, json.JSONDecodeError):
                raise RuntimeError("AutoQuant trial evidence is unreadable") from None
            if (
                not isinstance(response, dict)
                or response.get("action") != "propose"
                or type(response.get("hypothesis")) is not str
                or not isinstance(result, dict)
                or result.get("experimentId") != experiment_id
                or result.get("verdict") not in {"KEEP", "REVERT", "CRASH"}
            ):
                raise RuntimeError("AutoQuant trial evidence failed validation")
            if trial_ledger is None:
                trials.append(
                    {
                        "round": absolute_round,
                        "hypothesis": response["hypothesis"],
                        "verdict": result["verdict"],
                        "experiment_id": experiment_id,
                    }
                )
            else:
                reservation = trial_ledger.reservation_for(run_id, context_id, absolute_round)
                proposal = trial_ledger.proposal(reservation.id)
                expected_response = {
                    "schema_version": 1,
                    "action": "propose",
                    "strategy": proposal.proposal_checksum,
                    "hypothesis": proposal.proposal.conclusion,
                    "expected_effect": ("Evaluate the validated AST on development-only evidence."),
                }
                if response != expected_response:
                    raise RuntimeError(
                        "AutoQuant trial response changed its durable proposal authority"
                    )
                completion = trial_ledger.completion(reservation.id)
                if completion.verdict != result["verdict"]:
                    raise RuntimeError("AutoQuant trial ledger verdict changed")
                trials.append(
                    {
                        "round": absolute_round,
                        "verdict": completion.verdict,
                        "experiment_id": experiment_id,
                        "attempt_id": reservation.id,
                        "proposal": proposal.proposal.to_json(),
                    }
                )
        return trials

    def _complete_durable_trials(
        self,
        workspace: Path,
        *,
        run_id: str,
        context_id: str,
        session_id: str,
        campaign_id: str,
        turns_completed: int,
        round_offset: int = 0,
    ) -> None:
        assert self.trial_ledger is not None
        turns_root = (
            workspace
            / "projects"
            / "northstar"
            / "sessions"
            / session_id
            / "campaigns"
            / campaign_id
            / "turns"
        )
        for relative_sequence in range(1, turns_completed + 1):
            sequence = round_offset + relative_sequence
            reservation = self.trial_ledger.reservation_for(run_id, context_id, sequence)
            try:
                self.trial_ledger.completion(reservation.id)
                continue
            except KeyError:
                pass
            try:
                result = json.loads(
                    (turns_root / f"turn-{relative_sequence:04d}" / "result.json").read_text()
                )
            except (OSError, json.JSONDecodeError):
                self.trial_ledger.fail(reservation.id, code="agent_runtime_failed")
                continue
            verdict = result.get("verdict") if isinstance(result, dict) else None
            if verdict in {"KEEP", "REVERT", "CRASH"}:
                self.trial_ledger.complete(reservation.id, verdict=verdict)
            else:
                self.trial_ledger.fail(reservation.id, code="agent_runtime_failed")

    @staticmethod
    def _durable_trials(states: tuple[object, ...]) -> list[dict[str, Any]]:
        trials: list[dict[str, Any]] = []
        for state in states:
            reservation = state.reservation  # type: ignore[attr-defined]
            proposal = state.proposal  # type: ignore[attr-defined]
            completion = state.completion  # type: ignore[attr-defined]
            if completion is None:
                continue
            if completion.verdict in {"FAILED", "INVALID"}:
                trials.append(
                    {
                        "round": reservation.sequence,
                        "verdict": completion.verdict,
                        "experiment_id": f"persisted-{reservation.id[:32]}",
                        "attempt_id": reservation.id,
                        "safe_error_code": completion.safe_error_code,
                    }
                )
                continue
            if proposal is None or completion.verdict not in {"KEEP", "REVERT", "CRASH"}:
                raise ValueError("persisted Agent trial terminal state is invalid")
            trials.append(
                {
                    "round": reservation.sequence,
                    "verdict": completion.verdict,
                    "experiment_id": f"persisted-{reservation.id[:32]}",
                    "attempt_id": reservation.id,
                    "proposal": proposal.proposal.to_json(),
                }
            )
        return trials

    @classmethod
    def _replayed_result(cls, states: tuple[object, ...], *, max_rounds: int) -> HarnessResult:
        trials = cls._durable_trials(states)
        verdicts = {
            verdict: sum(item["verdict"] == verdict for item in trials)
            for verdict in ("KEEP", "REVERT", "CRASH")
        }
        return HarnessResult(
            campaign_id="campaign-persisted-replay",
            status="budget_exhausted",
            reason="All bounded rounds were recovered from durable formal evidence",
            rounds_completed=max_rounds,
            verdicts=verdicts,
            report={
                "conclusion": "Recovered the exact completed bounded research result.",
                "shadow_strategy_id": None,
            },
            trials=tuple(trials),
        )

    def _write_continuation_boundary(
        self,
        authority_root: Path,
        *,
        workspace: Path,
        run_id: str,
        context_id: str,
        session_id: str,
        round_offset: int,
    ) -> None:
        boundary_root = authority_root.parent / "runtime-continuations"
        boundary_root.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "run_id": run_id,
            "context_id": context_id,
            "round_offset": round_offset,
            "workspace": str(workspace.relative_to(authority_root.parent)),
            "session_id": session_id,
        }
        payload["checksum"] = canonical_checksum(payload)
        encoded = json.dumps(
            payload,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        identity = canonical_checksum(payload)[:16]
        path = boundary_root / f"round-{round_offset + 1:04d}-{identity}.json"
        if path.exists():
            if path.read_bytes() != encoded:
                raise RuntimeError("immutable AutoQuant continuation boundary conflict")
            return
        temporary = boundary_root / f".{path.name}.tmp-{uuid4().hex}"
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        try:
            written = 0
            while written < len(encoded):
                written += os.write(descriptor, encoded[written:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            os.replace(temporary, path)
            parent = os.open(boundary_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        finally:
            if temporary.exists() and not temporary.is_symlink():
                temporary.unlink()

    @staticmethod
    def _write_continuation_cache(
        authority_root: Path,
        boundary: object,
        *,
        session: object | None,
    ) -> None:
        boundary_root = authority_root.parent / "runtime-continuations"
        boundary_root.mkdir(parents=True, exist_ok=True)
        if boundary_root.is_symlink() or not boundary_root.is_dir():
            raise RuntimeError("AutoQuant continuation cache root is invalid")
        payload = {
            "schema_version": 2,
            "continuation_id": boundary.id,  # type: ignore[attr-defined]
            "run_id": boundary.run_id,  # type: ignore[attr-defined]
            "context_id": boundary.context_snapshot_id,  # type: ignore[attr-defined]
            "round_offset": boundary.round_offset,  # type: ignore[attr-defined]
            "generation": boundary.generation,  # type: ignore[attr-defined]
            "workspace": boundary.workspace_relative,  # type: ignore[attr-defined]
            "staging": boundary.staging_relative,  # type: ignore[attr-defined]
            "boundary_checksum": boundary.boundary_checksum,  # type: ignore[attr-defined]
            "session_id": None if session is None else session.session_id,  # type: ignore[attr-defined]
            "session_checksum": (
                None if session is None else session.session_checksum  # type: ignore[attr-defined]
            ),
        }
        encoded = (
            json.dumps(
                payload,
                ensure_ascii=True,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode()
        path = boundary_root / (
            f"round-{boundary.round_offset + 1:04d}-{boundary.id[:16]}.json"  # type: ignore[attr-defined]
        )
        temporary = boundary_root / f".{path.name}.tmp-{uuid4().hex}"
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        try:
            written = 0
            while written < len(encoded):
                written += os.write(descriptor, encoded[written:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            os.replace(temporary, path)
            parent = os.open(boundary_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        finally:
            if temporary.exists() and not temporary.is_symlink():
                temporary.unlink()

    @staticmethod
    def _next_continuation_segment(authority_root: Path, *, round_offset: int) -> int:
        boundary_root = authority_root.parent / "runtime-continuations"
        if not boundary_root.is_dir():
            return 1
        prefix = f"round-{round_offset + 1:04d}-"
        return sum(path.name.startswith(prefix) for path in boundary_root.glob("*.json")) + 1

    def _recover_continuation_results(
        self,
        authority_root: Path,
        *,
        run_id: str,
        context_id: str,
    ) -> None:
        assert self.trial_ledger is not None
        workspace_base = authority_root.parent
        self._ensure_safe_workspace_parent(workspace_base)
        pending: list[tuple[str, str]] = []
        evidence_by_attempt: dict[str, Path] = {}
        for boundary in self.trial_ledger.continuations(run_id, context_id):
            session_boundary = self.trial_ledger.continuation_session(boundary.id)
            if session_boundary is None:
                continue
            try:
                workspace_relative = Path(boundary.workspace_relative)
                if (
                    workspace_relative.is_absolute()
                    or not workspace_relative.parts
                    or any(part in {"", ".", ".."} for part in workspace_relative.parts)
                ):
                    raise ValueError
                workspace = workspace_base.joinpath(*workspace_relative.parts)
                self._validate_complete_workspace(workspace)
                self._require_session(
                    workspace / "projects" / "northstar",
                    session_boundary.session_id,
                )
                campaigns = (
                    workspace
                    / "projects"
                    / "northstar"
                    / "sessions"
                    / session_boundary.session_id
                    / "campaigns"
                )
                if not campaigns.exists():
                    continue
                campaigns_metadata = os.lstat(campaigns)
                if stat.S_ISLNK(campaigns_metadata.st_mode) or not stat.S_ISDIR(
                    campaigns_metadata.st_mode
                ):
                    raise ValueError
                roots = [
                    item
                    for item in campaigns.iterdir()
                    if (
                        item.name.startswith("campaign-")
                        or (item.name.startswith(".campaign-") and item.name.endswith(".creating"))
                    )
                ]
                for campaign in sorted(roots, key=lambda item: item.name):
                    campaign_metadata = os.lstat(campaign)
                    if stat.S_ISLNK(campaign_metadata.st_mode) or not stat.S_ISDIR(
                        campaign_metadata.st_mode
                    ):
                        raise ValueError
                    turns = campaign / "turns"
                    if not turns.exists():
                        continue
                    turns_metadata = os.lstat(turns)
                    if stat.S_ISLNK(turns_metadata.st_mode) or not stat.S_ISDIR(
                        turns_metadata.st_mode
                    ):
                        raise ValueError
                    for turn in sorted(turns.iterdir(), key=lambda item: item.name):
                        if not turn.name.startswith("turn-"):
                            raise ValueError
                        turn_metadata = os.lstat(turn)
                        if stat.S_ISLNK(turn_metadata.st_mode) or not stat.S_ISDIR(
                            turn_metadata.st_mode
                        ):
                            raise ValueError
                        suffix = turn.name.removeprefix("turn-")
                        if len(suffix) != 4 or not suffix.isdigit() or int(suffix) < 1:
                            raise ValueError
                        relative = int(suffix)
                        result_path = turn / "result.json"
                        if not result_path.exists() and not result_path.is_symlink():
                            continue
                        response_path = turn / "response.json"
                        for evidence_path in (result_path, response_path):
                            metadata = os.lstat(evidence_path)
                            if (
                                stat.S_ISLNK(metadata.st_mode)
                                or not stat.S_ISREG(metadata.st_mode)
                                or metadata.st_nlink != 1
                            ):
                                raise ValueError
                        absolute = boundary.round_offset + relative
                        reservation = self.trial_ledger.reservation_for(
                            run_id, context_id, absolute
                        )
                        if reservation.id in evidence_by_attempt:
                            raise ValueError
                        evidence_by_attempt[reservation.id] = turn
                        result = json.loads(result_path.read_text())
                        verdict = result.get("verdict") if isinstance(result, dict) else None
                        proposal = self.trial_ledger.proposal(reservation.id)
                        response = json.loads(response_path.read_text())
                        expected = {
                            "schema_version": 1,
                            "action": "propose",
                            "strategy": proposal.proposal_checksum,
                            "hypothesis": proposal.proposal.conclusion,
                            "expected_effect": (
                                "Evaluate the validated AST on development-only evidence."
                            ),
                        }
                        if (
                            set(result) != {"experimentId", "verdict"}
                            or type(result.get("experimentId")) is not str
                            or not result["experimentId"].startswith("exp-")
                            or verdict not in {"KEEP", "REVERT", "CRASH"}
                            or response != expected
                        ):
                            raise ValueError
                        try:
                            completion = self.trial_ledger.completion(reservation.id)
                        except KeyError:
                            pending.append((reservation.id, verdict))
                        else:
                            if completion.verdict != verdict:
                                raise ValueError
            except (
                KeyError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
                json.JSONDecodeError,
            ):
                raise RuntimeError("AutoQuant continuation evidence is invalid") from None
        if pending:
            self.trial_ledger.complete_batch(tuple(pending))
