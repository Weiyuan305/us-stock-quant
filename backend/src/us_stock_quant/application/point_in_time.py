from __future__ import annotations

import copy
import json
import math
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

import exchange_calendars as xcals
import numpy as np
import pandas as pd
from sqlalchemy import and_, select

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
    FactorVersionORM,
    NewsAiAnalysisORM,
    NewsEventORM,
    NewsEventSourceORM,
    NewsEventSymbolORM,
    NewsIngestionRunORM,
    NewsProviderRunItemORM,
    NewsSourceItemORM,
    NewsUniverseSymbolORM,
    ResearchContextSnapshotORM,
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
    "filed_at",
    "accession",
)
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _frozen_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    copied = json.loads(json.dumps(value, sort_keys=True, allow_nan=False, default=str))
    return MappingProxyType(copied)


def _deep_frame(frame: pd.DataFrame) -> pd.DataFrame:
    copied = frame.copy(deep=True)
    for column in copied.select_dtypes(include="object"):
        copied[column] = copied[column].map(copy.deepcopy)
    copied.attrs = copy.deepcopy(frame.attrs)
    return copied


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


@dataclass(frozen=True, slots=True)
class ResearchPanel:
    factor_version_id: str
    context_snapshot_id: str
    features: pd.DataFrame
    forward_returns: pd.DataFrame
    universe: pd.DataFrame
    coverage: CoverageReport
    manifest_checksum: str
    development_sessions: tuple[date, ...]
    holdout_sessions: tuple[date, ...]
    manifest: Mapping[str, Any]

    def __post_init__(self) -> None:
        if _SHA256.fullmatch(self.manifest_checksum) is None:
            raise ValueError("manifest checksum must be a canonical SHA-256 checksum")
        object.__setattr__(self, "features", _deep_frame(self.features))
        object.__setattr__(self, "forward_returns", _deep_frame(self.forward_returns))
        object.__setattr__(self, "universe", _deep_frame(self.universe))
        object.__setattr__(self, "development_sessions", tuple(self.development_sessions))
        object.__setattr__(self, "holdout_sessions", tuple(self.holdout_sessions))
        object.__setattr__(self, "manifest", _frozen_mapping(self.manifest))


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
        source_manifest = self.store.manifest_for(mode, str(context["snapshot_id"]))
        if source_manifest.get("mode") != mode.value:
            raise ValueError("context and source snapshot modes are mixed")
        if source_manifest.get("checksum") != context.get("snapshot_checksum"):
            raise ValueError("context source snapshot checksum changed")

        prices, benchmark, context_inputs = self._context_prices(context_row, context)
        source_frames, source_inputs = self._source_frames(source_manifest)
        universe = self._universe(prices, source_frames.get("universe_history"))
        features = self._price_features(prices, universe, benchmark)
        features = self._market_features(features, source_frames.get("market"))
        features = self._sec_features(features, source_frames.get("sec_facts"))
        features, news_evidence = self._news_features(features, mode)
        forward_returns = self._forward_returns(prices)
        eligible_sessions = tuple(sorted(forward_returns["session"].unique()))
        if len(eligible_sessions) <= FACTOR_PROMOTION_V1.holdout_sessions:
            raise ValueError("insufficient sessions for the final holdout")
        holdout = eligible_sessions[-FACTOR_PROMOTION_V1.holdout_sessions :]
        development = eligible_sessions[: -FACTOR_PROMOTION_V1.holdout_sessions]
        features = features.loc[features["session"].isin(eligible_sessions)].reset_index(drop=True)
        universe = universe.loc[universe["session"].isin(eligible_sessions)].reset_index(drop=True)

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
        if news_input is not None:
            source_inputs["news_evidence"] = news_input

        coverage = self._coverage(
            recipe,
            features,
            source_frames.get("sec_facts"),
            news_sessions=news_sessions,
            news_clusters=news_clusters,
            development_sessions=development,
        )
        manifest = {
            "schema_version": 1,
            "factor_version_id": factor_version_id,
            "factor_code_checksum": factor.code_checksum,
            "context_snapshot_id": context_snapshot_id,
            "context_checksum": context_row.checksum,
            "mode": mode.value,
            "agent_visible": agent_visible,
            "policy": asdict(FACTOR_PROMOTION_V1),
            "inputs": {**context_inputs, **source_inputs},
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
    ) -> tuple[FactorVersionORM, ResearchContextSnapshotORM]:
        if not isinstance(factor_version_id, str) or not factor_version_id.strip():
            raise ValueError("factor version id must be nonblank")
        if not isinstance(context_snapshot_id, str) or not context_snapshot_id.strip():
            raise ValueError("context snapshot id must be nonblank")
        with self.database.session_factory() as session:
            factor = session.get(FactorVersionORM, factor_version_id)
            context = session.get(ResearchContextSnapshotORM, context_snapshot_id)
            if factor is None:
                raise KeyError(factor_version_id)
            if context is None:
                raise KeyError(context_snapshot_id)
            session.expunge(factor)
            session.expunge(context)
            return factor, context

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
    ) -> tuple[pd.DataFrame, pd.Series, dict[str, dict[str, Any]]]:
        manifest_path = _safe_path(self.context_root, row.relative_path)
        root = manifest_path.parent
        records = context.get("files")
        if not isinstance(records, list) or not records:
            raise ValueError("context file manifest is invalid")
        frames: list[pd.DataFrame] = []
        benchmark: pd.DataFrame | None = None
        inputs: dict[str, dict[str, Any]] = {}
        for record in records:
            if not isinstance(record, dict) or set(record) != {"path", "rows", "bytes", "sha256"}:
                raise ValueError("context file identity is invalid")
            relative = record["path"]
            path = _safe_path(root, relative)
            if not path.is_file() or _SHA256.fullmatch(str(record["sha256"])) is None:
                raise ValueError("context input identity is invalid")
            if self._file_checksum(path) != record["sha256"]:
                raise ValueError("context input checksum mismatch")
            if str(relative).startswith("ohlcv/") and str(relative).endswith(".csv"):
                frame = pd.read_csv(path)
                required = {"date", "open", "high", "low", "close", "volume"}
                if not required <= set(frame):
                    raise ValueError("context OHLCV schema is invalid")
                ticker = Path(str(relative)).stem.upper()
                frame = frame.rename(columns={"date": "session", "close": "adjusted_close"})
                frame["ticker"] = ticker
                frames.append(frame)
                inputs[f"context:{relative}"] = {
                    "sha256": record["sha256"],
                    "schema": _frame_schema(frame),
                }
            elif relative == "benchmarks/SPY.csv":
                benchmark = pd.read_csv(path)
                if set(benchmark) != {"date", "close"}:
                    raise ValueError("context benchmark schema is invalid")
                inputs["context:benchmarks/SPY.csv"] = {
                    "sha256": record["sha256"],
                    "schema": _frame_schema(benchmark),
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
        _validate_finite(prices, ("open", "high", "low", "adjusted_close", "volume"))
        if (prices[["open", "high", "low", "adjusted_close"]] <= 0).any().any():
            raise ValueError("price identity inputs must be positive")
        benchmark["session"] = pd.to_datetime(benchmark["date"], errors="raise").dt.date
        if benchmark.duplicated("session").any():
            raise ValueError("duplicate benchmark session keys")
        _validate_finite(benchmark, ("close",))
        if (benchmark["close"] <= 0).any():
            raise ValueError("benchmark identity inputs must be positive")
        benchmark_close = benchmark.set_index("session")["close"].astype(float).sort_index()
        context_schema = {
            "ticker": "string",
            "session": "date",
            "open": "finite-positive",
            "high": "finite-positive",
            "low": "finite-positive",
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

    def _source_frames(
        self, manifest: Mapping[str, Any]
    ) -> tuple[dict[str, pd.DataFrame], dict[str, dict[str, Any]]]:
        frames: dict[str, pd.DataFrame] = {}
        inputs: dict[str, dict[str, Any]] = {}
        files = manifest.get("files")
        if not isinstance(files, dict):
            raise SnapshotValidationError("source snapshot files are invalid")
        for name in ("market", "sec_facts", "universe", "universe_history"):
            if name not in files:
                continue
            frame = self.store.read_frame(dict(manifest), name)
            frames[name] = frame
            inputs[name] = {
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

    def _universe(self, prices: pd.DataFrame, history_frame: pd.DataFrame | None) -> pd.DataFrame:
        sessions = tuple(sorted(prices["session"].unique()))
        available = set(prices["ticker"])
        if history_frame is None:
            raise ValueError("historical universe evidence is required")
        history = membership_by_session(history_frame)
        rows: list[dict[str, Any]] = []
        for session in sessions:
            effective = [item for item in history if item <= session]
            if not effective:
                raise ValueError("historical universe has no applicable membership")
            members = history[max(effective)]
            rows.extend(
                {"session": session, "ticker": ticker}
                for ticker in sorted(members.intersection(available))
            )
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
        for _ticker, group in prices.groupby("ticker", sort=True):
            ordered = group.sort_values("session", kind="stable").copy()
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
            ordered["decision_at"] = [self._decision_at(item) for item in ordered["session"]]
            manifest_rows.append(ordered)
        result = pd.concat(manifest_rows, ignore_index=True).merge(
            universe, on=["session", "ticker"], how="inner", validate="one_to_one"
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

    def _sec_features(self, features: pd.DataFrame, facts: pd.DataFrame | None) -> pd.DataFrame:
        result = features.copy(deep=True)
        if facts is None:
            return result
        if tuple(facts.columns) != _SEC_COLUMNS:
            raise ValueError("SEC facts schema is invalid")
        facts = facts.copy(deep=True)
        facts["filed_at"] = _datetime_series(facts, "filed_at")
        _validate_finite(facts, ("value", "fiscal_year"))
        identity = ["ticker", "accession", "tag", "period_start", "period_end", "filed_at"]
        conflicts = facts.loc[facts.duplicated(identity, keep=False)]
        if not conflicts.empty:
            content_counts = conflicts.groupby(identity, dropna=False)[["value", "unit"]].nunique()
            if (content_counts > 1).any().any():
                raise ValueError("duplicate SEC fact identity has conflicting content")
            facts = facts.drop_duplicates(identity, keep="first")
        facts["feature"] = facts["tag"].map(lambda value: f"sec_{_snake(value)}")
        facts = facts.sort_values(
            ["ticker", "feature", "filed_at", "period_end", "accession"], kind="stable"
        ).drop_duplicates(["ticker", "feature", "filed_at"], keep="last")
        session_keys = result[["session", "ticker", "decision_at"]]
        for feature, observations in facts.groupby("feature", sort=True):
            available_name = f"{feature}_available_at"
            observed_name = f"{feature}_observed_at"
            prepared = observations[["ticker", "filed_at", "value", "period_end"]].rename(
                columns={
                    "filed_at": available_name,
                    "value": feature,
                    "period_end": observed_name,
                }
            )
            prepared[observed_name] = prepared[available_name]
            joined = _visible_join(
                session_keys,
                prepared,
                available_column=available_name,
            )
            result = result.merge(
                joined[["session", "ticker", feature, available_name, observed_name]],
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
        self, features: pd.DataFrame, mode: DataMode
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

        with self.database.session_factory() as session:
            health_rows = session.execute(
                select(NewsIngestionRunORM, NewsProviderRunItemORM, NewsUniverseSymbolORM)
                .select_from(NewsIngestionRunORM)
                .join(
                    NewsProviderRunItemORM,
                    NewsProviderRunItemORM.run_id == NewsIngestionRunORM.id,
                )
                .join(
                    NewsUniverseSymbolORM,
                    NewsUniverseSymbolORM.universe_id == NewsIngestionRunORM.universe_id,
                )
                .where(NewsIngestionRunORM.mode == mode.value)
            ).all()
            event_rows = session.execute(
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
                .join(
                    NewsSourceItemORM,
                    NewsSourceItemORM.id == NewsEventSourceORM.source_item_id,
                )
                .where(
                    NewsAiAnalysisORM.state == "succeeded",
                    NewsSourceItemORM.provider != "demo",
                )
            ).all()

        grouped_health: dict[tuple[str, str], dict[str, Any]] = {}
        for run, provider, symbol in health_rows:
            key = (run.id, str(symbol.ticker).upper())
            evidence = grouped_health.setdefault(
                key,
                {
                    "run": run,
                    "statuses": {},
                },
            )
            evidence["statuses"][provider.provider] = provider.status

        healthy: set[tuple[date, str, str]] = set()
        evidence_records: list[dict[str, Any]] = []
        visible_sessions = set(result["session"])
        for (_run_id, ticker), evidence in sorted(grouped_health.items()):
            run = evidence["run"]
            scheduled = self._database_time(run.scheduled_for or run.started_at, "scheduled_for")
            completed = self._database_time(run.completed_at, "completed_at")
            if scheduled is None:
                continue
            session_date = scheduled.date()
            requested = tuple(sorted(str(item) for item in run.requested_providers_json))
            statuses = evidence["statuses"]
            exact_success = (
                run.status in {"succeeded", "partial"}
                and completed is not None
                and bool(requested)
                and set(statuses) == set(requested)
                and all(statuses[provider] == "succeeded" for provider in requested)
                and session_date in visible_sessions
            )
            for provider in requested:
                evidence_records.append(
                    {
                        "kind": "health",
                        "session": session_date,
                        "ticker": ticker,
                        "provider": provider,
                        "status": statuses.get(provider, "unknown"),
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
                    healthy.add((session_date, ticker, provider))

        for session_date, ticker, _provider in sorted(healthy):
            mask = result["session"].eq(session_date) & result["ticker"].eq(ticker)
            result.loc[mask, "news_ai_impact"] = 0.0
            result.loc[mask, "news_event_count"] = 0
            result.loc[mask, "news_cluster_count"] = 0

        candidates: dict[tuple[str, int, str], dict[str, Any]] = {}
        for analysis, event, symbol, source in event_rows:
            ticker = str(symbol.ticker).upper()
            published = self._database_time(event.published_at, "published_at")
            created = self._database_time(analysis.created_at, "analysis.created_at")
            if published is None or created is None:
                raise ValueError("news evidence timestamps are required")
            available = max(published, created)
            analysis_payload = analysis.analysis_json
            if not isinstance(analysis_payload, dict):
                raise ValueError("news AI evidence must be an object")
            direction = analysis_payload.get("impact_direction")
            if direction not in {"positive", "negative", "mixed", "uncertain"}:
                raise ValueError("news AI impact direction is invalid")
            key = (event.id, event.version, ticker)
            identity = (created, analysis.id)
            candidate = candidates.get(key)
            if candidate is None or identity > candidate["analysis_identity"]:
                candidates[key] = {
                    "analysis_identity": identity,
                    "event_id": event.id,
                    "event_version": event.version,
                    "cluster_id": event.cluster_id,
                    "ticker": ticker,
                    "published_at": published,
                    "available_at": available,
                    "direction": direction,
                    "providers": {source.provider},
                }
            elif identity == candidate["analysis_identity"]:
                candidate["providers"].add(source.provider)

        visible_events: list[dict[str, Any]] = []
        for candidate in sorted(
            candidates.values(),
            key=lambda item: (item["available_at"], item["event_id"], item["ticker"]),
        ):
            ticker_rows = result.loc[result["ticker"].eq(candidate["ticker"])].sort_values(
                "decision_at", kind="stable"
            )
            decision_times = ticker_rows["decision_at"].map(
                lambda value: _require_aware(value, "decision_at")
            )
            available_rows = ticker_rows.loc[decision_times.ge(candidate["available_at"])]
            if available_rows.empty:
                continue
            session_date = available_rows.iloc[0]["session"]
            if not any(
                (session_date, candidate["ticker"], provider) in healthy
                for provider in candidate["providers"]
            ):
                continue
            candidate["session"] = session_date
            visible_events.append(candidate)
            evidence_records.append(
                {
                    "kind": "event",
                    "session": session_date,
                    "ticker": candidate["ticker"],
                    "provider": ",".join(sorted(candidate["providers"])),
                    "status": "succeeded",
                    "event_id": candidate["event_id"],
                    "event_version": candidate["event_version"],
                    "cluster_id": candidate["cluster_id"],
                    "published_at": candidate["published_at"],
                    "analysis_created_at": candidate["analysis_identity"][0],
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
            ["kind", "session", "ticker", "provider", "event_id"],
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
            },
        )

    @staticmethod
    def _forward_returns(prices: pd.DataFrame) -> pd.DataFrame:
        rows: list[pd.DataFrame] = []
        for ticker, group in prices.groupby("ticker", sort=True):
            ordered = group.sort_values("session", kind="stable")[
                [
                    "session",
                    "adjusted_close",
                ]
            ].copy()
            close = ordered["adjusted_close"].astype(float)
            for horizon in _HORIZONS:
                ordered[f"forward_return_{horizon}d"] = close.shift(-horizon).div(close).sub(1)
                ordered[f"outcome_session_{horizon}d"] = ordered["session"].shift(-horizon)
            ordered["ticker"] = ticker
            rows.append(ordered.drop(columns="adjusted_close"))
        result = pd.concat(rows, ignore_index=True)
        result = result.dropna(subset=["forward_return_60d", "outcome_session_60d"]).sort_values(
            ["session", "ticker"], kind="stable"
        )
        return result.reset_index(drop=True)

    @staticmethod
    def _coverage(
        recipe: FactorRecipe,
        features: pd.DataFrame,
        facts: pd.DataFrame | None,
        *,
        news_sessions: int | None,
        news_clusters: int | None,
        development_sessions: tuple[date, ...],
    ) -> CoverageReport:
        sources = tuple(source.value for source in recipe.source_dependencies)
        expression_columns = _expression_columns(recipe.expression)
        missing: dict[str, float | None] = {}
        for column in expression_columns:
            missing[column] = (
                None if column not in features else float(features[column].isna().mean())
            )
        present_columns = [column for column in expression_columns if column in features]
        if not present_columns or features.empty:
            median_coverage = None
            folds: tuple[float | None, ...] = (None,) * 5
        else:
            row_available = features[present_columns].notna().all(axis=1)
            per_session = row_available.groupby(features["session"]).mean()
            median_coverage = float(per_session.median()) if not per_session.empty else None
            fold_values: list[float | None] = []
            for split in np.array_split(np.asarray(development_sessions, dtype=object), 5):
                selected = per_session.reindex(split).dropna()
                fold_values.append(float(selected.mean()) if not selected.empty else None)
            folds = tuple(fold_values)
        available_folds = [value for value in folds if value is not None]
        minimum_fold = min(available_folds) if available_folds else None

        needs_price = bool(
            {FactorSource.PRICE_VOLUME, FactorSource.MARKET}.intersection(
                recipe.source_dependencies
            )
        )
        price_sessions = (
            int(features["session"].nunique()) if needs_price and not features.empty else None
        )
        sec_quarters: int | None = None
        if FactorSource.SEC in recipe.source_dependencies and facts is not None and not facts.empty:
            visible_facts = facts.copy(deep=True)
            if "decision_at" in features and not features.empty:
                visible_facts["filed_at"] = _datetime_series(visible_facts, "filed_at")
                latest_decision = _datetime_series(features, "decision_at").max()
                visible_facts = visible_facts.loc[visible_facts["filed_at"].le(latest_decision)]
            counts = visible_facts.groupby("ticker")[["fiscal_year", "fiscal_period"]].apply(
                lambda frame: len(frame.drop_duplicates())
            )
            sec_quarters = int(np.median(counts)) if not counts.empty else None
        source_qualified: dict[str, bool | None] = {}
        for source in recipe.source_dependencies:
            if source in {FactorSource.PRICE_VOLUME, FactorSource.MARKET}:
                source_qualified[source.value] = (
                    None
                    if price_sessions is None
                    else price_sessions >= FACTOR_PROMOTION_V1.minimum_price_market_sessions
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
            price_market_sessions=price_sessions,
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
