# ruff: noqa: E402
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import exchange_calendars as xcals
import numpy as np
import pandas as pd
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.application.test_quant_research_adapters import (
    Portfolios,
    Research,
    Screenings,
)
from tests.domain.test_factor_judge import _judge
from us_stock_quant.application.point_in_time import PointInTimePanelBuilder, ResearchPanel
from us_stock_quant.application.quant_research_adapters import NorthstarResearchContextExporter
from us_stock_quant.application.sec_factor_research import FOUR_FACTOR_RECIPES
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.research_protocol import (
    FactorRecipe,
    FactorSource,
    canonical_factor_id,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DataSnapshotORM,
    FactorVersionORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore

_TICKER_CIKS = {
    "AAPL": 111,
    "AMD": 2488,
    "COST": 909832,
    "MSFT": 789019,
    "NVDA": 1045810,
}
_SECTORS = {
    "AAPL": "Information Technology",
    "AMD": "Information Technology",
    "COST": "Consumer Staples",
    "MSFT": "Information Technology",
    "NVDA": "Information Technology",
}
_FLOW_TAGS = {
    "RevenueFromContractWithCustomerExcludingAssessedTax": 100.0,
    "NetIncomeLoss": 12.0,
    "NetCashProvidedByUsedInOperatingActivities": 18.0,
    "PaymentsToAcquirePropertyPlantAndEquipment": 4.0,
}
_INSTANT_TAGS = {
    "StockholdersEquity": (220.0, "USD"),
    "LongTermDebtCurrent": (12.0, "USD"),
    "LongTermDebtNoncurrent": (44.0, "USD"),
    "EntityCommonStockSharesOutstanding": (10.0, "shares"),
}


class _SnapshotData:
    def __init__(self, store: SnapshotStore, manifest: dict[str, object]) -> None:
        self.store = store
        self.manifest = manifest

    def active_snapshot(self, mode: DataMode) -> SnapshotRef:
        assert mode is DataMode.LIVE
        return SnapshotRef(
            str(self.manifest["snapshot_id"]),
            DataMode.LIVE,
            date.fromisoformat(str(self.manifest["metadata"]["latest_session"])),  # type: ignore[index]
            DataState.FRESH,
        )

    def manifest_for_snapshot(self, snapshot_id: str, mode: DataMode) -> dict[str, object]:
        assert snapshot_id == self.manifest["snapshot_id"]
        assert mode is DataMode.LIVE
        return self.store.manifest_for(mode, snapshot_id)

    def read_frame_for_snapshot(self, kind: str, snapshot_id: str, mode: DataMode) -> pd.DataFrame:
        manifest = self.manifest_for_snapshot(snapshot_id, mode)
        return self.store.read_frame(manifest, kind)

    def live_refresh_lock(self):  # type: ignore[no-untyped-def]
        return self.store.live_refresh_lock()


@dataclass(frozen=True)
class _Pipeline:
    runtime_root: Path
    database: Database
    store: SnapshotStore
    snapshot_manifest: dict[str, object]
    context_id: str
    identity_path: Path
    sessions: tuple[date, ...]
    switch_offset: int
    facts: pd.DataFrame


def _bars_and_market() -> tuple[pd.DataFrame, pd.DataFrame, tuple[date, ...]]:
    calendar = xcals.get_calendar("XNYS")
    sessions = tuple(
        value.date() for value in calendar.sessions_in_range("2018-01-02", "2026-04-07")
    )
    rows: list[dict[str, object]] = []
    for ticker_offset, ticker in enumerate(_TICKER_CIKS):
        slope = 0.035 + ticker_offset * 0.006
        close = 80.0 + ticker_offset * 15.0 + np.arange(len(sessions)) * slope
        for offset, session in enumerate(sessions):
            rows.append(
                {
                    "session": session,
                    "ticker": ticker,
                    "open": close[offset] * 0.999,
                    "high": close[offset] * 1.005,
                    "low": close[offset] * 0.995,
                    "close": close[offset],
                    "adjusted_close": close[offset],
                    "volume": 1_000_000 + ticker_offset * 20_000 + offset,
                    "sector": _SECTORS[ticker],
                    "cik": _TICKER_CIKS[ticker],
                }
            )
    bars = pd.DataFrame(rows)
    spy = 200.0 + np.arange(len(sessions), dtype=float) * 0.05
    market = pd.DataFrame({"session": sessions, "series": "SPY", "value": spy})
    return bars, market, sessions


def _quarter_end(year: int, quarter: int) -> date:
    return {
        1: date(year, 3, 31),
        2: date(year, 6, 30),
        3: date(year, 9, 30),
        4: date(year, 12, 31),
    }[quarter]


def _available_at(year: int, quarter: int) -> datetime:
    if quarter == 4:
        return datetime(year + 1, 2, 15, 20, tzinfo=UTC)
    return datetime.combine(
        _quarter_end(year, quarter) + timedelta(days=35),
        datetime.min.time(),
        tzinfo=UTC,
    ).replace(hour=20)


def _facts_for_identity(
    ticker: str,
    cik: int,
    *,
    years: range,
    scale: float,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for year in years:
        for quarter in range(1, 5):
            period_end = _quarter_end(year, quarter)
            available_at = _available_at(year, quarter)
            fiscal_period = "FY" if quarter == 4 else f"Q{quarter}"
            form = "10-K" if quarter == 4 else "10-Q"
            for tag, base_value in _FLOW_TAGS.items():
                rows.append(
                    {
                        "ticker": ticker,
                        "cik": cik,
                        "tag": tag,
                        "value": base_value * scale * quarter,
                        "unit": "USD",
                        "period_start": date(year, 1, 1),
                        "period_end": period_end,
                        "fiscal_year": year,
                        "fiscal_period": fiscal_period,
                        "form": form,
                        "filing_date": available_at.date(),
                        "accepted_at": available_at,
                        "available_at": available_at,
                        "accession": f"{ticker}-{cik}-{year}-{quarter}-{tag}",
                    }
                )
            for tag, (base_value, unit) in _INSTANT_TAGS.items():
                rows.append(
                    {
                        "ticker": ticker,
                        "cik": cik,
                        "tag": tag,
                        "value": base_value * scale,
                        "unit": unit,
                        "period_start": period_end,
                        "period_end": period_end,
                        "fiscal_year": year,
                        "fiscal_period": fiscal_period,
                        "form": form,
                        "filing_date": available_at.date(),
                        "accepted_at": available_at,
                        "available_at": available_at,
                        "accession": f"{ticker}-{cik}-{year}-{quarter}-{tag}",
                    }
                )
    return rows


def _sec_facts() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    rows.extend(_facts_for_identity("AAPL", 111, years=range(2017, 2024), scale=1.0))
    rows.extend(_facts_for_identity("AAPL", 222, years=range(2022, 2026), scale=1.4))
    for offset, ticker in enumerate(("AMD", "COST", "MSFT", "NVDA"), start=1):
        rows.extend(
            _facts_for_identity(
                ticker,
                _TICKER_CIKS[ticker],
                years=range(2017, 2026),
                scale=0.8 + offset * 0.17,
            )
        )
    columns = (
        "ticker",
        "cik",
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
    return pd.DataFrame(rows, columns=columns)


def _persist_factor(database: Database, recipe: FactorRecipe) -> str:
    factor_id = canonical_factor_id(recipe)
    with database.session_factory.begin() as session:
        session.add(
            FactorVersionORM(
                id=factor_id,
                name=recipe.name,
                family=recipe.family,
                source_dependencies_json=[item.value for item in recipe.source_dependencies],
                expression_json=dict(recipe.expression),
                observation_policy_json=dict(recipe.observation_policy),
                expected_direction=recipe.expected_direction,
                primary_horizon=recipe.primary_horizon,
                code_checksum="c" * 64,
                parent_factor_version_id=recipe.parent_factor_version_id,
                created_by_run_id=None,
                created_at=datetime(2026, 9, 4, tzinfo=UTC),
            )
        )
    return factor_id


def _build_pipeline(
    tmp_path: Path,
    *,
    identity_gap: bool,
    identity_change: bool = True,
    include_risk_evidence: bool = True,
) -> _Pipeline:
    bars, market, sessions = _bars_and_market()
    switch_offset = 1400
    aapl_rows = bars["ticker"].eq("AAPL")
    aapl_order = bars.loc[aapl_rows].sort_values("session", kind="stable").index
    if identity_change:
        bars.loc[aapl_order[:switch_offset], "cik"] = 111
        if identity_gap:
            bars.loc[aapl_order[switch_offset], "cik"] = pd.NA
        else:
            bars.loc[aapl_order[switch_offset], "cik"] = 222
        bars.loc[aapl_order[switch_offset + 1 :], "cik"] = 222
    else:
        bars.loc[aapl_order, "cik"] = 111
    bars["cik"] = pd.array(bars["cik"], dtype="Int64")

    facts = _sec_facts()
    store = SnapshotStore(tmp_path / "snapshots")
    frames = {
        "bars": bars,
        "market": market,
        "universe_history": pd.DataFrame(
            [
                {
                    "effective_date": sessions[0],
                    "ticker": ticker,
                    "source": "identity-integration-test",
                    "version": "v1",
                    "checksum": "a" * 64,
                }
                for ticker in _TICKER_CIKS
            ]
        ),
    }
    if include_risk_evidence:
        frames["sec_factor_facts"] = facts
    staged = store.stage(
        "live-snapshot-1",
        DataMode.LIVE,
        frames,
        {
            "provider": "formal-test-evidence",
            "latest_session": sessions[-1].isoformat(),
        },
    )
    manifest = store.promote(staged)
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    now = datetime(2026, 9, 4, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id=manifest["snapshot_id"],
                mode="live",
                state="fresh",
                latest_session=sessions[-1],
                manifest_json=manifest,
                checksum=manifest["checksum"],
                active=True,
                created_at=now,
            )
        )

    run_id = "identity-pipeline-gap" if identity_gap else "identity-pipeline-stable"
    exporter = NorthstarResearchContextExporter(
        tmp_path,
        data=_SnapshotData(store, manifest),  # type: ignore[arg-type]
        research=Research(),  # type: ignore[arg-type]
        screenings=Screenings(),  # type: ignore[arg-type]
        portfolios=Portfolios(),  # type: ignore[arg-type]
    )
    artifact = exporter.freeze(
        run_id,
        question="Verify one ticker never crosses its point-in-time SEC legal identity.",
        include_trading_reports=False,
    )
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id=run_id,
                mode="live",
                question="Point-in-time identity integration acceptance.",
                max_rounds=3,
                include_trading_reports=False,
                state="succeeded",
                current_node="complete",
                completed_rounds=1,
                context_id=artifact.id,
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id=artifact.id,
                run_id=run_id,
                checksum=artifact.checksum,
                relative_path=artifact.relative_path,
                manifest_json=artifact.manifest,
                created_at=now,
            )
        )
    return _Pipeline(
        runtime_root=tmp_path,
        database=database,
        store=store,
        snapshot_manifest=manifest,
        context_id=artifact.id,
        identity_path=tmp_path / "authorities" / run_id / "context" / "security-identities.csv",
        sessions=sessions,
        switch_offset=switch_offset,
        facts=facts,
    )


