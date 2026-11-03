from __future__ import annotations

import copy
import json
import math
import re
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

import exchange_calendars as xcals
import numpy as np
import pandas as pd

from us_stock_quant.application.sec_factor_research import (
    SEC_FOUR_FACTOR_COLUMNS,
    materialize_sec_four_factors,
    sec_factor_requirement_tag_groups,
)
from us_stock_quant.domain.market_evidence import (
    DUAL_SOURCE_CORPORATE_ACTION_SOURCE,
    FORMAL_CORPORATE_ACTION_SOURCE,
    LEGACY_CORPORATE_ACTION_SOURCE,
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
_SEC_COLUMNS_WITH_CIK = ("ticker", "cik", *_SEC_COLUMNS[1:])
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
    factor_to_strategy_embargo_sessions: tuple[date, ...]
    strategy_holdout_sessions: tuple[date, ...]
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
        factor_to_strategy_embargo_sessions: tuple[date, ...] = (),
        strategy_holdout_sessions: tuple[date, ...] = (),
    ) -> None:
        if _SHA256.fullmatch(manifest_checksum) is None:
            raise ValueError("manifest checksum must be a canonical SHA-256 checksum")
        materialized_manifest = dict(manifest)
        if canonical_checksum(materialized_manifest) != manifest_checksum:
            raise ValueError("manifest checksum does not match its canonical content")
        agent_visible = materialized_manifest.get("agent_visible")
        if type(agent_visible) is not bool:
            raise ValueError("manifest authority is invalid")
        schema_version = materialized_manifest.get("schema_version")
        if schema_version not in {1, 2}:
            raise ValueError("manifest authority schema version is invalid")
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
        if schema_version == 2:
            expected_manifest_keys.add("view")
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
        if schema_version == 1:
            expected_partition_keys = (
                {"development_sessions"}
                if agent_visible
                else {"development_sessions", "holdout_sessions"}
            )
            panel_view = PanelView.AGENT if agent_visible else PanelView.FACTOR_JUDGE
        else:
            try:
                panel_view = PanelView(materialized_manifest.get("view"))
            except ValueError as error:
                raise ValueError("manifest panel view is invalid") from error
            if agent_visible is not (panel_view is PanelView.AGENT):
                raise ValueError("manifest panel visibility conflicts with its view")
            expected_partition_keys = {
                PanelView.AGENT: {"development_sessions"},
                PanelView.FACTOR_JUDGE: {
                    "development_sessions",
                    "holdout_sessions",
                    "factor_to_strategy_embargo_sessions",
                },
                PanelView.STRATEGY_BACKTEST: {
                    "development_sessions",
                    "holdout_sessions",
                    "factor_to_strategy_embargo_sessions",
                    "strategy_holdout_sessions",
                },
            }[panel_view]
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
        manifest_embargo: tuple[date, ...] = ()
        manifest_strategy_holdout: tuple[date, ...] = ()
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
            if schema_version == 2:
                manifest_embargo = partition_sessions("factor_to_strategy_embargo_sessions")
                if len(manifest_embargo) != FACTOR_PROMOTION_V1.purge_sessions:
                    raise ValueError("factor-to-strategy embargo does not match policy")
                if tuple(factor_to_strategy_embargo_sessions) != manifest_embargo:
                    raise ValueError("factor-to-strategy embargo is stale")
                if panel_view is PanelView.STRATEGY_BACKTEST:
                    manifest_strategy_holdout = partition_sessions("strategy_holdout_sessions")
                    if (
                        len(manifest_strategy_holdout)
                        != FACTOR_PROMOTION_V1.strategy_holdout_sessions
                        or tuple(strategy_holdout_sessions) != manifest_strategy_holdout
                    ):
                        raise ValueError("strategy outer holdout is stale")
                    expected_visible += manifest_strategy_holdout
                elif strategy_holdout_sessions:
                    raise ValueError("factor Judge received strategy outer holdout")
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
            if (
                schema_version == 2
                and panel_view is PanelView.FACTOR_JUDGE
                and not outcomes <= set(manifest_development + manifest_holdout + manifest_embargo)
            ):
                raise ValueError("factor outcome reaches the strategy outer holdout")
        object.__setattr__(self, "factor_version_id", factor_version_id)
        object.__setattr__(self, "context_snapshot_id", context_snapshot_id)
        object.__setattr__(self, "_features", _deep_frame(features))
        object.__setattr__(self, "_forward_returns", _deep_frame(forward_returns))
        object.__setattr__(self, "_universe", _deep_frame(universe))
        object.__setattr__(self, "coverage", coverage)
        object.__setattr__(self, "manifest_checksum", manifest_checksum)
        object.__setattr__(self, "development_sessions", tuple(development_sessions))
        object.__setattr__(self, "holdout_sessions", tuple(holdout_sessions))
        object.__setattr__(
            self,
            "factor_to_strategy_embargo_sessions",
            tuple(factor_to_strategy_embargo_sessions),
        )
        object.__setattr__(self, "strategy_holdout_sessions", tuple(strategy_holdout_sessions))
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


@dataclass(frozen=True, slots=True)
class _PanelBase:
    context_snapshot_id: str
    context_checksum: str
    expected_sessions: tuple[date, ...]
    context_inputs: Mapping[str, dict[str, Any]]
    price_features: pd.DataFrame
    forward_returns: pd.DataFrame
    universe: pd.DataFrame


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


