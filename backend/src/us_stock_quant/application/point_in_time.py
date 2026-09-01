from __future__ import annotations

import copy
import json
import math
import re
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

import exchange_calendars as xcals
import numpy as np
import pandas as pd

from us_stock_quant.application.sec_factor_research import (
    SEC_FOUR_FACTOR_COLUMNS,
    materialize_sec_four_factors,
    sec_factor_required_tags,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorRecipe,
    FactorSource,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import membership_by_session
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DataSnapshotORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.research_repositories import (
    FactorVersionRecord,
    ResearchUnitOfWork,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore, SnapshotValidationError

_HORIZONS = (1, 5, 20, 60)
_SEC_COLUMNS = (
    "ticker",
    "tag",
    "value",
    "unit",
    "period_start",
    "period_end",
    "fiscal_year",
    "fiscal_period",
    "form",
    "filing_date",
    "accepted_at",
    "available_at",
    "accession",
)
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _agent_policy() -> dict[str, Any]:
    allowed = (
        "version",
        "minimum_price_market_sessions",
        "minimum_sec_quarters",
        "minimum_news_sessions",
        "minimum_news_clusters",
        "minimum_median_coverage",
        "minimum_fold_coverage",
        "purge_sessions",
        "embargo_sessions",
        "minimum_rank_ic_20d",
        "minimum_icir",
        "minimum_direction_hit_rate",
        "minimum_aligned_horizons",
        "maximum_reverse_rank_ic",
        "minimum_quintile_fold_ratio",
        "minimum_neutralized_rank_ic",
        "maximum_rank_correlation",
        "minimum_ablation_sharpe_gain",
        "minimum_deflated_sharpe_probability",
        "dsr_annualized_sharpe_dispersion_floor",
        "dsr_annualized_sharpe_penalty_floor",
        "maximum_drawdown_degradation",
        "minimum_better_fold_ratio",
        "base_cost_bps",
        "positive_ir_cost_bps",
        "minimum_positive_ir",
        "stress_cost_bps",
        "minimum_delayed_excess_return",
        "minimum_breakeven_cost_multiple",
        "maximum_adv_participation",
    )
    return {key: getattr(FACTOR_PROMOTION_V1, key) for key in allowed}


def _frozen_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    copied = json.loads(json.dumps(value, sort_keys=True, allow_nan=False, default=str))
    return MappingProxyType(copied)


def _deep_frame(frame: pd.DataFrame) -> pd.DataFrame:
    copied = frame.copy(deep=True)
    for column in copied.select_dtypes(include="object"):
        copied[column] = copied[column].map(copy.deepcopy)
    copied.attrs = copy.deepcopy(frame.attrs)
    return copied


def _coverage_identity(value: CoverageReport) -> dict[str, Any]:
    return {
        "applicable_sources": list(value.applicable_sources),
        "price_market_sessions": value.price_market_sessions,
        "sec_quarters": value.sec_quarters,
        "news_sessions": value.news_sessions,
        "news_clusters": value.news_clusters,
        "median_coverage": value.median_coverage,
        "fold_coverages": list(value.fold_coverages),
        "minimum_fold_coverage": value.minimum_fold_coverage,
        "source_qualified": dict(value.source_qualified),
        "missing_by_feature": dict(value.missing_by_feature),
        "qualified": value.qualified,
    }


@dataclass(frozen=True, slots=True)
class CoverageReport:
    applicable_sources: tuple[str, ...]
    price_market_sessions: int | None
    sec_quarters: int | None
    news_sessions: int | None
    news_clusters: int | None
    median_coverage: float | None
    fold_coverages: tuple[float | None, ...]
    minimum_fold_coverage: float | None
    source_qualified: Mapping[str, bool | None]
    missing_by_feature: Mapping[str, float | None]
    qualified: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "applicable_sources", tuple(self.applicable_sources))
        object.__setattr__(self, "fold_coverages", tuple(self.fold_coverages))
        object.__setattr__(self, "source_qualified", MappingProxyType(dict(self.source_qualified)))
        object.__setattr__(
            self, "missing_by_feature", MappingProxyType(dict(self.missing_by_feature))
        )


@dataclass(frozen=True, slots=True, init=False)
class ResearchPanel:
    factor_version_id: str
    context_snapshot_id: str
    _features: pd.DataFrame
    _forward_returns: pd.DataFrame
    _universe: pd.DataFrame
    coverage: CoverageReport
    manifest_checksum: str
    development_sessions: tuple[date, ...]
    holdout_sessions: tuple[date, ...]
    _manifest: Mapping[str, Any]

    def __init__(
        self,
        *,
        factor_version_id: str,
        context_snapshot_id: str,
        features: pd.DataFrame,
        forward_returns: pd.DataFrame,
        universe: pd.DataFrame,
        coverage: CoverageReport,
        manifest_checksum: str,
        development_sessions: tuple[date, ...],
        holdout_sessions: tuple[date, ...],
        manifest: Mapping[str, Any],
    ) -> None:
        if _SHA256.fullmatch(manifest_checksum) is None:
            raise ValueError("manifest checksum must be a canonical SHA-256 checksum")
        materialized_manifest = dict(manifest)
        if canonical_checksum(materialized_manifest) != manifest_checksum:
            raise ValueError("manifest checksum does not match its canonical content")
        agent_visible = materialized_manifest.get("agent_visible")
        if type(agent_visible) is not bool:
            raise ValueError("manifest authority is invalid")
        expected_manifest_keys = {
            "schema_version",
            "factor_version_id",
            "factor_code_checksum",
            "context_snapshot_id",
            "mode",
            "agent_visible",
            "policy",
            "partitions",
            "coverage",
            "outputs",
        }
        if not agent_visible:
            expected_manifest_keys.update({"context_checksum", "inputs"})
        if set(materialized_manifest) != expected_manifest_keys:
            raise ValueError("manifest authority schema is invalid")
        expected_policy = _agent_policy() if agent_visible else asdict(FACTOR_PROMOTION_V1)
        if materialized_manifest.get("policy") != expected_policy:
            raise ValueError("manifest policy identity is invalid")
        if (
            materialized_manifest.get("factor_version_id") != factor_version_id
            or materialized_manifest.get("context_snapshot_id") != context_snapshot_id
            or materialized_manifest.get("coverage") != _coverage_identity(coverage)
        ):
            raise ValueError("manifest identity or coverage is stale")
        outputs = materialized_manifest.get("outputs")
        expected_outputs = {
            "features": {"sha256": _frame_checksum(features), "schema": _frame_schema(features)},
            "forward_returns": {
                "sha256": _frame_checksum(forward_returns),
                "schema": _frame_schema(forward_returns),
            },
            "universe": {"sha256": _frame_checksum(universe), "schema": _frame_schema(universe)},
        }
        if outputs != expected_outputs:
            raise ValueError("manifest output identity is stale")
        partitions = materialized_manifest.get("partitions")
        expected_partition_keys = (
            {"development_sessions"}
            if agent_visible
            else {"development_sessions", "holdout_sessions"}
        )
        if not isinstance(partitions, dict) or set(partitions) != expected_partition_keys:
            raise ValueError("manifest partition identity is invalid")

        def partition_sessions(name: str) -> tuple[date, ...]:
            values = partitions[name]
            if not isinstance(values, list) or not all(type(value) is str for value in values):
                raise ValueError("manifest partition identity is invalid")
            try:
                parsed = tuple(date.fromisoformat(value) for value in values)
            except ValueError as error:
                raise ValueError("manifest partition identity is invalid") from error
            if [value.isoformat() for value in parsed] != values or tuple(
                sorted(set(parsed))
            ) != parsed:
                raise ValueError("manifest partition identity is not canonical")
            return parsed

        manifest_development = partition_sessions("development_sessions")
        if manifest_development != tuple(development_sessions):
            raise ValueError("manifest development partition is stale")
        if agent_visible:
            if holdout_sessions:
                raise ValueError("Agent holdout must remain hidden")
            expected_visible = manifest_development
        else:
            manifest_holdout = partition_sessions("holdout_sessions")
            if len(manifest_holdout) != FACTOR_PROMOTION_V1.holdout_sessions:
                raise ValueError("manifest holdout partition does not match policy")
            if manifest_development + manifest_holdout != tuple(
                sorted((*manifest_development, *manifest_holdout))
            ):
                raise ValueError("manifest partitions overlap or are unordered")
            if tuple(holdout_sessions) != manifest_holdout:
                raise ValueError("Judge holdout partition is stale")
            expected_visible = manifest_development + manifest_holdout
        for name, frame in (("features", features), ("universe", universe)):
            if (
                "session" not in frame
                or tuple(sorted(frame["session"].unique())) != expected_visible
            ):
                raise ValueError(f"{name} partition identity is stale")
        if "session" not in forward_returns:
            raise ValueError("forward return partition identity is stale")
        forward_sessions = set(forward_returns["session"])
        if not forward_sessions <= set(expected_visible):
            raise ValueError("forward return partition identity is stale")
        for column in (name for name in forward_returns if name.startswith("outcome_session_")):
            outcomes = set(forward_returns[column].dropna())
            if agent_visible and not outcomes <= set(manifest_development):
                raise ValueError("forward outcome reaches the hidden holdout")
        object.__setattr__(self, "factor_version_id", factor_version_id)
        object.__setattr__(self, "context_snapshot_id", context_snapshot_id)
        object.__setattr__(self, "_features", _deep_frame(features))
        object.__setattr__(self, "_forward_returns", _deep_frame(forward_returns))
        object.__setattr__(self, "_universe", _deep_frame(universe))
        object.__setattr__(self, "coverage", coverage)
        object.__setattr__(self, "manifest_checksum", manifest_checksum)
        object.__setattr__(self, "development_sessions", tuple(development_sessions))
        object.__setattr__(self, "holdout_sessions", tuple(holdout_sessions))
        object.__setattr__(self, "_manifest", _frozen_mapping(manifest))

    @property
    def features(self) -> pd.DataFrame:
        return _deep_frame(self._features)

    @property
    def forward_returns(self) -> pd.DataFrame:
        return _deep_frame(self._forward_returns)

    @property
    def universe(self) -> pd.DataFrame:
        return _deep_frame(self._universe)

    @property
    def manifest(self) -> Mapping[str, Any]:
        return _frozen_mapping(dict(self._manifest))


def _require_aware(value: object, field: str) -> datetime:
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _datetime_series(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame:
        raise ValueError(f"{column} is required")
    values = [_require_aware(value, column) for value in frame[column]]
    return pd.Series(pd.to_datetime(values, utc=True), index=frame.index, name=column)


def _date_series(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame:
        raise ValueError(f"{column} is required")
    try:
        values = pd.to_datetime(frame[column], errors="raise").dt.date
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{column} must contain valid dates") from None
    return pd.Series(values, index=frame.index, name=column)


def _optional_datetime_series(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame:
        raise ValueError(f"{column} is required")
    values = [
        pd.NaT if value is None or pd.isna(value) else _require_aware(value, column)
        for value in frame[column]
    ]
    return pd.Series(pd.to_datetime(values, utc=True), index=frame.index, name=column)


def _visible_join(
    sessions: pd.DataFrame,
    observations: pd.DataFrame,
    *,
    available_column: str,
) -> pd.DataFrame:
    required_sessions = {"ticker", "decision_at"}
    if not required_sessions <= set(sessions):
        raise ValueError("sessions require ticker and decision_at")
    left = sessions.copy(deep=True)
    right = observations.copy(deep=True)
    left["decision_at"] = _datetime_series(left, "decision_at")
    right[available_column] = _datetime_series(right, available_column)
    evidence_times = [
        column for column in right if column == "observed_at" or column.endswith("_observed_at")
    ]
    for column in evidence_times:
        right[column] = _datetime_series(right, column)
    if left.duplicated(["ticker", "decision_at"]).any():
        raise ValueError("duplicate session/ticker keys")
    if right.duplicated(["ticker", available_column]).any():
        raise ValueError("duplicate observation keys")
    if not right.empty and right[available_column].max() > left["decision_at"].max():
        raise ValueError("observation availability exceeds its decision timestamp")
    for column in evidence_times:
        if not right.empty and right[column].max() > left["decision_at"].max():
            raise ValueError(f"{column} exceeds its decision timestamp")
    pieces: list[pd.DataFrame] = []
    for ticker, ticker_sessions in left.groupby("ticker", sort=True):
        ticker_observations = right.loc[right["ticker"].eq(ticker)].drop(columns="ticker")
        merged = pd.merge_asof(
            ticker_sessions.sort_values("decision_at", kind="stable"),
            ticker_observations.sort_values(available_column, kind="stable"),
            left_on="decision_at",
            right_on=available_column,
            direction="backward",
            allow_exact_matches=True,
        )
        pieces.append(merged)
    result = pd.concat(pieces, ignore_index=True) if pieces else left
    if (
        available_column in result
        and result[available_column].notna().any()
        and (
            result.loc[result[available_column].notna(), available_column]
            > result.loc[result[available_column].notna(), "decision_at"]
        ).any()
    ):
        raise ValueError("observation availability exceeds its decision timestamp")
    for column in evidence_times:
        visible = result[column].notna()
        if (
            visible.any()
            and (result.loc[visible, column] > result.loc[visible, "decision_at"]).any()
        ):
            raise ValueError(f"{column} exceeds its decision timestamp")
    return result


def _json_with_unique_keys(path: Path) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON keys are invalid")
            result[key] = value
        return result

    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("context manifest must be an object")
    return value


def _safe_path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("context relative path is invalid")
    posix = PurePosixPath(relative)
    if (
        posix.is_absolute()
        or str(posix) != relative
        or any(part in {"", ".", ".."} for part in posix.parts)
        or "\\" in relative
    ):
        raise ValueError("context relative path is invalid")
    resolved = (root / relative).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise ValueError("context path escapes its immutable root") from error
    return resolved


def _frame_schema(frame: pd.DataFrame) -> dict[str, str]:
    return {column: str(dtype) for column, dtype in frame.dtypes.items()}


def _frame_checksum(frame: pd.DataFrame) -> str:
    def scalar(value: object) -> object:
        if value is None or (not isinstance(value, (tuple, list, dict)) and pd.isna(value)):
            return None
        if isinstance(value, (date, datetime, pd.Timestamp)):
            return value.isoformat()
        if isinstance(value, np.generic):
            return value.item()
        return value

    records = [
        {column: scalar(value) for column, value in record.items()}
        for record in frame.copy(deep=True).to_dict(orient="records")
    ]
    payload = {
        "columns": list(frame.columns),
        "rows": records,
    }
    return canonical_checksum(payload)


def _validate_finite(frame: pd.DataFrame, columns: tuple[str, ...]) -> None:
    for column in columns:
        if column not in frame:
            continue
        numeric = pd.to_numeric(frame[column], errors="coerce")
        nonmissing = frame[column].notna()
        if (nonmissing & (~np.isfinite(numeric))).any():
            raise ValueError(f"{column} contains non-finite identity inputs")


def _snake(value: object) -> str:
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(value).strip())
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    if not text:
        raise ValueError("feature identity must be nonblank")
    return text


def _expression_columns(value: object) -> tuple[str, ...]:
    result: list[str] = []

    def visit(node: object) -> None:
        if isinstance(node, Mapping):
            if node.get("operator") == "column" and isinstance(node.get("name"), str):
                result.append(node["name"])
            for item in node.values():
                visit(item)
        elif isinstance(node, (tuple, list)):
            for item in node:
                visit(item)

    visit(value)
    return tuple(dict.fromkeys(result))


class PointInTimePanelBuilder:
    def __init__(self, database: Database, store: SnapshotStore, context_root: Path) -> None:
        self.database = database
        self.store = store
        self.context_root = context_root.resolve()

    def build(
        self,
        factor_version_id: str,
        context_snapshot_id: str,
        *,
        agent_visible: bool,
    ) -> ResearchPanel:
        if type(agent_visible) is not bool:
            raise ValueError("agent_visible must be boolean")
        factor, context_row = self._records(factor_version_id, context_snapshot_id)
        recipe = FactorRecipe.from_json(
            {
                "name": factor.name,
                "family": factor.family,
                "source_dependencies": list(factor.source_dependencies_json),
                "expression": factor.expression_json,
                "observation_policy": factor.observation_policy_json,
                "expected_direction": factor.expected_direction,
                "primary_horizon": factor.primary_horizon,
                "parent_factor_version_id": factor.parent_factor_version_id,
            }
        )
        context = self._context_manifest(context_row)
        mode = self._mode(context)
        required_names = {"universe_history"}
        if FactorSource.MARKET in recipe.source_dependencies:
            required_names.add("market")
        if FactorSource.SEC in recipe.source_dependencies:
            required_names.add("sec_facts")
        source_manifest, validated_frames = self._source_manifest(
            mode, str(context["snapshot_id"]), context, required_names
        )

        prices, benchmark, expected_sessions, context_inputs = self._context_prices(
            context_row, context
        )
        source_frames, source_inputs = self._source_frames(
            source_manifest, recipe, validated_frames
        )
        universe = self._universe(
            prices,
            source_frames.get("universe_history"),
            sessions=expected_sessions,
        )
        features = self._price_features(prices, universe, benchmark)
        features = self._market_features(features, source_frames.get("market"))
        features = self._sec_features(features, source_frames.get("sec_facts"), recipe)
        frozen_news = self._context_news_evidence(context_row, context)
        features, news_evidence = self._news_features(features, frozen_news)
        forward_returns = self._forward_returns(prices, universe)
        eligible_sessions = self._eligible_sessions(expected_sessions, universe, forward_returns)
        if len(eligible_sessions) <= FACTOR_PROMOTION_V1.holdout_sessions:
            raise ValueError("insufficient sessions for the final holdout")
        holdout = eligible_sessions[-FACTOR_PROMOTION_V1.holdout_sessions :]
        development = eligible_sessions[: -FACTOR_PROMOTION_V1.holdout_sessions]
        panel_sessions = development + holdout
        features = features.loc[features["session"].isin(panel_sessions)].reset_index(drop=True)
        universe = universe.loc[universe["session"].isin(panel_sessions)].reset_index(drop=True)
        forward_returns = forward_returns.loc[
            forward_returns["session"].isin(panel_sessions)
        ].reset_index(drop=True)

        visible_holdout: tuple[date, ...]
        if agent_visible:
            first_holdout = holdout[0]
            features = features.loc[features["session"].isin(development)].reset_index(drop=True)
            universe = universe.loc[universe["session"].isin(development)].reset_index(drop=True)
            forward_returns = forward_returns.loc[
                forward_returns["outcome_session_60d"].lt(first_holdout)
            ].reset_index(drop=True)
            visible_holdout = ()
        else:
            visible_holdout = holdout

        news_sessions, news_clusters, news_input = self._news_scope(news_evidence, features)
        if agent_visible:
            context_inputs.pop("context:news-evidence.json", None)
        if news_input is not None:
            source_inputs["news_evidence"] = news_input

        coverage = self._coverage(
            recipe,
            features,
            source_frames.get("sec_facts"),
            news_sessions=news_sessions,
            news_clusters=news_clusters,
            development_sessions=development,
            universe=universe,
            price_source_sessions=self._complete_price_sessions(
                features, universe, allowed_sessions=development
            ),
            market_source_sessions=self._complete_market_sessions(
                source_frames.get("market"), recipe, allowed_sessions=development
            ),
        )
        manifest = {
            "schema_version": 1,
            "factor_version_id": factor_version_id,
            "factor_code_checksum": factor.code_checksum,
            "context_snapshot_id": context_snapshot_id,
            "mode": mode.value,
            "agent_visible": agent_visible,
            "policy": _agent_policy() if agent_visible else asdict(FACTOR_PROMOTION_V1),
            "partitions": {
                "development_sessions": [session.isoformat() for session in development]
            },
            "coverage": _coverage_identity(coverage),
            "outputs": {
                "features": {
                    "sha256": _frame_checksum(features),
                    "schema": _frame_schema(features),
                },
                "forward_returns": {
                    "sha256": _frame_checksum(forward_returns),
                    "schema": _frame_schema(forward_returns),
                },
                "universe": {
                    "sha256": _frame_checksum(universe),
                    "schema": _frame_schema(universe),
                },
            },
        }
        if not agent_visible:
            manifest.update(
                {
                    "context_checksum": context_row.checksum,
                    "inputs": {**context_inputs, **source_inputs},
                }
            )
            manifest["partitions"]["holdout_sessions"] = [
                session.isoformat() for session in holdout
            ]
        manifest_checksum = canonical_checksum(manifest)
        return ResearchPanel(
            factor_version_id=factor_version_id,
            context_snapshot_id=context_snapshot_id,
            features=features,
            forward_returns=forward_returns,
            universe=universe,
            coverage=coverage,
            manifest_checksum=manifest_checksum,
            development_sessions=development,
            holdout_sessions=visible_holdout,
            manifest=manifest,
        )

    def _records(
        self, factor_version_id: str, context_snapshot_id: str
    ) -> tuple[FactorVersionRecord, ResearchContextSnapshotORM]:
        if not isinstance(factor_version_id, str) or not factor_version_id.strip():
            raise ValueError("factor version id must be nonblank")
        if not isinstance(context_snapshot_id, str) or not context_snapshot_id.strip():
            raise ValueError("context snapshot id must be nonblank")
        with ResearchUnitOfWork(self.database) as unit:
            factor = unit.factors.get_version(factor_version_id)
        with self.database.session_factory() as session:
            context = session.get(ResearchContextSnapshotORM, context_snapshot_id)
            if factor is None:
                raise KeyError(factor_version_id)
            if context is None:
                raise KeyError(context_snapshot_id)
            if factor.created_by_run_id is not None:
                creator = session.get(QuantResearchRunORM, factor.created_by_run_id)
                if creator is None or creator.mode != DataMode.LIVE.value:
                    raise ValueError("factor creator run must be LIVE")
            context_run = session.get(QuantResearchRunORM, context.run_id)
            if context_run is None or context_run.mode != DataMode.LIVE.value:
                raise ValueError("research context run must be LIVE")
            session.expunge(context)
            return factor, context

    def _source_manifest(
        self,
        mode: DataMode,
        snapshot_id: str,
        context: Mapping[str, Any],
        required_names: set[str],
    ) -> tuple[dict[str, Any], dict[str, pd.DataFrame]]:
        source_manifest = self.store.manifest_for(mode, snapshot_id)
        if source_manifest.get("checksum") != context.get("snapshot_checksum"):
            raise ValueError("context source snapshot checksum changed")
        with self.database.session_factory() as session:
            row = session.get(DataSnapshotORM, snapshot_id)
            if row is None:
                raise ValueError("immutable database snapshot evidence is missing")
            if row.mode != mode.value or row.manifest_json != source_manifest:
                raise ValueError("database and file snapshot manifests disagree")
            expected_data_checksum = source_manifest["metadata"].get(
                "dataset_checksum", source_manifest["checksum"]
            )
            if row.checksum != expected_data_checksum:
                raise ValueError("database snapshot checksum disagrees")
        self.store.validate_manifest_structure(
            source_manifest,
            expected_mode=mode,
            expected_snapshot_id=snapshot_id,
        )
        available = set(source_manifest["files"])
        if "universe_history" not in available:
            raise SnapshotValidationError("source snapshot is missing required research frames")
        validated_frames = self.store.read_frames(source_manifest, required_names & available)
        return source_manifest, validated_frames

    def _context_manifest(self, row: ResearchContextSnapshotORM) -> dict[str, Any]:
        path = _safe_path(self.context_root, row.relative_path)
        if not path.is_file():
            raise ValueError("immutable context manifest is missing")
        manifest = _json_with_unique_keys(path)
        if manifest != row.manifest_json:
            raise ValueError("context file and database evidence disagree")
        checksum = manifest.get("context_checksum")
        if checksum != row.checksum or _SHA256.fullmatch(str(checksum)) is None:
            raise ValueError("context checksum is invalid")
        identity = {key: value for key, value in manifest.items() if key != "context_checksum"}
        if canonical_checksum(identity) != checksum:
            raise ValueError("context checksum mismatch")
        return manifest

    @staticmethod
    def _mode(context: Mapping[str, Any]) -> DataMode:
        try:
            mode = DataMode(context.get("mode"))
        except (TypeError, ValueError) as error:
            raise ValueError("context mode is invalid") from error
        if mode is not DataMode.LIVE:
            raise ValueError("factor research requires LIVE mode")
        return mode

    def _context_prices(
        self, row: ResearchContextSnapshotORM, context: Mapping[str, Any]
    ) -> tuple[pd.DataFrame, pd.Series, tuple[date, ...], dict[str, dict[str, Any]]]:
        manifest_path = _safe_path(self.context_root, row.relative_path)
        root = manifest_path.parent
        records = context.get("files")
        if not isinstance(records, list) or not records:
            raise ValueError("context file manifest is invalid")
        frames: list[pd.DataFrame] = []
        benchmark: pd.DataFrame | None = None
        inputs: dict[str, dict[str, Any]] = {}
        seen_paths: set[str] = set()
        for record in records:
            if not isinstance(record, dict) or set(record) != {"path", "rows", "bytes", "sha256"}:
                raise ValueError("context file identity is invalid")
            relative = record["path"]
            if relative in seen_paths:
                raise ValueError("duplicate context file identity")
            seen_paths.add(relative)
            path = _safe_path(root, relative)
            if (
                not path.is_file()
                or _SHA256.fullmatch(str(record["sha256"])) is None
                or isinstance(record["rows"], bool)
                or not isinstance(record["rows"], int)
                or record["rows"] < 0
                or isinstance(record["bytes"], bool)
                or not isinstance(record["bytes"], int)
                or record["bytes"] <= 0
            ):
                raise ValueError("context input identity is invalid")
            if self._file_checksum(path) != record["sha256"]:
                raise ValueError("context input checksum mismatch")
            if path.stat().st_size != record["bytes"]:
                raise ValueError("context input byte-size checksum mismatch")
            if str(relative).startswith("ohlcv/") and str(relative).endswith(".csv"):
                frame = pd.read_csv(path)
                required = {
                    "date",
                    "open",
                    "high",
                    "low",
                    "close",
                    "adjusted_close",
                    "volume",
                }
                if set(frame) != required:
                    raise ValueError("context OHLCV schema is invalid")
                if len(frame) != record["rows"]:
                    raise ValueError("context OHLCV row count mismatch")
                ticker = Path(str(relative)).stem.upper()
                frame = frame.rename(columns={"date": "session"})
                frame["ticker"] = ticker
                frames.append(frame)
                inputs[f"context:{relative}"] = {
                    "path": relative,
                    "rows": record["rows"],
                    "bytes": record["bytes"],
                    "sha256": record["sha256"],
                    "schema": _frame_schema(frame),
                }
            elif relative == "benchmarks/SPY.csv":
                benchmark = pd.read_csv(path)
                if set(benchmark) != {"date", "close"}:
                    raise ValueError("context benchmark schema is invalid")
                if len(benchmark) != record["rows"]:
                    raise ValueError("context benchmark row count mismatch")
                inputs["context:benchmarks/SPY.csv"] = {
                    "path": relative,
                    "rows": record["rows"],
                    "bytes": record["bytes"],
                    "sha256": record["sha256"],
                    "schema": _frame_schema(benchmark),
                }
            elif relative == "news-evidence.json":
                inputs["context:news-evidence.json"] = {
                    "path": relative,
                    "rows": record["rows"],
                    "bytes": record["bytes"],
                    "sha256": record["sha256"],
                    "schema": {
                        "schema_version": "integer",
                        "mode": "live",
                        "events": "exact-event-evidence[]",
                        "provider_runs": "exact-provider-run-evidence[]",
                    },
                }
        if not frames:
            raise ValueError("context contains no immutable OHLCV frames")
        if benchmark is None:
            raise ValueError("context contains no immutable SPY benchmark")
        prices = pd.concat(frames, ignore_index=True)
        prices["session"] = pd.to_datetime(prices["session"], errors="raise").dt.date
        prices["ticker"] = prices["ticker"].astype(str).str.upper()
        if prices.duplicated(["session", "ticker"]).any():
            raise ValueError("duplicate session/ticker keys")
        _validate_finite(
            prices,
            ("open", "high", "low", "close", "adjusted_close", "volume"),
        )
        if (prices[["open", "high", "low", "close", "adjusted_close"]] <= 0).any().any():
            raise ValueError("price identity inputs must be positive")
        benchmark["session"] = pd.to_datetime(benchmark["date"], errors="raise").dt.date
        if benchmark.duplicated("session").any():
            raise ValueError("duplicate benchmark session keys")
        _validate_finite(benchmark, ("close",))
        if (benchmark["close"] <= 0).any():
            raise ValueError("benchmark identity inputs must be positive")
        benchmark_close = benchmark.set_index("session")["close"].astype(float).sort_index()
        market_data = context.get("market_data")
        expected_values = (
            market_data.get("expected_sessions") if isinstance(market_data, dict) else None
        )
        if (
            not isinstance(market_data, dict)
            or market_data.get("calendar") != "XNYS"
            or market_data.get("price_basis") != "raw_tradeable"
            or market_data.get("volume_basis") != "raw_shares"
            or market_data.get("adjusted_close_basis") != "split_and_dividend_adjusted"
            or market_data.get("corporate_action_evidence")
            != {
                "status": "unavailable",
                "reason": "source_does_not_publish_point_in_time_actions",
            }
            or not isinstance(expected_values, list)
            or not expected_values
            or not all(type(value) is str for value in expected_values)
        ):
            raise ValueError("context expected-session evidence is invalid")
        try:
            expected_sessions = tuple(date.fromisoformat(value) for value in expected_values)
        except ValueError as error:
            raise ValueError("context expected-session evidence is invalid") from error
        if [session.isoformat() for session in expected_sessions] != expected_values:
            raise ValueError("context expected-session evidence is not canonical")
        calendar = self._calendar()
        canonical_sessions = tuple(
            timestamp.date()
            for timestamp in calendar.sessions_in_range(expected_sessions[0], expected_sessions[-1])
        )
        if (
            expected_sessions != canonical_sessions
            or tuple(benchmark_close.index) != expected_sessions
        ):
            raise ValueError("context benchmark and expected XNYS sessions disagree")
        if not set(prices["session"]) <= set(expected_sessions):
            raise ValueError("context prices fall outside expected sessions")
        context_schema = {
            "ticker": "string",
            "session": "date",
            "open": "finite-positive",
            "high": "finite-positive",
            "low": "finite-positive",
            "close": "finite-positive-raw-tradeable",
            "adjusted_close": "finite-positive",
            "volume": "finite-nonnegative",
        }
        inputs["context"] = {
            "sha256": row.checksum,
            "schema": context_schema,
        }
        return (
            prices.sort_values(["session", "ticker"], kind="stable"),
            benchmark_close,
            expected_sessions,
            inputs,
        )

    @staticmethod
    def _file_checksum(path: Path) -> str:
        import hashlib

        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    def _context_news_evidence(
        self,
        row: ResearchContextSnapshotORM,
        context: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        records = context.get("files")
        if not isinstance(records, list):
            raise ValueError("context file manifest is invalid")
        matches = [
            record
            for record in records
            if isinstance(record, dict) and record.get("path") == "news-evidence.json"
        ]
        if not matches:
            return None
        if len(matches) != 1:
            raise ValueError("duplicate frozen news evidence file")
        record = matches[0]
        if set(record) != {"path", "rows", "bytes", "sha256"}:
            raise ValueError("frozen news file identity is invalid")
        root = _safe_path(self.context_root, row.relative_path).parent
        path = _safe_path(root, "news-evidence.json")
        if (
            not path.is_file()
            or _SHA256.fullmatch(str(record["sha256"])) is None
            or self._file_checksum(path) != record["sha256"]
            or path.stat().st_size != record["bytes"]
        ):
            raise ValueError("frozen news file checksum is invalid")
        evidence = _json_with_unique_keys(path)
        if set(evidence) != {"schema_version", "mode", "events", "provider_runs"}:
            raise ValueError("frozen news evidence does not match its exact schema")
        if evidence["schema_version"] != 1 or evidence["mode"] != DataMode.LIVE.value:
            raise ValueError("frozen news evidence identity is invalid")
        events = evidence["events"]
        provider_runs = evidence["provider_runs"]
        if not isinstance(events, list) or not isinstance(provider_runs, list):
            raise ValueError("frozen news evidence rows are invalid")
        if record["rows"] != len(events) + len(provider_runs):
            raise ValueError("frozen news evidence row count mismatch")
        health_keys: set[tuple[str, str, str]] = set()
        health_order: list[tuple[str, str, str]] = []
        for item in provider_runs:
            exact = {
                "run_id",
                "run_status",
                "provider",
                "started_at",
                "completed_at",
                "provider_status",
                "last_success_at",
                "requested_providers",
                "symbols_polled",
                "symbols_pending",
                "universe_symbol_count",
                "universe_tickers",
                "universe_checksum",
                "exact_universe_coverage",
            }
            if not isinstance(item, dict) or set(item) != exact:
                raise ValueError("frozen provider-run evidence does not match its exact schema")
            identity = (item["run_id"], item["provider"], item["universe_checksum"])
            if any(type(value) is not str or not value for value in identity):
                raise ValueError("frozen provider-run identity is invalid")
            if identity in health_keys:
                raise ValueError("duplicate frozen provider-run identity")
            health_keys.add(identity)
            health_order.append(identity)
            if item["run_status"] not in {"succeeded", "partial", "failed", "skipped"}:
                raise ValueError("frozen news run status is invalid")
            if item["provider_status"] not in {
                "succeeded",
                "failed",
                "skipped",
                "unconfigured",
                "unavailable",
                "rate_limited",
                "degraded",
            }:
                raise ValueError("frozen provider status is invalid")
            started = self._evidence_time(item["started_at"], "started_at")
            completed = self._evidence_time(item["completed_at"], "completed_at")
            if completed < started:
                raise ValueError("frozen provider terminal timestamps are invalid")
            if item["last_success_at"] is not None:
                self._evidence_time(item["last_success_at"], "last_success_at")
            requested = item["requested_providers"]
            tickers = item["universe_tickers"]
            counts = (
                item["symbols_polled"],
                item["symbols_pending"],
                item["universe_symbol_count"],
            )
            if (
                not isinstance(requested, list)
                or requested != sorted(set(requested))
                or not all(type(value) is str and value for value in requested)
                or not isinstance(tickers, list)
                or tickers != sorted(set(tickers))
                or not tickers
                or not all(type(value) is str and value for value in tickers)
                or any(
                    isinstance(value, bool) or not isinstance(value, int) or value < 0
                    for value in counts
                )
                or item["universe_symbol_count"] != len(tickers)
                or _SHA256.fullmatch(str(item["universe_checksum"])) is None
                or canonical_checksum({"tickers": tickers}) != item["universe_checksum"]
                or type(item["exact_universe_coverage"]) is not bool
            ):
                raise ValueError("frozen provider universe identity is invalid")
            expected_exact = (
                item["run_status"] in {"succeeded", "partial"}
                and item["provider_status"] == "succeeded"
                and item["provider"] in requested
                and item["symbols_pending"] == 0
                and item["symbols_polled"] >= item["universe_symbol_count"]
            )
            if item["exact_universe_coverage"] and not expected_exact:
                raise ValueError("frozen provider coverage identity is invalid")
        if health_order != sorted(health_order):
            raise ValueError("frozen provider-run evidence order is not canonical")

        event_keys: set[tuple[str, int, str]] = set()
        event_order: list[tuple[str, int, str]] = []
        for item in events:
            exact = {
                "analysis_id",
                "event_id",
                "event_version",
                "cluster_id",
                "ticker",
                "impact_direction",
                "published_at",
                "analysis_created_at",
                "sources",
            }
            if not isinstance(item, dict) or set(item) != exact:
                raise ValueError("frozen news event does not match its exact schema")
            strings = (item["analysis_id"], item["event_id"], item["cluster_id"], item["ticker"])
            if any(type(value) is not str or not value for value in strings):
                raise ValueError("frozen news event identity is invalid")
            if (
                isinstance(item["event_version"], bool)
                or not isinstance(item["event_version"], int)
                or item["event_version"] < 1
                or item["impact_direction"] not in {"positive", "negative", "mixed", "uncertain"}
            ):
                raise ValueError("frozen news event identity is invalid")
            identity = (item["event_id"], item["event_version"], item["ticker"])
            if identity in event_keys:
                raise ValueError("duplicate frozen news event identity")
            event_keys.add(identity)
            event_order.append(identity)
            self._evidence_time(item["published_at"], "published_at")
            self._evidence_time(item["analysis_created_at"], "analysis_created_at")
            sources = item["sources"]
            if not isinstance(sources, list) or not sources:
                raise ValueError("frozen news event sources are invalid")
            source_keys: list[tuple[str, str]] = []
            for source in sources:
                if not isinstance(source, dict) or set(source) != {"provider", "source_id"}:
                    raise ValueError("frozen news source does not match its exact schema")
                source_identity = (source["provider"], source["source_id"])
                if any(type(value) is not str or not value for value in source_identity):
                    raise ValueError("frozen news source identity is invalid")
                source_keys.append(source_identity)
            if len(set(source_keys)) != len(source_keys) or source_keys != sorted(source_keys):
                raise ValueError("frozen news source identities are duplicate or unordered")
        if event_order != sorted(event_order):
            raise ValueError("frozen news event order is not canonical")
        return evidence

    @staticmethod
    def _evidence_time(value: object, field: str) -> datetime:
        if type(value) is not str:
            raise ValueError(f"frozen news {field} is invalid")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as error:
            raise ValueError(f"frozen news {field} is invalid") from error
        return _require_aware(parsed, field)

    def _source_frames(
        self,
        manifest: Mapping[str, Any],
        recipe: FactorRecipe,
        validated_frames: Mapping[str, pd.DataFrame],
    ) -> tuple[dict[str, pd.DataFrame], dict[str, dict[str, Any]]]:
        frames: dict[str, pd.DataFrame] = {}
        inputs: dict[str, dict[str, Any]] = {
            "source_manifest": {
                "snapshot_id": manifest["snapshot_id"],
                "mode": manifest["mode"],
                "sha256": manifest["checksum"],
                "schema": {
                    "snapshot_id": "string",
                    "mode": "live",
                    "created_at": "aware-datetime",
                    "metadata": "object",
                    "files": "exact-frame-manifest",
                },
            }
        }
        files = manifest.get("files")
        if not isinstance(files, dict):
            raise SnapshotValidationError("source snapshot files are invalid")
        required_names = {"universe_history"}
        if FactorSource.MARKET in recipe.source_dependencies:
            required_names.add("market")
        if FactorSource.SEC in recipe.source_dependencies:
            required_names.add("sec_facts")
        for name in sorted(required_names):
            if name not in files:
                inputs[name] = {
                    "available": False,
                    "path": None,
                    "rows": 0,
                    "sha256": None,
                    "schema": None,
                }
                continue
            frame = validated_frames[name].copy(deep=True)
            frames[name] = frame
            inputs[name] = {
                "available": True,
                "path": files[name]["path"],
                "rows": files[name]["rows"],
                "sha256": files[name]["sha256"],
                "schema": _frame_schema(frame),
            }
        return frames, inputs

    @staticmethod
    def _calendar() -> Any:
        return xcals.get_calendar("XNYS")

    def _decision_at(self, session: date) -> datetime:
        calendar = self._calendar()
        if not calendar.is_session(pd.Timestamp(session)):
            raise ValueError("price session must be an XNYS session")
        return _require_aware(calendar.session_close(pd.Timestamp(session)), "decision_at")

    def _universe(
        self,
        prices: pd.DataFrame,
        history_frame: pd.DataFrame | None,
        *,
        sessions: tuple[date, ...] | None = None,
    ) -> pd.DataFrame:
        resolved_sessions = sessions or tuple(sorted(prices["session"].unique()))
        if history_frame is None:
            raise ValueError("historical universe evidence is required")
        history = membership_by_session(history_frame)
        rows: list[dict[str, Any]] = []
        for session in resolved_sessions:
            effective = [item for item in history if item <= session]
            if not effective:
                raise ValueError("historical universe has no applicable membership")
            members = history[max(effective)]
            rows.extend({"session": session, "ticker": ticker} for ticker in sorted(members))
        result = pd.DataFrame(rows, columns=["session", "ticker"])
        if result.empty or result.duplicated(["session", "ticker"]).any():
            raise ValueError("historical universe keys are invalid")
        return result

    def _price_features(
        self,
        prices: pd.DataFrame,
        universe: pd.DataFrame,
        benchmark_close: pd.Series,
    ) -> pd.DataFrame:
        manifest_rows = []
        decision_by_session = {
            session: self._decision_at(session) for session in sorted(universe["session"].unique())
        }
        expected_sessions = tuple(sorted(universe["session"].unique()))
        for ticker in sorted(universe["ticker"].unique()):
            ordered = pd.DataFrame({"session": expected_sessions}).merge(
                prices.loc[prices["ticker"].eq(ticker)],
                on="session",
                how="left",
                validate="one_to_one",
            )
            ordered["ticker"] = ticker
            close = ordered.set_index("session")["adjusted_close"].astype(float)
            returns = close.pct_change(fill_method=None)
            benchmark_returns = benchmark_close.reindex(close.index).pct_change(fill_method=None)
            ordered["momentum_12_1"] = close.shift(21).div(close.shift(252)).sub(1).to_numpy()
            ordered["momentum_6_1"] = close.shift(21).div(close.shift(126)).sub(1).to_numpy()
            ordered["volatility_63d"] = (
                returns.rolling(63, min_periods=63).std(ddof=1) * math.sqrt(252)
            ).to_numpy()
            ordered["max_drawdown_252d"] = (
                close.rolling(252, min_periods=252)
                .apply(
                    lambda values: float(np.max(1.0 - values / np.maximum.accumulate(values))),
                    raw=True,
                )
                .to_numpy()
            )
            covariance = returns.rolling(252, min_periods=252).cov(benchmark_returns)
            variance = benchmark_returns.rolling(252, min_periods=252).var()
            ordered["beta_252d"] = covariance.div(variance.replace(0, np.nan)).to_numpy()
            ordered["decision_at"] = ordered["session"].map(decision_by_session)
            manifest_rows.append(ordered)
        result = pd.concat(manifest_rows, ignore_index=True).merge(
            universe, on=["session", "ticker"], how="right", validate="one_to_one"
        )
        result["decision_at"] = result["decision_at"].fillna(
            result["session"].map(decision_by_session)
        )
        result = result.sort_values(["session", "ticker"], kind="stable").reset_index(drop=True)
        for column, ascending in (
            ("volatility_63d", False),
            ("max_drawdown_252d", False),
        ):
            ranks = result.groupby("session", sort=False)[column].rank(
                method="first", pct=True, ascending=ascending
            )
            result[f"{column}_score"] = ranks
        beta_preference = 1.0 / (1.0 + result["beta_252d"].abs())
        result["beta_252d_score"] = beta_preference.groupby(result["session"]).rank(
            method="first", pct=True
        )
        return result

    def _market_features(self, features: pd.DataFrame, market: pd.DataFrame | None) -> pd.DataFrame:
        if market is None:
            return features
        required = {"session", "series", "value"}
        if not required <= set(market):
            raise ValueError("market frame schema is invalid")
        market = market.copy(deep=True)
        market["session"] = pd.to_datetime(market["session"], errors="raise").dt.date
        if market.duplicated(["session", "series"]).any():
            raise ValueError("duplicate market keys")
        _validate_finite(market, ("value",))
        pivot = market.pivot(index="session", columns="series", values="value").reset_index()
        pivot.columns = [
            "session" if column == "session" else f"market_{_snake(column)}"
            for column in pivot.columns
        ]
        return features.merge(pivot, on="session", how="left", validate="many_to_one")

    def _sec_features(
        self,
        features: pd.DataFrame,
        facts: pd.DataFrame | None,
        recipe: FactorRecipe,
    ) -> pd.DataFrame:
        result = features.copy(deep=True)
        expression_columns = tuple(
            column for column in _expression_columns(recipe.expression) if column.startswith("sec_")
        )
        if not expression_columns:
            return result
        if facts is None:
            for feature in expression_columns:
                result[feature] = np.nan
            return result
        if tuple(facts.columns) != _SEC_COLUMNS:
            raise ValueError("SEC facts schema is invalid")
        facts = facts.copy(deep=True)
        facts["ticker"] = facts["ticker"].astype(str).str.upper()
        facts["filing_date"] = _date_series(facts, "filing_date")
        facts["accepted_at"] = _optional_datetime_series(facts, "accepted_at")
        facts["available_at"] = _datetime_series(facts, "available_at")
        _validate_finite(facts, ("value", "fiscal_year"))
        facts = facts.drop_duplicates(list(_SEC_COLUMNS), keep="first")
        derived_columns = tuple(
            column for column in expression_columns if column in SEC_FOUR_FACTOR_COLUMNS
        )
        if derived_columns:
            result = materialize_sec_four_factors(result, facts, derived_columns)
        expression_columns = tuple(
            column for column in expression_columns if column not in SEC_FOUR_FACTOR_COLUMNS
        )
        if not expression_columns:
            return result
        facts["feature"] = facts["tag"].map(lambda value: f"sec_{_snake(value)}")
        facts = facts.loc[facts["feature"].isin(expression_columns)].copy()
        tag_mapping = facts.groupby("feature")["tag"].nunique()
        if (tag_mapping > 1).any():
            raise ValueError("SEC feature maps to multiple exact tags")
        session_keys = result[["session", "ticker", "decision_at"]]
        for feature in expression_columns:
            observations = facts.loc[facts["feature"].eq(feature)].copy()
            if observations.empty:
                result[feature] = np.nan
                continue
            units = observations["unit"].dropna().astype(str).unique()
            if len(units) != 1 or not units[0].strip():
                raise ValueError("SEC feature requires one unambiguous unit")
            available_name = f"{feature}_available_at"
            filed_name = f"{feature}_filed_at"
            period_name = f"{feature}_period_end"
            observed_name = f"{feature}_observed_at"
            unit_name = f"{feature}_unit"
            accession_name = f"{feature}_accession"
            selected_rows: list[dict[str, Any]] = []
            for decision in session_keys.itertuples(index=False):
                decision_at = _require_aware(decision.decision_at, "decision_at")
                visible = observations.loc[
                    observations["ticker"].eq(decision.ticker)
                    & observations["available_at"].le(decision_at)
                ]
                if visible.empty:
                    selected_rows.append({"session": decision.session, "ticker": decision.ticker})
                    continue
                latest_period = visible["period_end"].max()
                period_rows = visible.loc[visible["period_end"].eq(latest_period)]
                latest_available_at = period_rows["available_at"].max()
                terminal_identity = period_rows.loc[
                    period_rows["available_at"].eq(latest_available_at)
                ].drop_duplicates(list(_SEC_COLUMNS))
                if len(terminal_identity) != 1:
                    raise ValueError("SEC period selection is ambiguous")
                terminal = terminal_identity.iloc[0]
                selected_rows.append(
                    {
                        "session": decision.session,
                        "ticker": decision.ticker,
                        feature: terminal["value"],
                        available_name: terminal["available_at"],
                        filed_name: terminal["available_at"],
                        period_name: terminal["period_end"],
                        observed_name: terminal["period_end"],
                        unit_name: terminal["unit"],
                        accession_name: terminal["accession"],
                    }
                )
            result = result.merge(
                pd.DataFrame(selected_rows),
                on=["session", "ticker"],
                how="left",
                validate="one_to_one",
            )
        return result

    @staticmethod
    def _database_time(value: datetime | pd.Timestamp | None, field: str) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, pd.Timestamp):
            value = value.to_pydatetime()
        if not isinstance(value, datetime):
            raise ValueError(f"{field} must be a datetime")
        # SQLite does not preserve the timezone marker for DateTime(timezone=True).
        normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value
        return normalized.astimezone(UTC)

    def _news_features(
        self,
        features: pd.DataFrame,
        evidence: Mapping[str, Any] | None,
    ) -> tuple[pd.DataFrame, pd.DataFrame | None]:
        result = features.copy(deep=True)
        result["news_ai_impact"] = np.nan
        result["news_event_count"] = pd.Series(pd.NA, index=result.index, dtype="Int64")
        result["news_cluster_count"] = pd.Series(pd.NA, index=result.index, dtype="Int64")
        result["news_ai_published_at"] = pd.Series(
            pd.NaT, index=result.index, dtype="datetime64[ns, UTC]"
        )
        result["news_ai_available_at"] = pd.Series(
            pd.NaT, index=result.index, dtype="datetime64[ns, UTC]"
        )

        if evidence is None:
            return result, None
        provider_runs = evidence["provider_runs"]
        event_rows = evidence["events"]
        decisions = (
            result[["session", "decision_at"]]
            .drop_duplicates()
            .sort_values("decision_at", kind="stable")
        )
        decision_times = [
            _require_aware(value, "decision_at") for value in decisions["decision_at"]
        ]
        sessions = decisions["session"].tolist()
        terminal_by_session: dict[tuple[date, str, str], dict[str, Any]] = {}
        for record in provider_runs:
            completed = self._evidence_time(record["completed_at"], "completed_at")
            index = bisect_left(decision_times, completed)
            if index == len(decision_times):
                continue
            for ticker in record["universe_tickers"]:
                key = (sessions[index], record["provider"], ticker)
                current = terminal_by_session.get(key)
                identity = (completed, record["run_id"])
                if current is None or identity > (
                    self._evidence_time(current["completed_at"], "completed_at"),
                    current["run_id"],
                ):
                    terminal_by_session[key] = record
        healthy: dict[tuple[date, str], dict[str, dict[str, Any]]] = {}
        evidence_records: list[dict[str, Any]] = []
        for (session_date, provider, ticker), terminal in sorted(terminal_by_session.items()):
            exact_success = bool(terminal["exact_universe_coverage"])
            evidence_records.append(
                {
                    "kind": "health",
                    "session": session_date,
                    "ticker": ticker,
                    "provider": provider,
                    "status": terminal["provider_status"],
                    "run_id": terminal["run_id"],
                    "run_completed_at": self._evidence_time(
                        terminal["completed_at"], "completed_at"
                    ),
                    "source_id": None,
                    "analysis_id": None,
                    "event_id": None,
                    "event_version": None,
                    "cluster_id": None,
                    "published_at": None,
                    "analysis_created_at": None,
                    "impact_direction": None,
                    "healthy": exact_success,
                }
            )
            if exact_success:
                healthy.setdefault((session_date, ticker), {})[provider] = terminal

        for session_date, ticker in sorted(healthy):
            mask = result["session"].eq(session_date) & result["ticker"].eq(ticker)
            result.loc[mask, "news_ai_impact"] = 0.0
            result.loc[mask, "news_event_count"] = 0
            result.loc[mask, "news_cluster_count"] = 0

        visible_events: list[dict[str, Any]] = []
        for event in event_rows:
            ticker = event["ticker"]
            published = self._evidence_time(event["published_at"], "published_at")
            created = self._evidence_time(event["analysis_created_at"], "analysis_created_at")
            available = max(published, created)
            ticker_rows = result.loc[result["ticker"].eq(ticker)].sort_values(
                "decision_at", kind="stable"
            )
            eligible = ticker_rows.loc[
                [
                    _require_aware(value, "decision_at") >= available
                    for value in ticker_rows["decision_at"]
                ]
            ]
            if eligible.empty:
                continue
            row = eligible.iloc[0]
            health = healthy.get((row["session"], ticker), {})
            linked = [
                {**source, "run_id": health[source["provider"]]["run_id"]}
                for source in event["sources"]
                if source["provider"] in health
            ]
            if not linked:
                continue
            candidate = {
                "analysis_id": event["analysis_id"],
                "event_id": event["event_id"],
                "event_version": event["event_version"],
                "cluster_id": event["cluster_id"],
                "ticker": ticker,
                "published_at": published,
                "available_at": available,
                "direction": event["impact_direction"],
                "session": row["session"],
                "linked": linked,
            }
            visible_events.append(candidate)
            for source in linked:
                evidence_records.append(
                    {
                        "kind": "event",
                        "session": row["session"],
                        "ticker": ticker,
                        "provider": source["provider"],
                        "status": "succeeded",
                        "run_id": source["run_id"],
                        "run_completed_at": healthy[(row["session"], ticker)][source["provider"]][
                            "completed_at"
                        ],
                        "source_id": source["source_id"],
                        "analysis_id": candidate["analysis_id"],
                        "event_id": candidate["event_id"],
                        "event_version": candidate["event_version"],
                        "cluster_id": candidate["cluster_id"],
                        "published_at": candidate["published_at"],
                        "analysis_created_at": created,
                        "impact_direction": candidate["direction"],
                        "healthy": True,
                    }
                )

        direction_value = {"positive": 1.0, "negative": -1.0, "mixed": 0.0, "uncertain": np.nan}
        grouped_events: dict[tuple[date, str], list[dict[str, Any]]] = {}
        for event in visible_events:
            grouped_events.setdefault((event["session"], event["ticker"]), []).append(event)
        for (session_date, ticker), events in grouped_events.items():
            mask = result["session"].eq(session_date) & result["ticker"].eq(ticker)
            impacts = [direction_value[event["direction"]] for event in events]
            finite_impacts = [value for value in impacts if math.isfinite(value)]
            result.loc[mask, "news_ai_impact"] = (
                float(np.mean(finite_impacts)) if finite_impacts else np.nan
            )
            result.loc[mask, "news_event_count"] = len(events)
            result.loc[mask, "news_cluster_count"] = len({event["cluster_id"] for event in events})
            result.loc[mask, "news_ai_published_at"] = max(
                event["published_at"] for event in events
            )
            result.loc[mask, "news_ai_available_at"] = max(
                event["available_at"] for event in events
            )

        if not evidence_records:
            return result, None
        evidence_frame = pd.DataFrame(evidence_records).sort_values(
            ["kind", "session", "ticker", "provider", "event_id", "source_id"],
            kind="stable",
            na_position="first",
        )
        return result, evidence_frame

    @staticmethod
    def _news_scope(
        evidence: pd.DataFrame | None,
        features: pd.DataFrame,
    ) -> tuple[int | None, int | None, dict[str, Any] | None]:
        if evidence is None or evidence.empty or features.empty:
            return None, None, None
        keys = features[["session", "ticker"]].drop_duplicates()
        visible = evidence.merge(keys, on=["session", "ticker"], how="inner")
        if visible.empty:
            return None, None, None
        healthy = visible.loc[visible["kind"].eq("health") & visible["healthy"].eq(True)]
        events = visible.loc[visible["kind"].eq("event")]
        news_sessions = int(healthy["session"].nunique()) or None
        news_clusters = int(events["cluster_id"].dropna().nunique()) or None
        return (
            news_sessions,
            news_clusters,
            {
                "sha256": _frame_checksum(visible),
                "schema": _frame_schema(visible),
                "rows": len(visible),
            },
        )

    @staticmethod
    def _forward_returns(prices: pd.DataFrame, universe: pd.DataFrame) -> pd.DataFrame:
        rows: list[pd.DataFrame] = []
        sessions = tuple(sorted(universe["session"].unique()))
        for ticker in sorted(universe["ticker"].unique()):
            ordered = pd.DataFrame({"session": sessions}).merge(
                prices.loc[prices["ticker"].eq(ticker), ["session", "adjusted_close"]],
                on="session",
                how="left",
                validate="one_to_one",
            )
            close = ordered["adjusted_close"].astype(float)
            for horizon in _HORIZONS:
                ordered[f"forward_return_{horizon}d"] = close.shift(-horizon).div(close).sub(1)
                ordered[f"outcome_session_{horizon}d"] = ordered["session"].shift(-horizon)
            ordered["ticker"] = ticker
            members = universe.loc[universe["ticker"].eq(ticker), ["session", "ticker"]]
            rows.append(
                ordered.drop(columns="adjusted_close").merge(
                    members,
                    on=["session", "ticker"],
                    how="inner",
                    validate="one_to_one",
                )
            )
        result = pd.concat(rows, ignore_index=True).sort_values(
            ["session", "ticker"], kind="stable"
        )
        return result.reset_index(drop=True)

    @staticmethod
    def _eligible_sessions(
        expected_sessions: tuple[date, ...],
        universe: pd.DataFrame,
        forward_returns: pd.DataFrame,
    ) -> tuple[date, ...]:
        required_columns = {"session", "ticker", "outcome_session_60d"}
        if not required_columns <= set(forward_returns) or not {"session", "ticker"} <= set(
            universe
        ):
            raise ValueError("forward-return eligibility identity is invalid")
        if (
            universe.duplicated(["session", "ticker"]).any()
            or forward_returns.duplicated(["session", "ticker"]).any()
        ):
            raise ValueError("forward-return eligibility keys are invalid")
        universe_by_session = {
            session: tuple(sorted(group["ticker"].astype(str)))
            for session, group in universe.groupby("session", sort=False)
        }
        returns_by_session = {
            session: group.set_index("ticker", verify_integrity=True)
            for session, group in forward_returns.groupby("session", sort=False)
        }
        eligible: list[date] = []
        for index, session in enumerate(expected_sessions):
            if index + 60 >= len(expected_sessions):
                continue
            expected_tickers = universe_by_session.get(session, ())
            returns = returns_by_session.get(session)
            if (
                not expected_tickers
                or returns is None
                or tuple(sorted(returns.index.astype(str))) != expected_tickers
            ):
                continue
            if returns["outcome_session_60d"].ne(expected_sessions[index + 60]).any():
                continue
            eligible.append(session)
        return tuple(eligible)

    @staticmethod
    def _complete_price_sessions(
        features: pd.DataFrame,
        universe: pd.DataFrame,
        *,
        allowed_sessions: tuple[date, ...] | None = None,
    ) -> int:
        required = ("open", "high", "low", "adjusted_close", "volume")
        if features.empty or universe.empty or not set(required) <= set(features):
            return 0
        expected = universe[["session", "ticker"]]
        if allowed_sessions is not None:
            expected = expected.loc[expected["session"].isin(allowed_sessions)]
        grid = expected.merge(
            features[["session", "ticker", *required]],
            on=["session", "ticker"],
            how="left",
            validate="one_to_one",
        )
        complete = grid[list(required)].notna().all(axis=1).groupby(grid["session"]).all()
        return int(complete.sum())

    @staticmethod
    def _complete_market_sessions(
        market: pd.DataFrame | None,
        recipe: FactorRecipe,
        *,
        allowed_sessions: tuple[date, ...] | None = None,
    ) -> int | None:
        if FactorSource.MARKET not in recipe.source_dependencies:
            return None
        if market is None or market.empty or not {"session", "series", "value"} <= set(market):
            return 0
        frame = market[["session", "series", "value"]].copy(deep=True)
        frame["session"] = pd.to_datetime(frame["session"], errors="raise").dt.date
        if allowed_sessions is not None:
            frame = frame.loc[frame["session"].isin(allowed_sessions)]
        frame["series"] = frame["series"].astype(str)
        if frame.duplicated(["session", "series"]).any():
            raise ValueError("duplicate market keys")
        _validate_finite(frame, ("value",))
        required_features = {
            column.removeprefix("market_")
            for column in _expression_columns(recipe.expression)
            if column.startswith("market_")
        }
        if required_features:
            frame = frame.loc[frame["series"].map(_snake).isin(required_features)]
            counts = frame.groupby("session")["series"].apply(
                lambda values: len({_snake(value) for value in values}) == len(required_features)
            )
            return int(counts.sum())
        valid = pd.to_numeric(frame["value"], errors="coerce").map(math.isfinite)
        return int(valid.groupby(frame["session"]).all().sum())

    @staticmethod
    def _coverage(
        recipe: FactorRecipe,
        features: pd.DataFrame,
        facts: pd.DataFrame | None,
        *,
        news_sessions: int | None,
        news_clusters: int | None,
        development_sessions: tuple[date, ...],
        universe: pd.DataFrame | None = None,
        price_source_sessions: int | None = None,
        market_source_sessions: int | None = None,
    ) -> CoverageReport:
        sources = tuple(source.value for source in recipe.source_dependencies)
        expression_columns = _expression_columns(recipe.expression)
        if universe is None:
            tickers = tuple(sorted(features["ticker"].unique())) if "ticker" in features else ()
            expected = pd.DataFrame(
                [
                    {"session": session, "ticker": ticker}
                    for session in development_sessions
                    for ticker in tickers
                ],
                columns=["session", "ticker"],
            )
        else:
            expected = universe.loc[
                universe["session"].isin(development_sessions), ["session", "ticker"]
            ].copy()
        if expected.duplicated(["session", "ticker"]).any():
            raise ValueError("coverage universe contains duplicate keys")
        selected_columns = [column for column in expression_columns if column in features]
        available = features[["session", "ticker", *selected_columns]].copy()
        if available.duplicated(["session", "ticker"]).any():
            raise ValueError("coverage features contain duplicate keys")
        grid = expected.merge(
            available,
            on=["session", "ticker"],
            how="left",
            validate="one_to_one",
        )
        missing: dict[str, float | None] = {}
        for column in expression_columns:
            missing[column] = None if column not in grid else float(grid[column].isna().mean())
        present_columns = [column for column in expression_columns if column in grid]
        if not present_columns or grid.empty:
            median_coverage = None
            folds: tuple[float | None, ...] = (None,) * 5
        else:
            row_available = grid[present_columns].notna().all(axis=1)
            per_session = (
                row_available.groupby(grid["session"])
                .mean()
                .reindex(development_sessions, fill_value=0.0)
            )
            median_coverage = float(per_session.median()) if not per_session.empty else None
            fold_values: list[float | None] = []
            for split in np.array_split(np.asarray(development_sessions, dtype=object), 5):
                selected = per_session.reindex(split, fill_value=0.0)
                fold_values.append(float(selected.mean()) if not selected.empty else None)
            folds = tuple(fold_values)
        available_folds = [value for value in folds if value is not None]
        minimum_fold = min(available_folds) if available_folds else None

        needs_price = bool(
            {FactorSource.PRICE_VOLUME, FactorSource.MARKET}.intersection(
                recipe.source_dependencies
            )
        )
        inferred_sessions = int(grid["session"].nunique()) if not grid.empty else 0
        price_sessions = price_source_sessions
        if FactorSource.PRICE_VOLUME in recipe.source_dependencies and price_sessions is None:
            price_sessions = inferred_sessions
        if FactorSource.MARKET in recipe.source_dependencies and market_source_sessions is None:
            market_source_sessions = inferred_sessions
        relevant_session_counts = [
            value
            for source, value in (
                (FactorSource.PRICE_VOLUME, price_sessions),
                (FactorSource.MARKET, market_source_sessions),
            )
            if source in recipe.source_dependencies and value is not None
        ]
        price_market_sessions = min(relevant_session_counts) if relevant_session_counts else None
        sec_quarters: int | None = None
        if FactorSource.SEC in recipe.source_dependencies:
            derived_sec_columns = tuple(
                column for column in expression_columns if column in SEC_FOUR_FACTOR_COLUMNS
            )
            referenced = {
                column.removeprefix("sec_")
                for column in expression_columns
                if column.startswith("sec_") and column not in SEC_FOUR_FACTOR_COLUMNS
            }
            coverage_facts = (
                facts if facts is not None and "tag" in facts else pd.DataFrame({"tag": []})
            )
            if derived_sec_columns:
                referenced.update(
                    _snake(tag)
                    for tag in sec_factor_required_tags(coverage_facts, derived_sec_columns)
                )
            applicable_tickers = tuple(sorted(expected["ticker"].unique()))
            counts: list[int] = []
            visible_facts = facts.copy(deep=True) if facts is not None else pd.DataFrame()
            required_fact_columns = {
                "ticker",
                "tag",
                "fiscal_year",
                "fiscal_period",
                "form",
                "available_at",
            }
            if not visible_facts.empty and required_fact_columns <= set(visible_facts):
                visible_facts["feature_tag"] = visible_facts["tag"].map(_snake)
                visible_facts = visible_facts.loc[visible_facts["feature_tag"].isin(referenced)]
            else:
                visible_facts = pd.DataFrame(columns=[*required_fact_columns, "feature_tag"])
            if "decision_at" in features and not features.empty and not visible_facts.empty:
                visible_facts["available_at"] = _datetime_series(visible_facts, "available_at")
                latest_decision = _datetime_series(features, "decision_at").max()
                visible_facts = visible_facts.loc[visible_facts["available_at"].le(latest_decision)]
            if not visible_facts.empty:
                base_form = visible_facts["form"].astype(str).str.removesuffix("/A")
                period = visible_facts["fiscal_period"].astype(str)
                valid = ((period.isin({"Q1", "Q2", "Q3"})) & base_form.eq("10-Q")) | (
                    period.eq("Q4") & base_form.eq("10-K")
                )
                visible_facts = visible_facts.loc[valid]
            for ticker in applicable_tickers:
                for tag in referenced:
                    rows = visible_facts.loc[
                        visible_facts["ticker"].astype(str).eq(ticker)
                        & visible_facts["feature_tag"].eq(tag)
                    ]
                    counts.append(len(rows[["fiscal_year", "fiscal_period"]].drop_duplicates()))
            sec_quarters = min(counts) if counts else 0
        source_qualified: dict[str, bool | None] = {}
        for source in recipe.source_dependencies:
            if source in {FactorSource.PRICE_VOLUME, FactorSource.MARKET}:
                source_sessions = (
                    price_sessions
                    if source is FactorSource.PRICE_VOLUME
                    else market_source_sessions
                )
                source_qualified[source.value] = (
                    None
                    if source_sessions is None
                    else source_sessions >= FACTOR_PROMOTION_V1.minimum_price_market_sessions
                )
            elif source is FactorSource.SEC:
                source_qualified[source.value] = (
                    None
                    if sec_quarters is None
                    else sec_quarters >= FACTOR_PROMOTION_V1.minimum_sec_quarters
                )
            else:
                source_qualified[source.value] = (
                    None
                    if news_sessions is None or news_clusters is None
                    else news_sessions >= FACTOR_PROMOTION_V1.minimum_news_sessions
                    and news_clusters >= FACTOR_PROMOTION_V1.minimum_news_clusters
                )
        coverage_qualified = (
            median_coverage is not None
            and minimum_fold is not None
            and median_coverage >= FACTOR_PROMOTION_V1.minimum_median_coverage
            and minimum_fold >= FACTOR_PROMOTION_V1.minimum_fold_coverage
        )
        qualified = coverage_qualified and all(value is True for value in source_qualified.values())
        return CoverageReport(
            applicable_sources=sources,
            price_market_sessions=price_market_sessions if needs_price else None,
            sec_quarters=sec_quarters,
            news_sessions=news_sessions,
            news_clusters=news_clusters,
            median_coverage=median_coverage,
            fold_coverages=folds,
            minimum_fold_coverage=minimum_fold,
            source_qualified=source_qualified,
            missing_by_feature=missing,
            qualified=qualified,
        )


__all__ = ["CoverageReport", "PointInTimePanelBuilder", "ResearchPanel"]