def test_snapshot_cik_identity_survives_freeze_sec_factors_and_judge(
    tmp_path: Path,
) -> None:
    pipeline = _build_pipeline(tmp_path, identity_gap=True)
    identities = pd.read_csv(pipeline.identity_path, dtype={"cik": "Int64"})
    aapl_identities = identities.loc[identities["ticker"].eq("AAPL")].reset_index(drop=True)
    assert aapl_identities.loc[pipeline.switch_offset - 1, "cik"] == 111
    assert pd.isna(aapl_identities.loc[pipeline.switch_offset, "cik"])
    assert aapl_identities.loc[pipeline.switch_offset + 1, "cik"] == 222

    builder = PointInTimePanelBuilder(
        pipeline.database,
        pipeline.store,
        pipeline.runtime_root,
    )
    panels: dict[str, ResearchPanel] = {}
    for recipe in FOUR_FACTOR_RECIPES:
        factor_id = _persist_factor(pipeline.database, recipe)
        panels[recipe.name] = builder.build(
            factor_id,
            pipeline.context_id,
            agent_visible=False,
        )
        factor_column = str(recipe.expression["name"])
        assert factor_column in panels[recipe.name].features

    quality_panel = panels[FOUR_FACTOR_RECIPES[0].name]
    quality = quality_panel.features.loc[quality_panel.features["ticker"].eq("AAPL")].set_index(
        "session"
    )
    before = pipeline.sessions[pipeline.switch_offset - 1]
    gap = pipeline.sessions[pipeline.switch_offset]
    after = pipeline.sessions[pipeline.switch_offset + 1]
    assert quality.loc[before, "cik"] == 111
    assert pd.notna(quality.loc[before, "sec_quality"])
    assert pd.isna(quality.loc[gap, "cik"])
    assert pd.isna(quality.loc[gap, "sec_quality"])
    assert quality.loc[after, "cik"] == 222
    assert pd.notna(quality.loc[after, "sec_quality"])

    returns = quality_panel.forward_returns.loc[
        quality_panel.forward_returns["ticker"].eq("AAPL")
    ].set_index("session")
    assert pd.isna(returns.loc[before, "forward_return_5d"])
    assert (
        returns.loc[before, "outcome_session_5d"] == pipeline.sessions[pipeline.switch_offset + 4]
    )
    assert pd.isna(returns.loc[gap, "forward_return_1d"])
    assert returns.loc[gap, "outcome_session_1d"] == after
    assert pd.notna(returns.loc[after, "forward_return_1d"])

    accession_to_cik = dict(
        pipeline.facts[["accession", "cik"]].drop_duplicates().itertuples(index=False, name=None)
    )
    for decision in quality.reset_index().itertuples(index=False):
        evidence = json.loads(decision.sec_quality_evidence)
        if not evidence:
            assert pd.isna(decision.sec_quality)
            continue
        assert pd.notna(decision.cik)
        assert {accession_to_cik[accession] for accession in evidence} == {int(decision.cik)}

    evaluation = _judge(quality_panel).evaluate(FOUR_FACTOR_RECIPES[0], quality_panel)
    assert evaluation.factor_version_id == quality_panel.factor_version_id
    assert evaluation.context_snapshot_id == pipeline.context_id
    assert evaluation.data_manifest_checksum == quality_panel.manifest_checksum