def _optional_cik_series(frame: pd.DataFrame, column: str = "cik") -> pd.Series:
    if column not in frame:
        raise ValueError(f"{column} is required")
    normalized: list[int | None] = []
    for value in frame[column]:
        if value is None or pd.isna(value):
            normalized.append(None)
            continue
        if isinstance(value, bool):
            raise ValueError("CIK identity must be a positive integer or null")
        if isinstance(value, str):
            if not value.isdigit():
                raise ValueError("CIK identity must be a positive integer or null")
            cik = int(value)
        elif isinstance(value, (int, np.integer)):
            cik = int(value)
        elif isinstance(value, (float, np.floating)) and math.isfinite(float(value)):
            if not float(value).is_integer():
                raise ValueError("CIK identity must be a positive integer or null")
            cik = int(value)
        else:
            raise ValueError("CIK identity must be a positive integer or null")
        if cik <= 0:
            raise ValueError("CIK identity must be a positive integer or null")
        normalized.append(cik)
    return pd.Series(pd.array(normalized, dtype="Int64"), index=frame.index, name=column)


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
        self._cached_base: _PanelBase | None = None
        self._cached_panels: dict[tuple[str, str, PanelView, str], ResearchPanel] = {}
        self._cached_sec_materialization: tuple[tuple[str, str], pd.DataFrame] | None = None

    def build(
        self,
        factor_version_id: str,
        context_snapshot_id: str,
        *,
        agent_visible: bool | None = None,
        view: PanelView | None = None,
    ) -> ResearchPanel:
        if view is None:
            if type(agent_visible) is not bool:
                raise ValueError("agent_visible must be boolean when panel view is omitted")
            view = PanelView.AGENT if agent_visible else PanelView.FACTOR_JUDGE
        elif not isinstance(view, PanelView):
            raise ValueError("research panel view is invalid")
        elif agent_visible is not None and agent_visible is not (view is PanelView.AGENT):
            raise ValueError("research panel visibility conflicts with its view")
        agent_visible = view is PanelView.AGENT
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
        market_data = context.get("market_data")
        three_layer = isinstance(market_data, dict) and isinstance(
            market_data.get("partitions"), dict
        )
        if view is PanelView.STRATEGY_BACKTEST and not three_layer:
            raise ValueError("research context has no independent strategy outer holdout")
        if (
            three_layer
            and view is not PanelView.AGENT
            and market_data.get("risk_exposure_manifest") != "risk-exposures.csv"
        ):
            raise ValueError("Judge panel requires frozen risk exposure evidence")
        mode = self._mode(context)
        required_names = {"universe_history"}
        if FactorSource.MARKET in recipe.source_dependencies:
            required_names.add("market")
        if FactorSource.SEC in recipe.source_dependencies:
            required_names.add(self._sec_source_name(recipe))
        source_manifest, validated_frames = self._source_manifest(
            mode, str(context["snapshot_id"]), context, required_names
        )
        cache_key = self._panel_cache_key(context_row, recipe, view=view)
        cached_panel = self._cached_panels.get(cache_key)
        if cached_panel is not None:
            self._verify_context_files(context_row, context)
            if (
                cached_panel.factor_version_id == factor_version_id
                and cached_panel.manifest.get("factor_code_checksum") == factor.code_checksum
            ):
                return cached_panel
            coverage = cached_panel.coverage
            if self._is_price_market_recipe(recipe):
                source_frames, _ = self._source_frames(
                    source_manifest,
                    recipe,
                    validated_frames,
                )
                coverage = self._coverage(
                    recipe,
                    cached_panel._features,
                    None,
                    news_sessions=None,
                    news_clusters=None,
                    development_sessions=cached_panel.development_sessions,
                    universe=cached_panel._universe,
                    price_source_sessions=self._complete_price_sessions(
                        cached_panel._features,
                        cached_panel._universe,
                        allowed_sessions=cached_panel.development_sessions,
                    ),
                    market_source_sessions=self._complete_market_sessions(
                        source_frames.get("market"),
                        recipe,
                        allowed_sessions=cached_panel.development_sessions,
                    ),
                )
            return self._rebind_cached_panel(
                cached_panel,
                factor_version_id=factor_version_id,
                factor_code_checksum=factor.code_checksum,
                coverage=coverage,
            )

        source_frames, source_inputs = self._source_frames(
            source_manifest, recipe, validated_frames
        )
        cached_base = self._cached_base
        if cached_base is not None and (
            cached_base.context_snapshot_id,
            cached_base.context_checksum,
        ) == (context_row.id, context_row.checksum):
            self._verify_context_files(context_row, context)
            expected_sessions = cached_base.expected_sessions
            context_inputs = copy.deepcopy(dict(cached_base.context_inputs))
            universe = cached_base.universe
            features = cached_base.price_features
            forward_returns = cached_base.forward_returns
        else:
            prices, benchmark, expected_sessions, context_inputs, frozen_universe = (
                self._context_prices(context_row, context)
            )
            universe = (
                frozen_universe
                if frozen_universe is not None
                else self._universe(
                    prices,
                    source_frames.get("universe_history"),
                    sessions=expected_sessions,
                )
            )
            features = self._price_features(prices, universe, benchmark)
            forward_returns = self._forward_returns(prices, universe)
            self._cached_base = _PanelBase(
                context_snapshot_id=context_row.id,
                context_checksum=context_row.checksum,
                expected_sessions=expected_sessions,
                context_inputs=copy.deepcopy(context_inputs),
                price_features=features,
                forward_returns=forward_returns,
                universe=universe,
            )
        features = self._market_features(features, source_frames.get("market"))
        features = self._sec_features(
            features,
            source_frames.get("sec_facts"),
            recipe,
            cache_identity=(context_row.id, context_row.checksum),
        )
        # File identities are always checked by _context_prices. Unrelated news
        # semantics must not become an undeclared dependency of price/SEC factors.
        frozen_news = (
            self._context_news_evidence(context_row, context)
            if FactorSource.NEWS_AI in recipe.source_dependencies
            else None
        )
        features, news_evidence = self._news_features(features, frozen_news)
        eligible_sessions = self._eligible_sessions(expected_sessions, universe, forward_returns)
        embargo: tuple[date, ...] = ()
        strategy_holdout: tuple[date, ...] = ()
        if three_layer:
            partitions = split_research_sessions(expected_sessions)
            expected_partition_json = {
                "warmup_sessions": [
                    session.isoformat()
                    for session in expected_sessions[
                        : -len(
                            partitions.development
                            + partitions.factor_holdout
                            + partitions.factor_to_strategy_embargo
                            + partitions.strategy_holdout
                        )
                    ]
                ],
                "development_sessions": [session.isoformat() for session in partitions.development],
                "factor_holdout_sessions": [
                    session.isoformat() for session in partitions.factor_holdout
                ],
                "factor_to_strategy_embargo_sessions": [
                    session.isoformat() for session in partitions.factor_to_strategy_embargo
                ],
                "strategy_holdout_sessions": [
                    session.isoformat() for session in partitions.strategy_holdout
                ],
            }
            assert isinstance(market_data, dict)
            if market_data.get("partitions") != expected_partition_json:
                raise ValueError("context three-layer partition authority is invalid")
            development = partitions.development
            holdout = partitions.factor_holdout
            embargo = partitions.factor_to_strategy_embargo
            strategy_holdout = partitions.strategy_holdout
            if not set(development + holdout) <= set(eligible_sessions):
                raise ValueError("factor research history is not outcome-complete")
            panel_sessions = (
                partitions.visible(view)
                if view is not PanelView.FACTOR_JUDGE
                else development + holdout
            )
        else:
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
        visible_strategy_holdout: tuple[date, ...] = ()
        if view is PanelView.AGENT:
            first_holdout = holdout[0]
            features = features.loc[features["session"].isin(development)].reset_index(drop=True)
            universe = universe.loc[universe["session"].isin(development)].reset_index(drop=True)
            forward_returns = forward_returns.loc[
                forward_returns["outcome_session_60d"].lt(first_holdout)
            ].reset_index(drop=True)
            visible_holdout = ()
        else:
            visible_holdout = holdout
            if view is PanelView.FACTOR_JUDGE and embargo:
                forward_returns = forward_returns.loc[
                    forward_returns["outcome_session_60d"].le(embargo[-1])
                ].reset_index(drop=True)
            elif view is PanelView.STRATEGY_BACKTEST:
                visible_strategy_holdout = strategy_holdout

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
            "schema_version": 2 if three_layer else 1,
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
        if three_layer:
            manifest["view"] = view.value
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
            if three_layer:
                manifest["partitions"]["factor_to_strategy_embargo_sessions"] = [
                    session.isoformat() for session in embargo
                ]
                if view is PanelView.STRATEGY_BACKTEST:
                    manifest["partitions"]["strategy_holdout_sessions"] = [
                        session.isoformat() for session in strategy_holdout
                    ]
        manifest_checksum = canonical_checksum(manifest)
        panel = ResearchPanel(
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
            factor_to_strategy_embargo_sessions=embargo if not agent_visible else (),
            strategy_holdout_sessions=visible_strategy_holdout,
        )
        self._remember_panel(cache_key, panel)
        return panel

    @staticmethod
    def _panel_cache_key(
        context: ResearchContextSnapshotORM,
        recipe: FactorRecipe,
        *,
        view: PanelView,
    ) -> tuple[str, str, PanelView, str]:
        identity = (
            "price-market-base:" + ",".join(source.value for source in recipe.source_dependencies)
            if PointInTimePanelBuilder._is_price_market_recipe(recipe)
            else canonical_checksum(recipe.to_json())
        )
        return (context.id, context.checksum, view, identity)

    @staticmethod
    def _is_price_market_recipe(recipe: FactorRecipe) -> bool:
        dependencies = set(recipe.source_dependencies)
        return FactorSource.PRICE_VOLUME in dependencies and dependencies <= {
            FactorSource.PRICE_VOLUME,
            FactorSource.MARKET,
        }

    def _remember_panel(
        self,
        key: tuple[str, str, PanelView, str],
        panel: ResearchPanel,
    ) -> None:
        if key not in self._cached_panels and len(self._cached_panels) >= 4:
            self._cached_panels.pop(next(iter(self._cached_panels)))
        self._cached_panels[key] = panel

    @staticmethod
    def _rebind_cached_panel(
        panel: ResearchPanel,
        *,
        factor_version_id: str,
        factor_code_checksum: str,
        coverage: CoverageReport,
    ) -> ResearchPanel:
        manifest = copy.deepcopy(dict(panel._manifest))
        manifest["factor_version_id"] = factor_version_id
        manifest["factor_code_checksum"] = factor_code_checksum
        manifest["coverage"] = _coverage_identity(coverage)
        return ResearchPanel(
            factor_version_id=factor_version_id,
            context_snapshot_id=panel.context_snapshot_id,
            features=panel._features,
            forward_returns=panel._forward_returns,
            universe=panel._universe,
            coverage=coverage,
            manifest_checksum=canonical_checksum(manifest),
            development_sessions=panel.development_sessions,
            holdout_sessions=panel.holdout_sessions,
            manifest=manifest,
            factor_to_strategy_embargo_sessions=panel.factor_to_strategy_embargo_sessions,
            strategy_holdout_sessions=panel.strategy_holdout_sessions,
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
        if "sec_factor_facts" in required_names and "sec_factor_facts" not in available:
            required_names = (required_names - {"sec_factor_facts"}) | {"sec_facts"}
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
    ) -> tuple[
        pd.DataFrame,
        pd.Series,
        tuple[date, ...],
        dict[str, dict[str, Any]],
        pd.DataFrame | None,
    ]:
        verified_records = self._verify_context_files(row, context)
        frames: list[pd.DataFrame] = []
        benchmark: pd.DataFrame | None = None
        inputs: dict[str, dict[str, Any]] = {}
        corporate_action_payload: dict[str, Any] | None = None
        membership_payload: dict[str, Any] | None = None
        risk_exposures: pd.DataFrame | None = None
        security_identities: pd.DataFrame | None = None
        for record, path in verified_records:
            relative = record["path"]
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
            elif relative == "development-membership.json":
                membership_payload = _json_with_unique_keys(path)
                membership_rows = membership_payload.get("membership")
                if not isinstance(membership_rows, list) or len(membership_rows) != record["rows"]:
                    raise ValueError("context membership row count mismatch")
                inputs["context:development-membership.json"] = {
                    "path": relative,
                    "rows": record["rows"],
                    "bytes": record["bytes"],
                    "sha256": record["sha256"],
                    "schema": {
                        "schema_version": "integer",
                        "calendar": "XNYS",
                        "asset_union": "sorted-ticker[]",
                        "membership": "exact-session-membership[]",
                    },
                }
            elif relative == "risk-exposures.csv":
                risk_exposures = pd.read_csv(path)
                legacy_risk_columns = {
                    "date",
                    "ticker",
                    "sector",
                    "market_cap",
                    "market_cap_available_at",
                    "market_cap_period_end",
                    "market_cap_accession",
                }
                if frozenset(risk_exposures) not in {
                    frozenset(legacy_risk_columns),
                    frozenset(legacy_risk_columns | {"cik"}),
                }:
                    raise ValueError("context risk exposure schema is invalid")
                if len(risk_exposures) != record["rows"]:
                    raise ValueError("context risk exposure row count mismatch")
                inputs["context:risk-exposures.csv"] = {
                    "path": relative,
                    "rows": record["rows"],
                    "bytes": record["bytes"],
                    "sha256": record["sha256"],
                    "schema": _frame_schema(risk_exposures),
                }
            elif relative == "security-identities.csv":
                security_identities = pd.read_csv(path, dtype={"cik": "string"})
                if set(security_identities) != {"date", "ticker", "cik"}:
                    raise ValueError("context security identity schema is invalid")
                if len(security_identities) != record["rows"]:
                    raise ValueError("context security identity row count mismatch")
                security_identities["session"] = pd.to_datetime(
                    security_identities.pop("date"), errors="raise"
                ).dt.date
                security_identities["ticker"] = (
                    security_identities["ticker"].astype(str).str.strip().str.upper()
                )
                security_identities["cik"] = _optional_cik_series(security_identities)
                if (
                    security_identities.empty
                    or security_identities["ticker"].eq("").any()
                    or security_identities.duplicated(["session", "ticker"]).any()
                ):
                    raise ValueError("context security identity keys are invalid")
                inputs["context:security-identities.csv"] = {
                    "path": relative,
                    "rows": record["rows"],
                    "bytes": record["bytes"],
                    "sha256": record["sha256"],
                    "schema": _frame_schema(security_identities),
                }
            elif relative == "market-evidence/corporate-actions.json":
                corporate_action_payload = _json_with_unique_keys(path)
                actions = corporate_action_payload.get("actions")
                if not isinstance(actions, list) or len(actions) != record["rows"]:
                    raise ValueError("context corporate-action artifact is invalid")
                inputs["context:market-evidence/corporate-actions.json"] = {
                    "path": relative,
                    "rows": record["rows"],
                    "bytes": record["bytes"],
                    "sha256": record["sha256"],
                    "schema": {
                        "schema_version": "integer",
                        "source": "fixed-corporate-action-authority",
                        "actions": "exact-event-evidence[]",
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
            or not isinstance(expected_values, list)
            or not expected_values
            or not all(type(value) is str for value in expected_values)
        ):
            raise ValueError("context expected-session evidence is invalid")
        risk_manifest = market_data.get("risk_exposure_manifest")
        if risk_manifest is not None:
            if risk_manifest != "risk-exposures.csv" or risk_exposures is None:
                raise ValueError("context risk exposure authority is incomplete")
        elif risk_exposures is not None:
            raise ValueError("context risk exposure authority is unbound")
        security_identity_manifest = market_data.get("security_identity_manifest")
        if security_identity_manifest is not None:
            if (
                security_identity_manifest != "security-identities.csv"
                or security_identities is None
            ):
                raise ValueError("context security identity authority is incomplete")
        elif security_identities is not None:
            raise ValueError("context security identity authority is unbound")
        if risk_exposures is not None and ("cik" in risk_exposures) is not (
            security_identity_manifest is not None
        ):
            raise ValueError("context risk exposure CIK authority is incomplete")
        self._validate_corporate_action_evidence(
            market_data.get("corporate_action_evidence"),
            corporate_action_payload,
            market_data=market_data,
        )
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
        if security_identities is not None:
            price_keys = set(prices[["session", "ticker"]].itertuples(index=False, name=None))
            identity_keys = set(
                security_identities[["session", "ticker"]].itertuples(index=False, name=None)
            )
            if identity_keys != price_keys:
                raise ValueError("context security identity grid is incomplete")
            prices = prices.merge(
                security_identities,
                on=["session", "ticker"],
                how="left",
                validate="one_to_one",
            )
        context_schema = {
            "ticker": "string",
            "session": "date",
            "open": "finite-positive",
            "high": "finite-positive",
            "low": "finite-positive",
            "close": "finite-positive-raw-tradeable",
            "adjusted_close": "finite-positive",
            "volume": "finite-nonnegative",
            **({"cik": "positive-integer-or-null"} if "cik" in prices else {}),
        }
        inputs["context"] = {
            "sha256": row.checksum,
            "schema": context_schema,
        }
        frozen_universe = self._frozen_context_universe(
            context,
            membership_payload,
            expected_sessions,
            prices,
        )
        if risk_exposures is not None:
            risk_exposures["session"] = pd.to_datetime(
                risk_exposures.pop("date"), errors="raise"
            ).dt.date
            risk_exposures["ticker"] = risk_exposures["ticker"].astype(str).str.upper()
            if "cik" in risk_exposures:
                risk_exposures["cik"] = _optional_cik_series(risk_exposures)
            if (
                risk_exposures.duplicated(["session", "ticker"]).any()
                or risk_exposures["sector"].isna().any()
                or risk_exposures["sector"].astype(str).str.strip().eq("").any()
            ):
                raise ValueError("context risk exposure keys are invalid")
            risk_exposures["market_cap"] = pd.to_numeric(
                risk_exposures["market_cap"], errors="coerce"
            )
            finite_market_caps = risk_exposures["market_cap"].dropna()
            if (
                not np.isfinite(finite_market_caps.to_numpy(dtype=float)).all()
                or finite_market_caps.le(0).any()
            ):
                raise ValueError("context market-cap exposure is invalid")
            available_at = pd.to_datetime(
                risk_exposures["market_cap_available_at"], utc=True, errors="coerce"
            )
            period_end = pd.to_datetime(
                risk_exposures["market_cap_period_end"], errors="coerce"
            ).dt.date
            has_market_cap = risk_exposures["market_cap"].notna()
            decision_at = risk_exposures["session"].map(lambda session: self._decision_at(session))
            if (
                available_at.loc[has_market_cap].isna().any()
                or period_end.loc[has_market_cap].isna().any()
                or risk_exposures.loc[has_market_cap, "market_cap_accession"]
                .astype(str)
                .str.strip()
                .isin({"", "[]", "nan"})
                .any()
                or (available_at.loc[has_market_cap] > decision_at.loc[has_market_cap]).any()
                or (
                    period_end.loc[has_market_cap] > risk_exposures.loc[has_market_cap, "session"]
                ).any()
            ):
                raise ValueError("context market-cap exposure is not point-in-time causal")
            risk_exposures["market_cap_available_at"] = available_at
            risk_exposures["market_cap_period_end"] = period_end
            expected_risk_keys = set(
                (
                    frozen_universe
                    if frozen_universe is not None
                    else prices[["session", "ticker"]]
                ).itertuples(index=False, name=None)
            )
            observed_risk_keys = set(
                risk_exposures[["session", "ticker"]].itertuples(index=False, name=None)
            )
            if observed_risk_keys != expected_risk_keys:
                raise ValueError("context risk exposure grid is incomplete")
            if "cik" in risk_exposures:
                expected_ciks = prices[["session", "ticker", "cik"]]
                observed_ciks = risk_exposures[["session", "ticker", "cik"]]
                identity_check = observed_ciks.merge(
                    expected_ciks,
                    on=["session", "ticker"],
                    how="left",
                    validate="one_to_one",
                    suffixes=("_risk", "_price"),
                )
                same_cik = identity_check["cik_risk"].eq(identity_check["cik_price"]) | (
                    identity_check["cik_risk"].isna() & identity_check["cik_price"].isna()
                )
                if not same_cik.all():
                    raise ValueError("context risk exposure CIK identity disagrees")
                risk_exposures = risk_exposures.drop(columns="cik")
            prices = prices.merge(
                risk_exposures,
                on=["session", "ticker"],
                how="left",
                validate="one_to_one",
            )
        return (
            prices.sort_values(["session", "ticker"], kind="stable"),
            benchmark_close,
            expected_sessions,
            inputs,
            frozen_universe,
        )

    @staticmethod
    def _frozen_context_universe(
        context: Mapping[str, Any],
        membership: Mapping[str, Any] | None,
        sessions: tuple[date, ...],
        prices: pd.DataFrame,
    ) -> pd.DataFrame | None:
        market_data = context.get("market_data")
        manifest_name = (
            market_data.get("membership_manifest") if isinstance(market_data, dict) else None
        )
        if manifest_name is None and membership is None:
            return None
        if manifest_name != "development-membership.json" or membership is None:
            raise ValueError("context membership authority is incomplete")
        common_keys = {
            "schema_version",
            "calendar",
            "first_session",
            "last_session",
            "asset_union",
            "membership",
        }
        schema_version = membership.get("schema_version")
        if schema_version == 1:
            expected_keys = common_keys
        elif schema_version == 2:
            expected_keys = common_keys | {"selection"}
            if not isinstance(membership.get("selection"), dict):
                raise ValueError("context membership selection is invalid")
        elif schema_version == 3:
            expected_keys = common_keys | {"selection", "partitions"}
            if not isinstance(membership.get("selection"), dict) or membership.get(
                "partitions"
            ) != market_data.get("partitions"):
                raise ValueError("context membership partition identity is invalid")
        else:
            raise ValueError("context membership schema is invalid")
        symbols = market_data.get("symbols")
        prediction_assets = market_data.get("prediction_assets")
        if (
            set(membership) != expected_keys
            or membership.get("calendar") != "XNYS"
            or membership.get("first_session") != sessions[0].isoformat()
            or membership.get("last_session") != sessions[-1].isoformat()
            or not isinstance(symbols, list)
            or not symbols
            or symbols != sorted(set(symbols))
            or prediction_assets != symbols
            or membership.get("asset_union") != symbols
        ):
            raise ValueError("context membership manifest is invalid")
        raw_rows = membership.get("membership")
        if not isinstance(raw_rows, list) or len(raw_rows) != len(sessions):
            raise ValueError("context membership axis is invalid")
        rows: list[dict[str, Any]] = []
        observed_union: set[str] = set()
        for session, item in zip(sessions, raw_rows, strict=True):
            if not isinstance(item, dict) or set(item) != {"session", "symbols"}:
                raise ValueError("context membership row is invalid")
            members = item.get("symbols")
            if (
                item.get("session") != session.isoformat()
                or not isinstance(members, list)
                or not members
                or members != sorted(set(members))
                or not set(members) <= set(symbols)
            ):
                raise ValueError("context membership row is invalid")
            observed_union.update(members)
            rows.extend({"session": session, "ticker": ticker} for ticker in members)
        if sorted(observed_union) != symbols:
            raise ValueError("context membership asset union is invalid")
        universe = pd.DataFrame(rows, columns=["session", "ticker"])
        price_keys = set(prices[["session", "ticker"]].itertuples(index=False, name=None))
        universe_keys = set(universe.itertuples(index=False, name=None))
        if not universe_keys <= price_keys:
            raise ValueError("context membership and immutable prices disagree")
        return universe.sort_values(["session", "ticker"], kind="stable").reset_index(drop=True)

    def _verify_context_files(
        self,
        row: ResearchContextSnapshotORM,
        context: Mapping[str, Any],
    ) -> tuple[tuple[dict[str, Any], Path], ...]:
        manifest_path = _safe_path(self.context_root, row.relative_path)
        root = manifest_path.parent
        records = context.get("files")
        if not isinstance(records, list) or not records:
            raise ValueError("context file manifest is invalid")
        verified: list[tuple[dict[str, Any], Path]] = []
        seen_paths: set[str] = set()
        for record in records:
            if not isinstance(record, dict) or set(record) != {"path", "rows", "bytes", "sha256"}:
                raise ValueError("context file identity is invalid")
            relative = record["path"]
            if type(relative) is not str or relative in seen_paths:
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
            verified.append((record, path))
        return tuple(verified)

    @staticmethod
    def _validate_corporate_action_evidence(
        evidence: object,
        payload: Mapping[str, Any] | None,
        *,
        market_data: Mapping[str, Any],
    ) -> None:
        if not isinstance(evidence, dict):
            raise ValueError("context corporate-action evidence is invalid")
        if evidence.get("status") == "unavailable":
            allowed = {"status", "reason", "retryable"}
            reason = evidence.get("reason")
            retryable = evidence.get("retryable")
            if (
                not set(evidence) <= allowed
                or type(reason) is not str
                or not reason
                or ("retryable" in evidence and type(retryable) is not bool)
                or payload is not None
            ):
                raise ValueError("context corporate-action evidence is invalid")
            return
        exact_keys = {"status", "source", "artifact", "match_checksums", "receipt_ids"}
        if set(evidence) != exact_keys or evidence.get("status") != "complete":
            raise ValueError("context corporate-action evidence is invalid")
        source = evidence.get("source")
        matches = evidence.get("match_checksums")
        receipts = evidence.get("receipt_ids")
        expected_receipts = (
            2
            if source in {LEGACY_CORPORATE_ACTION_SOURCE, DUAL_SOURCE_CORPORATE_ACTION_SOURCE}
            else 1
        )
        if (
            source
            not in {
                LEGACY_CORPORATE_ACTION_SOURCE,
                FORMAL_CORPORATE_ACTION_SOURCE,
                DUAL_SOURCE_CORPORATE_ACTION_SOURCE,
            }
            or evidence.get("artifact") != "market-evidence/corporate-actions.json"
            or payload is None
            or not isinstance(matches, list)
            or not isinstance(receipts, list)
            or matches != sorted(matches)
            or receipts != sorted(receipts)
            or len(matches) != len(set(matches))
            or len(receipts) != expected_receipts
            or len(receipts) != len(set(receipts))
            or any(type(value) is not str or _SHA256.fullmatch(value) is None for value in matches)
            or any(type(value) is not str or _SHA256.fullmatch(value) is None for value in receipts)
            or payload.get("schema_version") != 1
            or payload.get("source") != source
            or payload.get("match_checksums") != matches
            or payload.get("receipt_ids") != receipts
            or not isinstance(payload.get("actions"), list)
            or len(payload["actions"]) != len(matches)
        ):
            raise ValueError("context corporate-action evidence is invalid")
        symbols = market_data.get("symbols")
        if symbols is not None and payload.get("symbols") != symbols:
            raise ValueError("context corporate-action evidence is invalid")
        first = market_data.get("first_session")
        last = market_data.get("last_session")
        if first is not None and payload.get("start") != first:
            raise ValueError("context corporate-action evidence is invalid")
        if last is not None and payload.get("end") != last:
            raise ValueError("context corporate-action evidence is invalid")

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
            required_names.add(self._sec_source_name(recipe, available=set(files)))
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
            logical_name = "sec_facts" if name == "sec_factor_facts" else name
            frames[logical_name] = frame
            inputs[name] = {
                "available": True,
                "path": files[name]["path"],
                "rows": files[name]["rows"],
                "sha256": files[name]["sha256"],
                "schema": _frame_schema(frame),
            }
        return frames, inputs

    @staticmethod
    def _sec_source_name(
        recipe: FactorRecipe,
        *,
        available: set[str] | None = None,
    ) -> str:
        expression_columns = {
            column for column in _expression_columns(recipe.expression) if column.startswith("sec_")
        }
        compact = bool(expression_columns) and expression_columns <= SEC_FOUR_FACTOR_COLUMNS
        if compact and (available is None or "sec_factor_facts" in available):
            return "sec_factor_facts"
        return "sec_facts"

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
            feature_columns = (
                "momentum_12_1",
                "momentum_6_1",
                "volatility_63d",
                "max_drawdown_252d",
                "beta_252d",
            )
            for column in feature_columns:
                ordered[column] = np.nan

            def calculate(target: pd.DataFrame, segment_index: pd.Index) -> None:
                close = (
                    target.loc[segment_index].set_index("session")["adjusted_close"].astype(float)
                )
                returns = close.pct_change(fill_method=None)
                benchmark_returns = benchmark_close.reindex(close.index).pct_change(
                    fill_method=None
                )
                target.loc[segment_index, "momentum_12_1"] = (
                    close.shift(21).div(close.shift(252)).sub(1).to_numpy()
                )
                target.loc[segment_index, "momentum_6_1"] = (
                    close.shift(21).div(close.shift(126)).sub(1).to_numpy()
                )
                target.loc[segment_index, "volatility_63d"] = (
                    returns.rolling(63, min_periods=63).std(ddof=1) * math.sqrt(252)
                ).to_numpy()
                target.loc[segment_index, "max_drawdown_252d"] = (
                    close.rolling(252, min_periods=252)
                    .apply(
                        lambda values: float(np.max(1.0 - values / np.maximum.accumulate(values))),
                        raw=True,
                    )
                    .to_numpy()
                )
                covariance = returns.rolling(252, min_periods=252).cov(benchmark_returns)
                variance = benchmark_returns.rolling(252, min_periods=252).var()
                target.loc[segment_index, "beta_252d"] = covariance.div(
                    variance.replace(0, np.nan)
                ).to_numpy()

            if "cik" not in ordered:
                calculate(ordered, ordered.index)
            else:
                ordered["cik"] = _optional_cik_series(ordered)
                current_cik: int | None = None
                segment: list[int] = []
                for index, raw_cik in ordered["cik"].items():
                    cik = None if pd.isna(raw_cik) else int(raw_cik)
                    if cik is None or cik != current_cik:
                        if segment:
                            calculate(ordered, pd.Index(segment))
                        segment = []
                    if cik is not None:
                        segment.append(index)
                    current_cik = cik
                if segment:
                    calculate(ordered, pd.Index(segment))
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
        *,
        cache_identity: tuple[str, str] | None = None,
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
        derived_columns = tuple(
            column for column in expression_columns if column in SEC_FOUR_FACTOR_COLUMNS
        )
        if derived_columns:
            cached = self._cached_sec_materialization
            if cache_identity is None or cached is None or cached[0] != cache_identity:
                materialized_columns = (
                    tuple(sorted(SEC_FOUR_FACTOR_COLUMNS))
                    if cache_identity is not None
                    else derived_columns
                )
                materialized = materialize_sec_four_factors(
                    features,
                    facts,
                    materialized_columns,
                )
                feature_columns = set(features.columns)
                payload_columns = [
                    column
                    for column in materialized.columns
                    if column in {"session", "ticker"} or column not in feature_columns
                ]
                payload = materialized[payload_columns].copy()
                if cache_identity is not None:
                    self._cached_sec_materialization = (cache_identity, payload)
            else:
                payload = cached[1]
            selected_columns = [
                column
                for column in payload.columns
                if column in {"session", "ticker"}
                or any(
                    column == factor_column or column.startswith(f"{factor_column}_")
                    for factor_column in derived_columns
                )
            ]
            result = result.merge(
                payload[selected_columns],
                on=["session", "ticker"],
                how="left",
                validate="one_to_one",
            )
        expression_columns = tuple(
            column for column in expression_columns if column not in SEC_FOUR_FACTOR_COLUMNS
        )
        if not expression_columns:
            return result
        fact_columns = tuple(facts.columns)
        if fact_columns not in {_SEC_COLUMNS, _SEC_COLUMNS_WITH_CIK}:
            raise ValueError("SEC facts schema is invalid")
        feature_has_cik = "cik" in result
        fact_has_cik = "cik" in facts
        if feature_has_cik is not fact_has_cik:
            raise ValueError("SEC feature and fact CIK authority must match")
        facts = facts.copy(deep=True)
        facts["ticker"] = facts["ticker"].astype(str).str.upper()
        if feature_has_cik:
            result["cik"] = _optional_cik_series(result)
            facts["cik"] = _optional_cik_series(facts)
            if facts["cik"].isna().any():
                raise ValueError("SEC fact CIK identity must be a positive integer")
        facts["filing_date"] = _date_series(facts, "filing_date")
        facts["accepted_at"] = _optional_datetime_series(facts, "accepted_at")
        facts["available_at"] = _datetime_series(facts, "available_at")
        _validate_finite(facts, ("value", "fiscal_year"))
        facts = facts.drop_duplicates(list(fact_columns), keep="first")
        facts["feature"] = facts["tag"].map(lambda value: f"sec_{_snake(value)}")
        facts = facts.loc[facts["feature"].isin(expression_columns)].copy()
        tag_mapping = facts.groupby("feature")["tag"].nunique()
        if (tag_mapping > 1).any():
            raise ValueError("SEC feature maps to multiple exact tags")
        session_columns = ["session", "ticker"]
        if feature_has_cik:
            session_columns.append("cik")
        session_columns.append("decision_at")
        session_keys = result[session_columns]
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
            selected_rows = self._select_sec_observations(
                session_keys,
                observations,
                feature=feature,
                available_name=available_name,
                filed_name=filed_name,
                period_name=period_name,
                observed_name=observed_name,
                unit_name=unit_name,
                accession_name=accession_name,
            )
            result = result.merge(
                selected_rows,
                on=["session", "ticker"],
                how="left",
                validate="one_to_one",
            )
        return result

    @staticmethod
    def _select_sec_observations(
        session_keys: pd.DataFrame,
        observations: pd.DataFrame,
        *,
        feature: str,
        available_name: str,
        filed_name: str,
        period_name: str,
        observed_name: str,
        unit_name: str,
        accession_name: str,
    ) -> pd.DataFrame:
        use_cik = "cik" in session_keys
        if use_cik is not ("cik" in observations):
            raise ValueError("SEC feature and fact CIK authority must match")
        identity_columns = ["ticker", *(("cik",) if use_cik else ())]
        fact_columns = _SEC_COLUMNS_WITH_CIK if use_cik else _SEC_COLUMNS
        candidates: list[pd.Series] = []
        for _, same_event in observations.groupby(
            [*identity_columns, "period_end", "available_at"],
            sort=False,
            dropna=False,
        ):
            terminal_identity = same_event.drop_duplicates(list(fact_columns))
            if len(terminal_identity) > 1:
                # SEC duration facts commonly publish both year-to-date and
                # single-quarter values in the same filing. The latest
                # period_start is the shortest, non-overlapping observation.
                latest_period_start = terminal_identity["period_start"].dropna().max()
                if pd.notna(latest_period_start):
                    terminal_identity = terminal_identity.loc[
                        terminal_identity["period_start"].eq(latest_period_start)
                    ]
            if len(terminal_identity) > 1 and terminal_identity["value"].nunique() == 1:
                # Repeated filing contexts with the same economic value do not
                # create signal ambiguity. Keep one deterministic lineage row.
                terminal_identity = terminal_identity.sort_values(
                    ["fiscal_year", "fiscal_period", "form", "filing_date", "accession"],
                    kind="stable",
                ).tail(1)
            if len(terminal_identity) != 1:
                raise ValueError("SEC period selection is ambiguous")
            candidates.append(terminal_identity.iloc[0])
        candidate_frame = pd.DataFrame(candidates, columns=observations.columns)
        selected_frames: list[pd.DataFrame] = []
        candidate_grouping: str | list[str] = identity_columns if use_cik else "ticker"

        def identity_key(raw: object) -> tuple[str, int | None]:
            if use_cik:
                ticker, cik = raw  # type: ignore[misc]
                return str(ticker), int(cik)
            return str(raw), None

        candidates_by_identity = {
            identity_key(identity): frame.sort_values(["available_at", "period_end"], kind="stable")
            for identity, frame in candidate_frame.groupby(
                candidate_grouping, sort=False, dropna=False
            )
        }
        output_columns = [
            feature,
            available_name,
            filed_name,
            period_name,
            observed_name,
            unit_name,
            accession_name,
        ]
        decision_grouping: str | list[str] = identity_columns if use_cik else "ticker"
        for raw_identity, decisions in session_keys.groupby(
            decision_grouping, sort=False, dropna=False
        ):
            left = decisions.sort_values("decision_at", kind="stable")
            if use_cik:
                ticker, cik = raw_identity  # type: ignore[misc]
                identity = (
                    str(ticker),
                    None if pd.isna(cik) else int(cik),
                )
            else:
                identity = (str(raw_identity), None)
            ticker_candidates = candidates_by_identity.get(identity)
            if ticker_candidates is None:
                selected_frames.append(left[["session", "ticker"]].copy())
                continue
            latest_by_period: dict[date, pd.Series] = {}
            state_rows: list[dict[str, Any]] = []
            for available_at, event_rows in ticker_candidates.groupby("available_at", sort=True):
                for _, event in event_rows.iterrows():
                    period_end = event["period_end"]
                    if not isinstance(period_end, date):
                        raise ValueError("SEC period end is invalid")
                    latest_by_period[period_end] = event
                terminal = latest_by_period[max(latest_by_period)]
                state_rows.append(
                    {
                        "_state_available_at": available_at,
                        feature: terminal["value"],
                        available_name: terminal["available_at"],
                        filed_name: terminal["available_at"],
                        period_name: terminal["period_end"],
                        observed_name: terminal["period_end"],
                        unit_name: terminal["unit"],
                        accession_name: terminal["accession"],
                    }
                )
            states = pd.DataFrame(state_rows).sort_values("_state_available_at", kind="stable")
            selected = pd.merge_asof(
                left,
                states,
                left_on="decision_at",
                right_on="_state_available_at",
                direction="backward",
                allow_exact_matches=True,
            )
            selected_frames.append(selected[["session", "ticker", *output_columns]])
        return pd.concat(selected_frames, ignore_index=True, sort=False)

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
        use_cik = "cik" in prices
        for ticker in sorted(universe["ticker"].unique()):
            price_columns = ["session", "adjusted_close"]
            if use_cik:
                price_columns.append("cik")
            ordered = pd.DataFrame({"session": sessions}).merge(
                prices.loc[prices["ticker"].eq(ticker), price_columns],
                on="session",
                how="left",
                validate="one_to_one",
            )
            close = ordered["adjusted_close"].astype(float)
            identity_segment: pd.Series | None = None
            if use_cik:
                identity = _optional_cik_series(ordered)
                previous = identity.shift(1)
                same_as_previous = (
                    identity.notna() & previous.notna() & identity.eq(previous).fillna(False)
                )
                identity_segment = (~same_as_previous).cumsum()
            for horizon in _HORIZONS:
                outcome_close = close.shift(-horizon)
                outcome_session = ordered["session"].shift(-horizon)
                if identity_segment is not None:
                    valid = (
                        close.notna()
                        & outcome_close.notna()
                        & identity.notna()
                        & identity_segment.eq(identity_segment.shift(-horizon))
                    )
                    ordered[f"forward_return_{horizon}d"] = (
                        outcome_close.div(close).sub(1).where(valid)
                    )
                    ordered[f"outcome_session_{horizon}d"] = outcome_session
                else:
                    ordered[f"forward_return_{horizon}d"] = outcome_close.div(close).sub(1)
                    ordered[f"outcome_session_{horizon}d"] = outcome_session
            ordered["ticker"] = ticker
            members = universe.loc[universe["ticker"].eq(ticker), ["session", "ticker"]]
            drop_columns = ["adjusted_close"] + (["cik"] if use_cik else [])
            rows.append(
                ordered.drop(columns=drop_columns).merge(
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
            requirement_groups = [
                (column.removeprefix("sec_"),)
                for column in expression_columns
                if column.startswith("sec_") and column not in SEC_FOUR_FACTOR_COLUMNS
            ]
            if derived_sec_columns:
                requirement_groups.extend(
                    tuple(_snake(tag) for tag in aliases)
                    for aliases in sec_factor_requirement_tag_groups(derived_sec_columns)
                )
            requirement_groups = list(dict.fromkeys(requirement_groups))
            referenced = {tag for aliases in requirement_groups for tag in aliases}
            counts: list[int] = []
            visible_facts = facts.copy(deep=True) if facts is not None else pd.DataFrame()
            feature_has_cik = "cik" in features
            fact_has_cik = "cik" in visible_facts
            if not visible_facts.empty and feature_has_cik is not fact_has_cik:
                raise ValueError("SEC feature and fact CIK authority must match")
            use_cik = feature_has_cik and fact_has_cik
            required_fact_columns = {
                "ticker",
                "tag",
                "fiscal_year",
                "fiscal_period",
                "form",
                "available_at",
            }
            if use_cik:
                required_fact_columns.add("cik")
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
                    period.isin({"Q4", "FY"}) & base_form.isin({"10-K", "20-F", "40-F"})
                )
                visible_facts = visible_facts.loc[valid]
            identity_columns = ["ticker", *(("cik",) if use_cik else ())]
            feature_identities = features.loc[
                features["session"].isin(development_sessions),
                ["session", *identity_columns],
            ]
            expected_identities = expected.merge(
                feature_identities,
                on=["session", "ticker"],
                how="left",
                validate="one_to_one",
            )[identity_columns].drop_duplicates()
            for identity in expected_identities.itertuples(index=False):
                rows = visible_facts.loc[
                    visible_facts["ticker"].astype(str).eq(str(identity.ticker))
                ]
                if use_cik:
                    cik = identity.cik
                    rows = (
                        rows.iloc[:0]
                        if pd.isna(cik)
                        else rows.loc[pd.to_numeric(rows["cik"], errors="coerce").eq(int(cik))]
                    )
                for aliases in requirement_groups:
                    # The materializer resolves aliases per period. A taxonomy
                    # transition must not discard the issuer's earlier periods;
                    # overlapping aliases still count only once, within this CIK.
                    selected_rows = rows.loc[rows["feature_tag"].isin(aliases)]
                    periods = selected_rows[["fiscal_year", "fiscal_period"]].copy()
                    periods["fiscal_period"] = periods["fiscal_period"].replace({"Q4": "FY"})
                    counts.append(len(periods.drop_duplicates()))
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


class PanelView(StrEnum):
    AGENT = "agent"
    FACTOR_JUDGE = "factor_judge"
    STRATEGY_BACKTEST = "strategy_backtest"


@dataclass(frozen=True, slots=True)
class ResearchPartitions:
    development: tuple[date, ...]
    factor_holdout: tuple[date, ...]
    factor_to_strategy_embargo: tuple[date, ...]
    strategy_holdout: tuple[date, ...]

    def visible(self, view: PanelView) -> tuple[date, ...]:
        if view is PanelView.AGENT:
            return self.development
        if view is PanelView.FACTOR_JUDGE:
            return self.development + self.factor_holdout
        if view is PanelView.STRATEGY_BACKTEST:
            return self.development + self.factor_holdout + self.strategy_holdout
        raise ValueError("research panel view is invalid")


def split_research_sessions(sessions: tuple[date, ...]) -> ResearchPartitions:
    required = (
        FACTOR_PROMOTION_V1.minimum_price_market_sessions
        + FACTOR_PROMOTION_V1.holdout_sessions
        + FACTOR_PROMOTION_V1.purge_sessions
        + FACTOR_PROMOTION_V1.strategy_holdout_sessions
    )
    if len(sessions) < required:
        raise ValueError(f"research evaluation requires at least {required} sessions")
    if tuple(sorted(set(sessions))) != sessions or any(type(item) is not date for item in sessions):
        raise ValueError("research session axis must be canonical")
    selected = sessions[-required:]
    development_end = FACTOR_PROMOTION_V1.minimum_price_market_sessions
    factor_end = development_end + FACTOR_PROMOTION_V1.holdout_sessions
    embargo_end = factor_end + FACTOR_PROMOTION_V1.purge_sessions
    return ResearchPartitions(
        development=selected[:development_end],
        factor_holdout=selected[development_end:factor_end],
        factor_to_strategy_embargo=selected[factor_end:embargo_end],
        strategy_holdout=selected[embargo_end:],
    )


__all__ = [
    "CoverageReport",
    "PanelView",
    "PointInTimePanelBuilder",
    "ResearchPanel",
    "ResearchPartitions",
    "split_research_sessions",
]