def test_frozen_sec_risk_exposures_reach_a_computable_neutralized_judge_metric(
    tmp_path: Path,
) -> None:
    pipeline = _build_pipeline(
        tmp_path,
        identity_gap=False,
        identity_change=False,
    )
    recipe = FOUR_FACTOR_RECIPES[0]
    factor_id = _persist_factor(pipeline.database, recipe)
    panel = PointInTimePanelBuilder(
        pipeline.database,
        pipeline.store,
        pipeline.runtime_root,
    ).build(factor_id, pipeline.context_id, agent_visible=False)

    risk_path = (
        pipeline.runtime_root
        / "authorities"
        / "identity-pipeline-stable"
        / "context"
        / "risk-exposures.csv"
    )
    assert risk_path.is_file()
    assert "context:risk-exposures.csv" in panel.manifest["inputs"]
    assert {"sector", "market_cap", "beta_252d"} <= set(panel.features)

    evaluation = _judge(panel).evaluate(recipe, panel)

    assert evaluation.metrics["minimum_neutralized_rank_ic"] is not None
    assert evaluation.metrics["judge_evidence"]["holdout"]["neutralized_rank_ic"] is not None


def test_three_layer_judge_fails_closed_without_frozen_risk_exposures(
    tmp_path: Path,
) -> None:
    pipeline = _build_pipeline(
        tmp_path,
        identity_gap=False,
        identity_change=False,
        include_risk_evidence=False,
    )
    recipe = FactorRecipe.create(
        name="Point-in-time momentum",
        family="momentum",
        source_dependencies=(FactorSource.PRICE_VOLUME, FactorSource.MARKET),
        expression={"operator": "column", "name": "momentum_12_1"},
        observation_policy={"as_of": "session_close", "lag_sessions": 1, "missing": None},
        expected_direction=1,
        primary_horizon=20,
        parent_factor_version_id=None,
    )
    factor_id = _persist_factor(pipeline.database, recipe)
    builder = PointInTimePanelBuilder(
        pipeline.database,
        pipeline.store,
        pipeline.runtime_root,
    )

    with pytest.raises(ValueError, match="risk exposure"):
        builder.build(factor_id, pipeline.context_id, agent_visible=False)


@pytest.mark.parametrize("mutation", ["delete", "tamper-cik"])
def test_judge_panel_rejects_missing_or_tampered_frozen_cik_identity(
    tmp_path: Path,
    mutation: str,
) -> None:
    pipeline = _build_pipeline(tmp_path, identity_gap=False)
    if mutation == "delete":
        pipeline.identity_path.unlink()
    else:
        identities = pd.read_csv(pipeline.identity_path, dtype={"cik": "Int64"})
        identities.loc[identities["ticker"].eq("AAPL"), "cik"] = 999
        identities.to_csv(pipeline.identity_path, index=False, lineterminator="\n")

    factor_id = _persist_factor(pipeline.database, FOUR_FACTOR_RECIPES[0])
    builder = PointInTimePanelBuilder(
        pipeline.database,
        pipeline.store,
        pipeline.runtime_root,
    )
    with pytest.raises(ValueError, match="identity|missing|checksum"):
        builder.build(factor_id, pipeline.context_id, agent_visible=False)
