from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import exchange_calendars as xcals
import numpy as np
import pandas as pd
import pytest

import us_stock_quant.application.point_in_time as point_in_time_module
from us_stock_quant.application.point_in_time import (
    _SEC_COLUMNS,
    PointInTimePanelBuilder,
    ResearchPanel,
    _frame_checksum,
    _visible_join,
)
from us_stock_quant.application.quant_research_adapters import build_frozen_news_evidence
from us_stock_quant.application.sec_factor_research import FOUR_FACTOR_RECIPES
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorRecipe,
    FactorSource,
    canonical_factor_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DataSnapshotORM,
    FactorVersionORM,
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
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _sessions(count: int = 620) -> tuple[date, ...]:
    calendar = xcals.get_calendar("XNYS")
    return tuple(
        timestamp.date()
        for timestamp in calendar.sessions_in_range("2020-01-02", "2027-08-17")[:count]
    )


def _bars(sessions: tuple[date, ...], ticker: str, offset: float) -> pd.DataFrame:
    close = 100.0 + offset + np.arange(len(sessions), dtype=float) * (0.05 + offset / 1000)
    return pd.DataFrame(
        {
            "date": [item.isoformat() for item in sessions],
            "open": close * 0.999,
            "high": close * 1.005,
            "low": close * 0.995,
            "close": close,
            "adjusted_close": close,
            "volume": 1_000_000 + np.arange(len(sessions)),
        }
    )


def _recipe(source: FactorSource, column: str) -> FactorRecipe:
    dependencies = (
        (FactorSource.PRICE_VOLUME, FactorSource.MARKET)
        if source is FactorSource.PRICE_VOLUME
        else (source,)
    )
    return FactorRecipe.create(
        name=f"Test {column}",
        family=f"test-{source.value}",
        source_dependencies=dependencies,
        expression={"operator": "column", "name": column},
        observation_policy={"as_of": "session_close", "lag_sessions": 1, "missing": None},
        expected_direction=1,
        primary_horizon=20,
        parent_factor_version_id=None,
    )


def _add_factor(database: Database, recipe: FactorRecipe) -> str:
    factor_id = canonical_factor_id(recipe)
    with database.session_factory.begin() as session:
        if session.get(FactorVersionORM, factor_id) is None:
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
                    parent_factor_version_id=None,
                    created_by_run_id=None,
                    created_at=datetime(2026, 8, 17, tzinfo=UTC),
                )
            )
    return factor_id


def _write_context(
    root: Path,
    database: Database,
    *,
    context_id: str,
    snapshot_manifest: dict[str, Any],
    sessions: tuple[date, ...],
    mode: str = "live",
    price_delta: float = 0.0,
    news_evidence: dict[str, object] | None = None,
    tickers: tuple[str, ...] = ("AAPL", "MSFT"),
    missing_sessions_by_ticker: dict[str, set[date]] | None = None,
    corporate_action_evidence: dict[str, object] | None = None,
    corporate_action_payload: dict[str, object] | None = None,
    membership_by_session: dict[date, tuple[str, ...]] | None = None,
) -> None:
    run_id = f"run-{context_id}"
    context_root = root / "runs" / run_id / "context"
    ohlcv_root = context_root / "ohlcv"
    benchmark_root = context_root / "benchmarks"
    ohlcv_root.mkdir(parents=True)
    benchmark_root.mkdir()
    files: list[dict[str, Any]] = []
    for ticker, offset in ((ticker, index * 20.0) for index, ticker in enumerate(tickers)):
        path = ohlcv_root / f"{ticker}.csv"
        frame = _bars(sessions, ticker, offset)
        missing = (missing_sessions_by_ticker or {}).get(ticker, set())
        frame = frame.loc[~frame["date"].isin({item.isoformat() for item in missing})]
        if ticker == "AAPL" and price_delta:
            frame.loc[0, "close"] += price_delta
        frame.to_csv(path, index=False, lineterminator="\n")
        files.append(
            {
                "path": f"ohlcv/{ticker}.csv",
                "rows": len(frame),
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }
        )
    benchmark_path = benchmark_root / "SPY.csv"
    pd.DataFrame(
        {
            "date": [item.isoformat() for item in sessions],
            "close": 200.0 + np.arange(len(sessions), dtype=float) * 0.04,
        }
    ).to_csv(benchmark_path, index=False, lineterminator="\n")
    files.append(
        {
            "path": "benchmarks/SPY.csv",
            "rows": len(sessions),
            "bytes": benchmark_path.stat().st_size,
            "sha256": _sha256(benchmark_path),
        }
    )
    if news_evidence is not None:
        news_path = context_root / "news-evidence.json"
        news_path.write_text(
            json.dumps(news_evidence, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        files.append(
            {
                "path": "news-evidence.json",
                "rows": len(news_evidence["events"]) + len(news_evidence["provider_runs"]),
                "bytes": news_path.stat().st_size,
                "sha256": _sha256(news_path),
            }
        )
    if corporate_action_payload is not None:
        action_path = context_root / "market-evidence" / "corporate-actions.json"
        action_path.parent.mkdir()
        action_path.write_text(
            json.dumps(corporate_action_payload, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        files.append(
            {
                "path": "market-evidence/corporate-actions.json",
                "rows": len(corporate_action_payload["actions"]),
                "bytes": action_path.stat().st_size,
                "sha256": _sha256(action_path),
            }
        )
    membership_symbols: list[str] | None = None
    if membership_by_session is not None:
        membership_symbols = sorted(
            {ticker for members in membership_by_session.values() for ticker in members}
        )
        membership_payload = {
            "schema_version": 2,
            "calendar": "XNYS",
            "first_session": sessions[0].isoformat(),
            "last_session": sessions[-1].isoformat(),
            "asset_union": membership_symbols,
            "selection": {"method": "test_frozen_membership"},
            "membership": [
                {
                    "session": session.isoformat(),
                    "symbols": list(membership_by_session[session]),
                }
                for session in sessions
            ],
        }
        membership_path = context_root / "development-membership.json"
        membership_path.write_text(
            json.dumps(membership_payload, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        files.append(
            {
                "path": "development-membership.json",
                "rows": len(sessions),
                "bytes": membership_path.stat().st_size,
                "sha256": _sha256(membership_path),
            }
        )
    base_manifest = {
        "schema_version": 1,
        "mode": mode,
        "run_id": run_id,
        "snapshot_id": snapshot_manifest["snapshot_id"],
        "snapshot_checksum": snapshot_manifest["checksum"],
        "latest_session": sessions[-1].isoformat(),
        "market_data": {
            "calendar": "XNYS",
            "expected_sessions": [session.isoformat() for session in sessions],
            "price_basis": "raw_tradeable",
            "volume_basis": "raw_shares",
            "adjusted_close_basis": "split_and_dividend_adjusted",
            "corporate_action_evidence": corporate_action_evidence
            or {
                "status": "unavailable",
                "reason": "source_does_not_publish_point_in_time_actions",
            },
            **(
                {
                    "membership_manifest": "development-membership.json",
                    "symbols": membership_symbols,
                    "prediction_assets": membership_symbols,
                }
                if membership_symbols is not None
                else {}
            ),
        },
        "files": files,
    }
    manifest = {**base_manifest, "context_checksum": canonical_checksum(base_manifest)}
    manifest_path = context_root / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    now = datetime(2026, 8, 17, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id=run_id,
                mode="live",
                question="Test point in time panel",
                max_rounds=3,
                include_trading_reports=False,
                state="succeeded",
                current_node="complete",
                completed_rounds=3,
                context_id=context_id,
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
                id=context_id,
                run_id=run_id,
                checksum=manifest["context_checksum"],
                relative_path=f"runs/{run_id}/context/manifest.json",
                manifest_json=manifest,
                created_at=now,
            )
        )


def _source_snapshot(
    store: SnapshotStore,
    sessions: tuple[date, ...],
    *,
    snapshot_id: str,
    margin: float = 0.25,
    include_market: bool = True,
    include_sec: bool = True,
    include_bars: bool = True,
) -> dict[str, Any]:
    calendar = xcals.get_calendar("XNYS")
    first_filed_session = sessions[300]
    amendment_session = sessions[340]
    first_available = calendar.session_close(pd.Timestamp(first_filed_session))
    amendment_available = calendar.session_close(pd.Timestamp(amendment_session))
    facts = pd.DataFrame(
        [
            {
                "ticker": "AAPL",
                "tag": "margin",
                "value": margin,
                "unit": "ratio",
                "period_start": sessions[220],
                "period_end": sessions[280],
                "fiscal_year": 2023,
                "fiscal_period": "Q1",
                "form": "10-Q",
                "filing_date": first_available.date(),
                "accepted_at": first_available,
                "available_at": first_available,
                "accession": "aapl-q1-original",
            },
            {
                "ticker": "AAPL",
                "tag": "margin",
                "value": margin + 0.05,
                "unit": "ratio",
                "period_start": sessions[220],
                "period_end": sessions[280],
                "fiscal_year": 2023,
                "fiscal_period": "Q1",
                "form": "10-Q/A",
                "filing_date": amendment_available.date(),
                "accepted_at": amendment_available,
                "available_at": amendment_available,
                "accession": "aapl-q1-amended",
            },
        ]
    )
    market = pd.DataFrame(
        [
            {"session": session, "series": series, "value": value + index * 0.01}
            for index, session in enumerate(sessions)
            for series, value in (("SPY", 200.0), ("QQQ", 180.0), ("VIX", 20.0))
        ]
    )
    universe = pd.DataFrame(
        [
            {
                "effective_date": sessions[0],
                "ticker": ticker,
                "source": "test",
                "version": "v1",
                "checksum": "a" * 64,
            }
            for ticker in ("AAPL", "MSFT")
        ]
    )
    current = pd.DataFrame(
        [
            {
                "ticker": ticker,
                "observed_at": calendar.session_close(pd.Timestamp(sessions[-1])),
                "available_at": calendar.session_close(pd.Timestamp(sessions[-1])),
                "net_margin": 0.99,
                "factor_coverage": 1.0,
                "provider": "sec-edgar",
            }
            for ticker in ("AAPL", "MSFT")
        ]
    )
    frames = {
        "universe_history": universe,
        "fundamentals": current,
    }
    if include_bars:
        frames["bars"] = pd.DataFrame(
            [
                {"session": session, "ticker": ticker, "adjusted_close": 100.0 + index}
                for index, session in enumerate(sessions)
                for ticker in ("AAPL", "MSFT")
            ]
        )
    if include_sec:
        frames["sec_facts"] = facts
    if include_market:
        frames["market"] = market
    staged = store.stage(snapshot_id, DataMode.LIVE, frames, {"provider": "test"})
    return store.promote(staged)


def _persist_source_snapshot(
    database: Database,
    manifest: dict[str, Any],
    latest_session: date,
    *,
    active: bool,
) -> None:
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id=manifest["snapshot_id"],
                mode="live",
                state="fresh",
                latest_session=latest_session,
                manifest_json=manifest,
                checksum=manifest["checksum"],
                active=active,
                created_at=datetime(2026, 8, 17, tzinfo=UTC),
            )
        )


@pytest.fixture
def panel_setup(tmp_path: Path) -> dict[str, Any]:
    sessions = _sessions()
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    pinned = _source_snapshot(store, sessions, snapshot_id="snapshot-pinned")
    _persist_source_snapshot(database, pinned, sessions[-1], active=True)
    context_root = tmp_path / "quant-research"
    _write_context(
        context_root,
        database,
        context_id="context-pinned",
        snapshot_manifest=pinned,
        sessions=sessions,
    )
    price_factor = _add_factor(database, _recipe(FactorSource.PRICE_VOLUME, "momentum_12_1"))
    sec_factor = _add_factor(database, _recipe(FactorSource.SEC, "sec_margin"))
    builder = PointInTimePanelBuilder(database, store, context_root)
    return {
        "builder": builder,
        "database": database,
        "store": store,
        "context_root": context_root,
        "sessions": sessions,
        "pinned": pinned,
        "price_factor": price_factor,
        "sec_factor": sec_factor,
    }


def test_sec_value_and_amendment_are_visible_only_after_filed_at(
    panel_setup: dict[str, Any],
) -> None:
    panel = panel_setup["builder"].build(
        panel_setup["sec_factor"], "context-pinned", agent_visible=False
    )
    sessions = panel_setup["sessions"]

    before = panel.features.loc[
        panel.features["session"].eq(sessions[299]) & panel.features["ticker"].eq("AAPL")
    ]
    original = panel.features.loc[
        panel.features["session"].eq(sessions[300]) & panel.features["ticker"].eq("AAPL")
    ]
    amended = panel.features.loc[
        panel.features["session"].eq(sessions[340]) & panel.features["ticker"].eq("AAPL")
    ]
    assert before["sec_margin"].isna().all()
    assert original["sec_margin"].tolist() == [pytest.approx(0.25)]
    assert amended["sec_margin"].tolist() == [pytest.approx(0.30)]
    assert panel.features.loc[
        panel.features["session"].lt(sessions[340]), "sec_margin"
    ].max() == pytest.approx(0.25)


def test_current_fundamentals_never_backfill_history(panel_setup: dict[str, Any]) -> None:
    panel = panel_setup["builder"].build(
        panel_setup["sec_factor"], "context-pinned", agent_visible=False
    )

    assert not panel.features["sec_margin"].eq(0.99).any()


def test_sec_materializes_only_referenced_tag_and_preserves_period_end(
    panel_setup: dict[str, Any],
) -> None:
    decision = datetime(2025, 5, 2, 20, tzinfo=UTC)
    features = pd.DataFrame(
        [{"session": date(2025, 5, 2), "ticker": "AAPL", "decision_at": decision}]
    )
    facts = pd.DataFrame(
        [
            {
                "ticker": "AAPL",
                "tag": tag,
                "value": value,
                "unit": "ratio",
                "period_start": date(2025, 1, 1),
                "period_end": date(2025, 3, 31),
                "fiscal_year": 2025,
                "fiscal_period": "Q1",
                "form": "10-Q",
                "filing_date": date(2025, 5, 2),
                "accepted_at": datetime(2025, 5, 2, 4, tzinfo=UTC),
                "available_at": datetime(2025, 5, 2, 4, tzinfo=UTC),
                "accession": f"a-{tag}",
            }
            for tag, value in (("margin", 0.25), ("unusedTag", 99.0))
        ],
        columns=_SEC_COLUMNS,
    )

    result = panel_setup["builder"]._sec_features(
        features,
        facts,
        _recipe(FactorSource.SEC, "sec_margin"),
    )

    assert result.loc[0, "sec_margin"] == pytest.approx(0.25)
    assert result.loc[0, "sec_margin_period_end"] == date(2025, 3, 31)
    assert "sec_unused_tag" not in result


def test_sec_fixed_candidates_use_the_ttm_materializer(
    panel_setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    decision = datetime(2025, 5, 2, 20, tzinfo=UTC)
    features = pd.DataFrame(
        [
            {
                "session": date(2025, 5, 2),
                "ticker": "AAPL",
                "decision_at": decision,
                "close": 100.0,
            }
        ]
    )
    facts = pd.DataFrame(
        [
            {
                "ticker": "AAPL",
                "tag": "NetIncomeLoss",
                "value": 1.0,
                "unit": "USD",
                "period_start": date(2025, 1, 1),
                "period_end": date(2025, 3, 31),
                "fiscal_year": 2025,
                "fiscal_period": "Q1",
                "form": "10-Q",
                "filing_date": date(2025, 5, 1),
                "accepted_at": datetime(2025, 5, 1, 20, tzinfo=UTC),
                "available_at": datetime(2025, 5, 1, 20, tzinfo=UTC),
                "accession": "q1",
            }
        ],
        columns=_SEC_COLUMNS,
    )
    observed: dict[str, object] = {}

    def fake_materializer(
        source_features: pd.DataFrame,
        source_facts: pd.DataFrame,
        columns: tuple[str, ...],
    ) -> pd.DataFrame:
        observed["facts"] = source_facts.copy(deep=True)
        observed["columns"] = columns
        result = source_features.copy(deep=True)
        result["sec_quality"] = 0.5
        return result

    monkeypatch.setattr(point_in_time_module, "materialize_sec_four_factors", fake_materializer)
    result = panel_setup["builder"]._sec_features(features, facts, FOUR_FACTOR_RECIPES[0])

    assert result.loc[0, "sec_quality"] == pytest.approx(0.5)
    assert observed["columns"] == ("sec_quality",)
    pd.testing.assert_frame_equal(observed["facts"], facts)


def test_sec_same_availability_selects_newest_period(
    panel_setup: dict[str, Any],
) -> None:
    decision = datetime(2025, 8, 2, 20, tzinfo=UTC)
    features = pd.DataFrame(
        [{"session": date(2025, 8, 2), "ticker": "AAPL", "decision_at": decision}]
    )
    rows = []
    for fiscal_period, period_end in (("Q1", date(2025, 3, 31)), ("Q2", date(2025, 6, 30))):
        rows.append(
            {
                "ticker": "AAPL",
                "tag": "margin",
                "value": 0.25,
                "unit": "ratio",
                "period_start": date(2025, 1, 1),
                "period_end": period_end,
                "fiscal_year": 2025,
                "fiscal_period": fiscal_period,
                "form": "10-Q",
                "filing_date": date(2025, 8, 2),
                "accepted_at": datetime(2025, 8, 2, 4, tzinfo=UTC),
                "available_at": datetime(2025, 8, 2, 4, tzinfo=UTC),
                "accession": f"a-{fiscal_period}",
            }
        )

    result = panel_setup["builder"]._sec_features(
        features,
        pd.DataFrame(rows, columns=_SEC_COLUMNS),
        _recipe(FactorSource.SEC, "sec_margin"),
    )

    assert result.loc[0, "sec_margin_period_end"] == date(2025, 6, 30)


def test_sec_newer_period_is_not_overridden_by_late_older_period_amendment(
    panel_setup: dict[str, Any],
) -> None:
    decision = datetime(2025, 10, 1, 20, tzinfo=UTC)
    features = pd.DataFrame(
        [{"session": date(2025, 10, 1), "ticker": "AAPL", "decision_at": decision}]
    )
    facts = pd.DataFrame(
        [
            {
                "ticker": "AAPL",
                "tag": "margin",
                "value": 0.30,
                "unit": "ratio",
                "period_start": date(2025, 4, 1),
                "period_end": date(2025, 6, 30),
                "fiscal_year": 2025,
                "fiscal_period": "Q2",
                "form": "10-Q",
                "filing_date": date(2025, 8, 1),
                "accepted_at": datetime(2025, 8, 1, 20, tzinfo=UTC),
                "available_at": datetime(2025, 8, 1, 20, tzinfo=UTC),
                "accession": "q2",
            },
            {
                "ticker": "AAPL",
                "tag": "margin",
                "value": 0.20,
                "unit": "ratio",
                "period_start": date(2025, 1, 1),
                "period_end": date(2025, 3, 31),
                "fiscal_year": 2025,
                "fiscal_period": "Q1",
                "form": "10-Q/A",
                "filing_date": date(2025, 9, 1),
                "accepted_at": datetime(2025, 9, 1, 20, tzinfo=UTC),
                "available_at": datetime(2025, 9, 1, 20, tzinfo=UTC),
                "accession": "q1-amended",
            },
        ],
        columns=_SEC_COLUMNS,
    )

    result = panel_setup["builder"]._sec_features(
        features, facts, _recipe(FactorSource.SEC, "sec_margin")
    )

    assert result.loc[0, "sec_margin"] == pytest.approx(0.30)
    assert result.loc[0, "sec_margin_period_end"] == date(2025, 6, 30)


def test_sec_duration_fact_selects_single_quarter_over_same_filing_ytd_value(
    panel_setup: dict[str, Any],
) -> None:
    decision = datetime(2025, 11, 2, 20, tzinfo=UTC)
    features = pd.DataFrame(
        [{"session": date(2025, 11, 2), "ticker": "AAPL", "decision_at": decision}]
    )
    base = {
        "ticker": "AAPL",
        "tag": "NetIncomeLoss",
        "unit": "USD",
        "period_end": date(2025, 9, 30),
        "fiscal_year": 2025,
        "fiscal_period": "Q3",
        "form": "10-Q",
        "filing_date": date(2025, 11, 1),
        "accepted_at": datetime(2025, 11, 1, 20, tzinfo=UTC),
        "available_at": datetime(2025, 11, 1, 20, tzinfo=UTC),
        "accession": "q3",
    }
    facts = pd.DataFrame(
        [
            {**base, "value": 900.0, "period_start": date(2025, 1, 1)},
            {**base, "value": 400.0, "period_start": date(2025, 7, 1)},
        ],
        columns=_SEC_COLUMNS,
    )

    result = panel_setup["builder"]._sec_features(
        features, facts, _recipe(FactorSource.SEC, "sec_net_income_loss")
    )

    assert result.loc[0, "sec_net_income_loss"] == pytest.approx(400.0)
    assert result.loc[0, "sec_net_income_loss_accession"] == "q3"


def test_sec_same_period_and_filed_at_with_different_accessions_fails_closed(
    panel_setup: dict[str, Any],
) -> None:
    decision = datetime(2025, 8, 2, 20, tzinfo=UTC)
    features = pd.DataFrame(
        [{"session": date(2025, 8, 2), "ticker": "AAPL", "decision_at": decision}]
    )
    base = {
        "ticker": "AAPL",
        "tag": "margin",
        "unit": "ratio",
        "period_start": date(2025, 4, 1),
        "period_end": date(2025, 6, 30),
        "fiscal_year": 2025,
        "fiscal_period": "Q2",
        "form": "10-Q",
        "filing_date": date(2025, 8, 1),
        "accepted_at": datetime(2025, 8, 1, 20, tzinfo=UTC),
        "available_at": datetime(2025, 8, 1, 20, tzinfo=UTC),
    }
    facts = pd.DataFrame(
        [
            {**base, "value": 0.30, "accession": "accession-a"},
            {**base, "value": 0.31, "accession": "accession-b"},
        ],
        columns=_SEC_COLUMNS,
    )

    with pytest.raises(ValueError, match="ambiguous"):
        panel_setup["builder"]._sec_features(
            features, facts, _recipe(FactorSource.SEC, "sec_margin")
        )


def test_panel_keeps_universe_members_without_price_outcomes(
    panel_setup: dict[str, Any],
) -> None:
    _write_context(
        panel_setup["context_root"],
        panel_setup["database"],
        context_id="context-aapl-only",
        snapshot_manifest=panel_setup["pinned"],
        sessions=panel_setup["sessions"],
        tickers=("AAPL",),
    )

    panel = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-aapl-only", agent_visible=False
    )

    aapl = panel.features.loc[panel.features["ticker"].eq("AAPL")]
    msft = panel.features.loc[panel.features["ticker"].eq("MSFT")]
    missing_outcomes = panel.forward_returns.loc[panel.forward_returns["ticker"].eq("MSFT")]

    assert len(msft) == len(aapl)
    assert msft["adjusted_close"].isna().all()
    assert len(missing_outcomes) == len(
        panel.forward_returns.loc[panel.forward_returns["ticker"].eq("AAPL")]
    )
    assert missing_outcomes["outcome_session_60d"].notna().all()
    assert missing_outcomes["forward_return_60d"].isna().all()


def test_builder_uses_checksum_bound_frozen_membership_instead_of_broad_source_universe(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    _write_context(
        panel_setup["context_root"],
        panel_setup["database"],
        context_id="context-frozen-aapl-membership",
        snapshot_manifest=panel_setup["pinned"],
        sessions=sessions,
        tickers=("AAPL",),
        membership_by_session={session: ("AAPL",) for session in sessions},
    )
    factor_id = _add_factor(
        panel_setup["database"],
        _recipe(FactorSource.PRICE_VOLUME, "adjusted_close"),
    )

    panel = panel_setup["builder"].build(
        factor_id,
        "context-frozen-aapl-membership",
        agent_visible=False,
    )

    assert set(panel.universe["ticker"]) == {"AAPL"}
    assert panel.coverage.price_market_sessions == len(panel.development_sessions)
    assert panel.coverage.median_coverage == 1.0


def test_expected_session_axis_keeps_missing_day_and_stable_final_holdout(tmp_path: Path) -> None:
    sessions = _sessions(1513)
    missing_session = sessions[1000]
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    pinned = _source_snapshot(store, sessions, snapshot_id="snapshot-long")
    _persist_source_snapshot(database, pinned, sessions[-1], active=True)
    context_root = tmp_path / "quant-research"
    _write_context(
        context_root,
        database,
        context_id="context-long-sparse",
        snapshot_manifest=pinned,
        sessions=sessions,
        missing_sessions_by_ticker={"AAPL": {missing_session}},
    )
    _write_context(
        context_root,
        database,
        context_id="context-long-complete",
        snapshot_manifest=pinned,
        sessions=sessions,
    )
    factor_id = _add_factor(database, _recipe(FactorSource.PRICE_VOLUME, "momentum_12_1"))

    panel = PointInTimePanelBuilder(database, store, context_root).build(
        factor_id, "context-long-sparse", agent_visible=False
    )
    baseline = PointInTimePanelBuilder(database, store, context_root).build(
        factor_id, "context-long-complete", agent_visible=False
    )

    mature_sessions = sessions[:-60]
    expected_holdout = mature_sessions[-FACTOR_PROMOTION_V1.holdout_sessions :]
    missing = panel.features.loc[
        panel.features["session"].eq(missing_session) & panel.features["ticker"].eq("AAPL")
    ]
    missing_universe = panel.universe.loc[
        panel.universe["session"].eq(missing_session) & panel.universe["ticker"].eq("AAPL")
    ]
    missing_session_index = sessions.index(missing_session)
    preceding = panel.forward_returns.loc[
        panel.forward_returns["session"].eq(sessions[missing_session_index - 60])
        & panel.forward_returns["ticker"].eq("AAPL")
    ]
    missing_returns = panel.forward_returns.loc[
        panel.forward_returns["session"].eq(missing_session)
        & panel.forward_returns["ticker"].eq("AAPL")
    ]
    assert panel.holdout_sessions == expected_holdout
    assert panel.holdout_sessions == baseline.holdout_sessions
    assert panel.development_sessions == mature_sessions[: -len(expected_holdout)]
    assert set(panel.features["session"]) == set(mature_sessions)
    assert set(panel.universe["session"]) == set(mature_sessions)
    assert len(missing) == 1 and missing["adjusted_close"].isna().all()
    assert len(missing_universe) == 1
    assert set(sessions[-60:]).isdisjoint(panel.features["session"])
    assert preceding["outcome_session_60d"].tolist() == [missing_session]
    assert preceding["forward_return_60d"].isna().all()
    assert missing_returns["outcome_session_60d"].tolist() == [sessions[missing_session_index + 60]]
    assert missing_returns["forward_return_60d"].isna().all()
    assert panel.coverage.price_market_sessions == baseline.coverage.price_market_sessions - 1


def test_agent_panel_excludes_holdout_and_returns_that_depend_on_it(
    panel_setup: dict[str, Any],
) -> None:
    builder = panel_setup["builder"]
    agent = builder.build(panel_setup["price_factor"], "context-pinned", agent_visible=True)
    judge = builder.build(panel_setup["price_factor"], "context-pinned", agent_visible=False)

    assert agent.holdout_sessions == ()
    assert len(judge.holdout_sessions) == FACTOR_PROMOTION_V1.holdout_sessions
    assert set(agent.manifest["partitions"]) == {"development_sessions"}
    assert set(judge.manifest["partitions"]) == {"development_sessions", "holdout_sessions"}
    serialized_agent_manifest = json.dumps(dict(agent.manifest), sort_keys=True)
    assert "holdout" not in serialized_agent_manifest
    assert all(
        session.isoformat() not in serialized_agent_manifest for session in judge.holdout_sessions
    )
    assert set(agent.features["session"]).isdisjoint(judge.holdout_sessions)
    assert set(agent.forward_returns["session"]).isdisjoint(judge.holdout_sessions)
    first_holdout = judge.holdout_sessions[0]
    assert agent.forward_returns["outcome_session_60d"].max() < first_holdout
    assert judge.forward_returns["forward_return_60d"].notna().all()
    assert set(judge.forward_returns["session"]) == set(
        judge.development_sessions + judge.holdout_sessions
    )


def test_agent_research_panel_rejects_holdout_partition_in_manifest(
    panel_setup: dict[str, Any],
) -> None:
    agent = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-pinned", agent_visible=True
    )
    manifest = json.loads(json.dumps(dict(agent.manifest)))
    manifest["partitions"]["holdout_sessions"] = ["2026-01-02"]

    with pytest.raises(ValueError, match="partition|authority"):
        ResearchPanel(
            factor_version_id=agent.factor_version_id,
            context_snapshot_id=agent.context_snapshot_id,
            features=agent.features,
            forward_returns=agent.forward_returns,
            universe=agent.universe,
            coverage=agent.coverage,
            manifest_checksum=canonical_checksum(manifest),
            development_sessions=agent.development_sessions,
            holdout_sessions=(),
            manifest=manifest,
        )


def test_forward_returns_use_only_future_close_and_are_independent_of_features(
    panel_setup: dict[str, Any],
) -> None:
    first = panel_setup["builder"].build(
        panel_setup["sec_factor"], "context-pinned", agent_visible=False
    )
    sessions = panel_setup["sessions"]
    second_manifest = _source_snapshot(
        panel_setup["store"], sessions, snapshot_id="snapshot-other", margin=0.75
    )
    _persist_source_snapshot(panel_setup["database"], second_manifest, sessions[-1], active=False)
    _write_context(
        panel_setup["context_root"],
        panel_setup["database"],
        context_id="context-other",
        snapshot_manifest=second_manifest,
        sessions=sessions,
    )
    second = panel_setup["builder"].build(
        panel_setup["sec_factor"], "context-other", agent_visible=False
    )

    pd.testing.assert_frame_equal(first.forward_returns, second.forward_returns)
    assert first.features["sec_margin"].max() != second.features["sec_margin"].max()
    assert first.manifest_checksum != second.manifest_checksum


def test_builder_uses_pinned_context_not_active_snapshot(panel_setup: dict[str, Any]) -> None:
    _source_snapshot(
        panel_setup["store"],
        panel_setup["sessions"],
        snapshot_id="snapshot-active-but-forbidden",
        margin=9.0,
    )

    panel = panel_setup["builder"].build(
        panel_setup["sec_factor"], "context-pinned", agent_visible=False
    )

    assert panel.features["sec_margin"].max() == pytest.approx(0.30)


def test_builder_accepts_checksum_bound_complete_corporate_action_evidence(
    panel_setup: dict[str, Any],
) -> None:
    payload = {
        "schema_version": 1,
        "source": "alpaca-twelve-corporate-actions-v2",
        "symbols": ["AAPL", "MSFT"],
        "start": panel_setup["sessions"][0].isoformat(),
        "end": panel_setup["sessions"][-1].isoformat(),
        "receipt_ids": ["a" * 64],
        "match_checksums": ["b" * 64],
        "actions": [
            {
                "match_checksum": "b" * 64,
                "kind": "split",
                "ticker": "AAPL",
                "ex_session": panel_setup["sessions"][300].isoformat(),
                "record_session": None,
                "payable_date": None,
                "available_at": "2021-03-12T14:30:00+00:00",
                "ratio": "4",
                "cash_per_share": None,
            }
        ],
    }
    _write_context(
        panel_setup["context_root"],
        panel_setup["database"],
        context_id="context-complete-actions",
        snapshot_manifest=panel_setup["pinned"],
        sessions=panel_setup["sessions"],
        corporate_action_evidence={
            "status": "complete",
            "source": payload["source"],
            "artifact": "market-evidence/corporate-actions.json",
            "match_checksums": payload["match_checksums"],
            "receipt_ids": payload["receipt_ids"],
        },
        corporate_action_payload=payload,
    )

    panel = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-complete-actions", agent_visible=False
    )

    assert panel.features.empty is False
    assert "context:market-evidence/corporate-actions.json" in panel.manifest["inputs"]


def test_manifest_is_deterministic_and_covers_schema_factor_context_and_policy(
    panel_setup: dict[str, Any],
) -> None:
    first = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-pinned", agent_visible=False
    )
    second = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-pinned", agent_visible=False
    )

    assert first is second
    assert first.manifest_checksum == second.manifest_checksum
    assert first.manifest["factor_version_id"] == panel_setup["price_factor"]
    assert first.manifest["context_snapshot_id"] == "context-pinned"
    assert first.manifest["policy"] == asdict(FACTOR_PROMOTION_V1)
    assert first.manifest["partitions"]["development_sessions"] == [
        session.isoformat() for session in first.development_sessions
    ]
    assert first.manifest["partitions"]["holdout_sessions"] == [
        session.isoformat() for session in first.holdout_sessions
    ]
    assert set(first.manifest["inputs"]) >= {"context", "market", "universe_history"}
    assert "sec_facts" not in first.manifest["inputs"]
    assert all("schema" in item and "sha256" in item for item in first.manifest["inputs"].values())


def test_builder_reuses_verified_price_features_within_one_frozen_context(
    panel_setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    builder = panel_setup["builder"]
    calls = {"context_prices": 0, "universe": 0, "price_features": 0, "forward_returns": 0}
    for name in calls:
        original = getattr(builder, f"_{name}")

        def counted(*args, _name=name, _original=original, **kwargs):  # type: ignore[no-untyped-def]
            calls[_name] += 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(builder, f"_{name}", counted)

    builder.build(panel_setup["price_factor"], "context-pinned", agent_visible=True)
    builder.build(panel_setup["sec_factor"], "context-pinned", agent_visible=True)

    assert calls == {
        "context_prices": 1,
        "universe": 1,
        "price_features": 1,
        "forward_returns": 1,
    }


def test_builder_reuses_complete_price_panel_for_distinct_price_recipes(
    panel_setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    builder = panel_setup["builder"]
    second_factor = _add_factor(
        panel_setup["database"],
        _recipe(FactorSource.PRICE_VOLUME, "volatility_63d"),
    )
    calls = {"context_prices": 0, "universe": 0, "forward_returns": 0}

    for name in calls:
        original = getattr(builder, f"_{name}")

        def counted(*args, _name=name, _original=original, **kwargs):  # type: ignore[no-untyped-def]
            calls[_name] += 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(builder, f"_{name}", counted)

    first = builder.build(panel_setup["price_factor"], "context-pinned", agent_visible=True)
    second = builder.build(second_factor, "context-pinned", agent_visible=True)

    assert calls == {"context_prices": 1, "universe": 1, "forward_returns": 1}
    assert first.factor_version_id == panel_setup["price_factor"]
    assert second.factor_version_id == second_factor
    assert first.features.equals(second.features)
    assert second.manifest["factor_version_id"] == second_factor
    assert set(second.coverage.missing_by_feature) == {"volatility_63d"}
    assert 0.0 < second.coverage.missing_by_feature["volatility_63d"] < 1.0


def test_research_panel_deep_copies_constructor_inputs(panel_setup: dict[str, Any]) -> None:
    built = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-pinned", agent_visible=False
    )
    features = built.features.copy(deep=True)
    features["nested_identity"] = [["safe"] for _ in range(len(features))]
    returns = built.forward_returns.copy(deep=True)
    universe = built.universe.copy(deep=True)
    manifest = json.loads(json.dumps(dict(built.manifest)))
    manifest["outputs"]["features"] = {
        "sha256": _frame_checksum(features),
        "schema": {column: str(dtype) for column, dtype in features.dtypes.items()},
    }
    manifest_checksum = canonical_checksum(manifest)
    panel = ResearchPanel(
        factor_version_id=built.factor_version_id,
        context_snapshot_id=built.context_snapshot_id,
        features=features,
        forward_returns=returns,
        universe=universe,
        coverage=built.coverage,
        manifest_checksum=manifest_checksum,
        development_sessions=built.development_sessions,
        holdout_sessions=built.holdout_sessions,
        manifest=manifest,
    )

    features.loc[:, "ticker"] = "MUTATED"
    features.at[0, "nested_identity"].append("MUTATED")
    returns.loc[:, "forward_return_20d"] = 999.0
    universe.loc[:, "ticker"] = "MUTATED"

    assert not panel.features["ticker"].eq("MUTATED").any()
    assert panel.features.at[0, "nested_identity"] == ["safe"]
    assert not panel.forward_returns["forward_return_20d"].eq(999.0).any()
    assert not panel.universe["ticker"].eq("MUTATED").any()
    assert panel.manifest_checksum == manifest_checksum


def test_research_panel_rejects_stale_manifest_identity_and_outputs(
    panel_setup: dict[str, Any],
) -> None:
    built = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-pinned", agent_visible=False
    )
    stale = dict(built.manifest)
    stale["factor_version_id"] = "factor-stale"

    with pytest.raises(ValueError, match="manifest"):
        ResearchPanel(
            factor_version_id=built.factor_version_id,
            context_snapshot_id=built.context_snapshot_id,
            features=built.features,
            forward_returns=built.forward_returns,
            universe=built.universe,
            coverage=built.coverage,
            manifest_checksum=built.manifest_checksum,
            development_sessions=built.development_sessions,
            holdout_sessions=built.holdout_sessions,
            manifest=stale,
        )


def test_research_panel_rejects_semantically_invalid_partition_identity(
    panel_setup: dict[str, Any],
) -> None:
    built = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-pinned", agent_visible=False
    )
    manifest = json.loads(json.dumps(dict(built.manifest)))
    manifest["partitions"]["holdout_sessions"] = manifest["partitions"]["holdout_sessions"][:-1]

    with pytest.raises(ValueError, match="partition|holdout"):
        ResearchPanel(
            factor_version_id=built.factor_version_id,
            context_snapshot_id=built.context_snapshot_id,
            features=built.features,
            forward_returns=built.forward_returns,
            universe=built.universe,
            coverage=built.coverage,
            manifest_checksum=canonical_checksum(manifest),
            development_sessions=built.development_sessions,
            holdout_sessions=built.holdout_sessions,
            manifest=manifest,
        )


def test_builder_does_not_read_or_validate_unrequired_snapshot_frames(
    panel_setup: dict[str, Any],
) -> None:
    unused = (
        panel_setup["store"].root
        / DataMode.LIVE.value
        / panel_setup["pinned"]["snapshot_id"]
        / "fundamentals.parquet"
    )
    unused.write_bytes(b"corrupt unused frame")

    panel = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-pinned", agent_visible=False
    )

    assert not panel.features.empty


@pytest.mark.parametrize(
    ("factor_source", "column", "missing_input"),
    [
        (FactorSource.PRICE_VOLUME, "momentum_12_1", "market"),
        (FactorSource.SEC, "sec_margin", "sec_facts"),
    ],
)
def test_builder_records_absent_declared_optional_source_without_loading_unused_bars(
    tmp_path: Path,
    factor_source: FactorSource,
    column: str,
    missing_input: str,
) -> None:
    sessions = _sessions()
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    manifest = _source_snapshot(
        store,
        sessions,
        snapshot_id=f"snapshot-no-{missing_input}",
        include_market=False,
        include_sec=False,
        include_bars=False,
    )
    _persist_source_snapshot(database, manifest, sessions[-1], active=True)
    context_root = tmp_path / "quant-research"
    _write_context(
        context_root,
        database,
        context_id=f"context-no-{missing_input}",
        snapshot_manifest=manifest,
        sessions=sessions,
    )
    factor_id = _add_factor(database, _recipe(factor_source, column))

    panel = PointInTimePanelBuilder(database, store, context_root).build(
        factor_id, f"context-no-{missing_input}", agent_visible=False
    )

    assert panel.manifest["inputs"][missing_input] == {
        "available": False,
        "path": None,
        "rows": 0,
        "sha256": None,
        "schema": None,
    }
    assert "bars" not in panel.manifest["inputs"]
    assert panel.coverage.source_qualified[missing_input.removesuffix("_facts")] is False
    if factor_source is FactorSource.SEC:
        assert panel.features[column].isna().all()


def test_research_panel_returns_defensive_frame_copies(panel_setup: dict[str, Any]) -> None:
    panel = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-pinned", agent_visible=False
    )

    first = panel.features
    first.loc[:, "ticker"] = "MUTATED"
    second = panel.features
    returned = panel.forward_returns
    returned.loc[:, "forward_return_20d"] = 999.0

    assert not second["ticker"].eq("MUTATED").any()
    assert not panel.forward_returns["forward_return_20d"].eq(999.0).any()
    assert panel.manifest["outputs"]["features"]["sha256"] == _frame_checksum(second)


def test_visible_join_rejects_naive_duplicate_and_future_observations() -> None:
    decision = datetime(2025, 4, 30, 20, tzinfo=UTC)
    sessions = pd.DataFrame(
        [{"session": date(2025, 4, 30), "ticker": "AAPL", "decision_at": decision}]
    )
    naive = pd.DataFrame(
        [{"ticker": "AAPL", "available_at": datetime(2025, 4, 30, 19), "value": 1.0}]
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        _visible_join(sessions, naive, available_column="available_at")

    duplicate = pd.DataFrame(
        [
            {"ticker": "AAPL", "available_at": decision, "value": 1.0},
            {"ticker": "AAPL", "available_at": decision, "value": 2.0},
        ]
    )
    with pytest.raises(ValueError, match="duplicate"):
        _visible_join(sessions, duplicate, available_column="available_at")

    future = pd.DataFrame(
        [{"ticker": "AAPL", "available_at": decision + timedelta(seconds=1), "value": 1.0}]
    )
    with pytest.raises(ValueError, match="decision"):
        _visible_join(sessions, future, available_column="available_at")

    observations = pd.DataFrame([{"ticker": "AAPL", "available_at": decision, "value": 1.0}])
    observed_after_decision = observations.assign(observed_at=decision + timedelta(seconds=1))
    with pytest.raises(ValueError, match="observed_at exceeds"):
        _visible_join(
            sessions,
            observed_after_decision,
            available_column="available_at",
        )

    naive_observed = observations.assign(observed_at=datetime(2025, 4, 30, 19))
    with pytest.raises(ValueError, match="observed_at must be timezone-aware"):
        _visible_join(sessions, naive_observed, available_column="available_at")


def test_beta_uses_the_pinned_context_benchmark(panel_setup: dict[str, Any]) -> None:
    panel = panel_setup["builder"].build(
        panel_setup["price_factor"], "context-pinned", agent_visible=False
    )
    sessions = panel_setup["sessions"]
    target = sessions[400]
    aapl = _bars(sessions, "AAPL", 0.0).set_index("date")["close"].pct_change()
    spy = pd.Series(
        200.0 + np.arange(len(sessions), dtype=float) * 0.04,
        index=[item.isoformat() for item in sessions],
    ).pct_change()
    expected = (
        aapl.rolling(252, min_periods=252).cov(spy).div(spy.rolling(252, min_periods=252).var())
    )

    actual = panel.features.loc[
        panel.features["session"].eq(target) & panel.features["ticker"].eq("AAPL"),
        "beta_252d",
    ].iloc[0]
    assert actual == pytest.approx(expected.loc[target.isoformat()])


def test_rolling_drawdown_uses_each_running_peak(panel_setup: dict[str, Any]) -> None:
    sessions = _sessions(253)
    close = np.full(len(sessions), 150.0)
    close[100] = 200.0
    close[200] = 100.0
    prices = pd.DataFrame({"session": sessions, "ticker": "AAPL", "adjusted_close": close})
    universe = prices[["session", "ticker"]].copy()
    benchmark = pd.Series(200.0 + np.arange(len(sessions), dtype=float), index=sessions)

    features = panel_setup["builder"]._price_features(prices, universe, benchmark)

    assert features.iloc[-1]["max_drawdown_252d"] == pytest.approx(0.5)


def test_builder_rejects_mixed_context_and_snapshot_modes(panel_setup: dict[str, Any]) -> None:
    _write_context(
        panel_setup["context_root"],
        panel_setup["database"],
        context_id="context-demo",
        snapshot_manifest=panel_setup["pinned"],
        sessions=panel_setup["sessions"],
        mode="demo",
    )

    with pytest.raises(ValueError, match="LIVE|mode"):
        panel_setup["builder"].build(
            panel_setup["price_factor"], "context-demo", agent_visible=False
        )


def _add_news_run(
    database: Database,
    *,
    run_id: str,
    session_date: date,
    tickers: tuple[str, ...],
    provider_status: str,
    completed_at: datetime | None = None,
    symbols_polled: int | None = None,
    symbols_pending: int = 0,
    requested_providers: tuple[str, ...] = ("alpaca",),
) -> None:
    calendar = xcals.get_calendar("XNYS")
    close = calendar.session_close(pd.Timestamp(session_date)).to_pydatetime()
    terminal_at = completed_at or close - timedelta(minutes=1)
    universe_id = f"universe-{run_id}"
    with database.session_factory.begin() as session:
        session.add(
            NewsUniverseSnapshotORM(
                id=universe_id,
                screening_id=None,
                market_snapshot_id=None,
                mode="live",
                source_state="latest_screening",
                symbol_count=len(tickers),
                created_at=close,
            )
        )
        session.add_all(
            NewsUniverseSymbolORM(
                universe_id=universe_id,
                ticker=ticker,
                name=ticker,
                sector="Technology",
                cik=None,
                rank=index + 1,
                is_top30=True,
                is_holding=False,
            )
            for index, ticker in enumerate(tickers)
        )
        session.flush()
        terminal = "succeeded" if provider_status == "succeeded" else "failed"
        session.add(
            NewsIngestionRunORM(
                id=run_id,
                generic_run_id=None,
                phase="fixed",
                mode="live",
                slot=run_id,
                scheduled_for=close,
                started_at=terminal_at - timedelta(minutes=2),
                completed_at=terminal_at,
                status=terminal,
                universe_id=universe_id,
                requested_providers_json=list(requested_providers),
                source_count=0,
                event_count=0,
                symbol_count=len(tickers),
                unmatched_count=0,
                report_id=None,
                error_summary_json=None,
            )
        )
        session.add(
            NewsProviderRunItemORM(
                run_id=run_id,
                provider="alpaca",
                status=provider_status,
                requests_used=1,
                items_received=0,
                items_added=0,
                symbols_polled=len(tickers) if symbols_polled is None else symbols_polled,
                symbols_pending=symbols_pending,
                cursor_before=None,
                cursor_after=None,
                last_success_at=terminal_at if provider_status == "succeeded" else None,
                retry_after=None,
                error_json=None,
            )
        )


def _add_news_event(
    database: Database,
    *,
    event_id: str,
    ticker: str,
    published_at: datetime,
    analysis_at: datetime,
    state: str = "succeeded",
    direction: str = "positive",
) -> None:
    source_id = f"source-{event_id}"
    with database.session_factory.begin() as session:
        session.add(
            NewsSourceItemORM(
                id=source_id,
                provider="alpaca",
                provider_item_id=source_id,
                idempotency_key=source_id,
                source_name="Test wire",
                canonical_url=f"https://example.test/{event_id}",
                title="Safe title",
                excerpt=None,
                published_at=published_at,
                event_at=None,
                fetched_at=published_at,
                content_hash="d" * 64,
                is_official=False,
                metadata_json={},
            )
        )
        session.flush()
        session.add(
            NewsEventORM(
                id=event_id,
                cluster_id=f"cluster-{event_id}",
                version=1,
                title="Safe title",
                summary="must never enter panel",
                event_type="other",
                importance="normal",
                importance_score=60,
                importance_reasons_json=[],
                official=False,
                conflicting_sources=False,
                low_confidence=False,
                published_at=published_at,
                event_at=None,
                first_seen_at=published_at,
                last_seen_at=published_at,
                created_at=published_at,
            )
        )
        session.flush()
        session.add(NewsEventSourceORM(event_id=event_id, source_item_id=source_id))
        session.add(
            NewsEventSymbolORM(
                event_id=event_id,
                ticker=ticker,
                confidence=1.0,
                match_basis="ticker",
                is_holding=False,
                is_top30=True,
            )
        )
        session.add(
            NewsAiAnalysisORM(
                id=f"analysis-{event_id}-{state}",
                event_id=event_id,
                event_version=1,
                prompt_version="news-v1",
                model="test-model",
                state=state,
                analysis_json={
                    "summary_zh": "must never enter panel",
                    "confirmed_facts": ["fact"],
                    "impact_direction": direction,
                    "horizon": "days",
                    "catalysts": [],
                    "risks": [],
                    "uncertainties": [],
                    "needs_human_review": [],
                }
                if state == "succeeded"
                else {},
                safe_error_json=None,
                created_at=analysis_at,
            )
        )


def _freeze_news_context(panel_setup: dict[str, Any], context_id: str) -> str:
    evidence = build_frozen_news_evidence(panel_setup["database"], ["AAPL", "MSFT"])
    _write_context(
        panel_setup["context_root"],
        panel_setup["database"],
        context_id=context_id,
        snapshot_manifest=panel_setup["pinned"],
        sessions=panel_setup["sessions"],
        news_evidence=evidence,
    )
    return context_id


def test_news_uses_successful_exact_version_and_maximum_availability(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    calendar = xcals.get_calendar("XNYS")
    published = calendar.session_close(pd.Timestamp(sessions[300])).to_pydatetime() - timedelta(
        hours=1
    )
    analyzed = calendar.session_close(pd.Timestamp(sessions[300])).to_pydatetime() + timedelta(
        seconds=1
    )
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-available",
        session_date=sessions[301],
        tickers=("AAPL",),
        provider_status="succeeded",
    )
    _add_news_event(
        panel_setup["database"],
        event_id="event-success",
        ticker="AAPL",
        published_at=published,
        analysis_at=analyzed,
    )
    news_factor = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )
    context_id = _freeze_news_context(panel_setup, "context-news-available")

    panel = panel_setup["builder"].build(news_factor, context_id, agent_visible=False)
    before = panel.features.loc[
        panel.features["session"].eq(sessions[300]) & panel.features["ticker"].eq("AAPL")
    ]
    after = panel.features.loc[
        panel.features["session"].eq(sessions[301]) & panel.features["ticker"].eq("AAPL")
    ]

    assert before["news_ai_impact"].isna().all()
    assert after["news_ai_impact"].tolist() == [1.0]
    assert after["news_ai_available_at"].tolist() == [pd.Timestamp(analyzed)]
    frozen_input = panel.manifest["inputs"]["context:news-evidence.json"]
    assert frozen_input["path"] == "news-evidence.json"
    assert frozen_input["rows"] == 2
    assert frozen_input["bytes"] > 0
    assert not any(
        "summary" in column or column.startswith(("raw_", "article_")) for column in panel.features
    )
    assert "must never enter panel" not in json.dumps(dict(panel.manifest))


def test_healthy_no_news_is_neutral_only_for_exact_session_and_ticker(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-healthy",
        session_date=sessions[302],
        tickers=("AAPL",),
        provider_status="succeeded",
    )
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-failed",
        session_date=sessions[303],
        tickers=("AAPL",),
        provider_status="failed",
    )
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-quota",
        session_date=sessions[304],
        tickers=("AAPL",),
        provider_status="rate_limited",
    )
    news_factor = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )
    context_id = _freeze_news_context(panel_setup, "context-news-health")

    panel = panel_setup["builder"].build(news_factor, context_id, agent_visible=False)

    def value(session_date: date, ticker: str) -> float:
        return panel.features.loc[
            panel.features["session"].eq(session_date) & panel.features["ticker"].eq(ticker),
            "news_ai_impact",
        ].iloc[0]

    assert value(sessions[302], "AAPL") == 0.0
    assert pd.isna(value(sessions[302], "MSFT"))
    assert pd.isna(value(sessions[303], "AAPL"))
    assert pd.isna(value(sessions[304], "AAPL"))
    assert pd.isna(value(sessions[305], "AAPL"))


def test_legacy_context_never_falls_back_to_live_news_database(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    close = xcals.get_calendar("XNYS").session_close(pd.Timestamp(sessions[302])).to_pydatetime()
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-live-only",
        session_date=sessions[302],
        tickers=("AAPL",),
        provider_status="succeeded",
    )
    _add_news_event(
        panel_setup["database"],
        event_id="event-live-only",
        ticker="AAPL",
        published_at=close - timedelta(hours=2),
        analysis_at=close - timedelta(hours=1),
    )
    news_factor = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )

    panel = panel_setup["builder"].build(news_factor, "context-pinned", agent_visible=False)

    assert panel.features["news_ai_impact"].isna().all()
    assert "news_evidence" not in panel.manifest["inputs"]


def test_news_health_maps_each_terminal_run_to_one_first_decision_session(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    calendar = xcals.get_calendar("XNYS")
    success_close = calendar.session_close(pd.Timestamp(sessions[302])).to_pydatetime()
    failed_close = calendar.session_close(pd.Timestamp(sessions[304])).to_pydatetime()
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-after-close-success",
        session_date=sessions[302],
        tickers=("AAPL",),
        provider_status="succeeded",
        completed_at=success_close + timedelta(minutes=15),
    )
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-after-close-failed",
        session_date=sessions[304],
        tickers=("AAPL",),
        provider_status="failed",
        completed_at=failed_close + timedelta(hours=4),
    )
    news_factor = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )
    context_id = _freeze_news_context(panel_setup, "context-news-terminal-health")

    panel = panel_setup["builder"].build(news_factor, context_id, agent_visible=False)

    def value(session_date: date) -> float:
        return panel.features.loc[
            panel.features["session"].eq(session_date) & panel.features["ticker"].eq("AAPL"),
            "news_ai_impact",
        ].iloc[0]

    assert pd.isna(value(sessions[302]))
    assert value(sessions[303]) == 0.0
    assert pd.isna(value(sessions[304]))
    assert pd.isna(value(sessions[305]))


@pytest.mark.parametrize(
    ("symbols_polled", "symbols_pending", "requested_providers", "suffix"),
    [
        (1, 1, ("alpaca",), "pending"),
        (1, 0, ("alpaca",), "count-mismatch"),
        (2, 0, ("alpaca", "finnhub"), "provider-set-incomplete"),
    ],
)
def test_incomplete_news_run_has_no_ticker_health_and_cannot_admit_source_event(
    panel_setup: dict[str, Any],
    symbols_polled: int,
    symbols_pending: int,
    requested_providers: tuple[str, ...],
    suffix: str,
) -> None:
    sessions = panel_setup["sessions"]
    close = xcals.get_calendar("XNYS").session_close(pd.Timestamp(sessions[302])).to_pydatetime()
    _add_news_run(
        panel_setup["database"],
        run_id=f"news-run-{suffix}",
        session_date=sessions[302],
        tickers=("AAPL", "MSFT"),
        provider_status="succeeded",
        symbols_polled=symbols_polled,
        symbols_pending=symbols_pending,
        requested_providers=requested_providers,
    )
    _add_news_event(
        panel_setup["database"],
        event_id=f"event-{suffix}",
        ticker="AAPL",
        published_at=close - timedelta(hours=2),
        analysis_at=close - timedelta(hours=1),
    )
    news_factor = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )
    context_id = _freeze_news_context(panel_setup, f"context-news-{suffix}")

    panel = panel_setup["builder"].build(news_factor, context_id, agent_visible=False)

    target = panel.features.loc[panel.features["session"].eq(sessions[302])]
    assert target["news_ai_impact"].isna().all()
    assert target["news_event_count"].isna().all()


def test_same_provider_session_uses_last_completed_terminal_run(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    close = xcals.get_calendar("XNYS").session_close(pd.Timestamp(sessions[302])).to_pydatetime()
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-same-session-success",
        session_date=sessions[302],
        tickers=("AAPL",),
        provider_status="succeeded",
        completed_at=close + timedelta(minutes=5),
    )
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-same-session-failed",
        session_date=sessions[302],
        tickers=("AAPL",),
        provider_status="failed",
        completed_at=close + timedelta(minutes=10),
    )
    news_factor = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )
    context_id = _freeze_news_context(panel_setup, "context-news-last-terminal")

    panel = panel_setup["builder"].build(news_factor, context_id, agent_visible=False)

    value = panel.features.loc[
        panel.features["session"].eq(sessions[303]) & panel.features["ticker"].eq("AAPL"),
        "news_ai_impact",
    ].iloc[0]
    assert pd.isna(value)


def test_news_terminal_selection_is_exact_per_session_provider_and_ticker(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    close = xcals.get_calendar("XNYS").session_close(pd.Timestamp(sessions[302])).to_pydatetime()
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-aapl-success",
        session_date=sessions[302],
        tickers=("AAPL",),
        provider_status="succeeded",
        completed_at=close - timedelta(minutes=10),
    )
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-msft-failed",
        session_date=sessions[302],
        tickers=("MSFT",),
        provider_status="failed",
        completed_at=close - timedelta(minutes=5),
    )
    factor_id = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )
    context_id = _freeze_news_context(panel_setup, "context-news-exact-ticker-terminal")

    panel = panel_setup["builder"].build(factor_id, context_id, agent_visible=False)

    target = panel.features.loc[panel.features["session"].eq(sessions[302])].set_index("ticker")
    assert target.loc["AAPL", "news_ai_impact"] == 0.0
    assert pd.isna(target.loc["MSFT", "news_ai_impact"])


def test_news_event_is_not_deferred_past_first_available_decision_without_health(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    calendar = xcals.get_calendar("XNYS")
    first_close = calendar.session_close(pd.Timestamp(sessions[302])).to_pydatetime()
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-too-late-for-event",
        session_date=sessions[303],
        tickers=("AAPL",),
        provider_status="succeeded",
    )
    _add_news_event(
        panel_setup["database"],
        event_id="event-without-first-session-health",
        ticker="AAPL",
        published_at=first_close - timedelta(hours=2),
        analysis_at=first_close - timedelta(hours=1),
    )
    factor_id = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )
    context_id = _freeze_news_context(panel_setup, "context-news-no-deferred-event")

    panel = panel_setup["builder"].build(factor_id, context_id, agent_visible=False)

    later = panel.features.loc[
        panel.features["session"].eq(sessions[303]) & panel.features["ticker"].eq("AAPL")
    ]
    assert later["news_ai_impact"].tolist() == [0.0]
    assert later["news_event_count"].tolist() == [0]


def test_frozen_news_lower_bound_uses_maximum_event_availability(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    close = xcals.get_calendar("XNYS").session_close(pd.Timestamp(sessions[302])).to_pydatetime()
    _add_news_event(
        panel_setup["database"],
        event_id="event-published-before-window",
        ticker="AAPL",
        published_at=close - timedelta(days=2),
        analysis_at=close - timedelta(minutes=1),
    )

    evidence = build_frozen_news_evidence(
        panel_setup["database"],
        ["AAPL"],
        first_available_at=close - timedelta(hours=1),
        last_available_at=close,
    )

    assert [event["event_id"] for event in evidence["events"]] == ["event-published-before-window"]


def test_news_scope_counts_one_healthy_session_across_tickers() -> None:
    evidence = pd.DataFrame(
        [
            {
                "kind": "health",
                "session": date(2025, 1, 2),
                "ticker": ticker,
                "healthy": True,
                "cluster_id": None,
            }
            for ticker in ("AAPL", "MSFT")
        ]
    )
    features = evidence[["session", "ticker"]].copy()

    sessions, clusters, identity = PointInTimePanelBuilder._news_scope(evidence, features)

    assert sessions == 1
    assert clusters is None
    assert identity is not None and identity["rows"] == 2


def test_market_source_qualification_is_limited_to_allowed_development_sessions() -> None:
    sessions = (date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6))
    market = pd.DataFrame(
        [{"session": session, "series": "SPY", "value": 100.0} for session in sessions]
    )
    recipe = _recipe(FactorSource.MARKET, "market_spy")

    count = PointInTimePanelBuilder._complete_market_sessions(
        market, recipe, allowed_sessions=sessions[:2]
    )

    assert count == 2


def test_frozen_news_context_is_unchanged_by_later_database_rows(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-frozen",
        session_date=sessions[302],
        tickers=("AAPL",),
        provider_status="succeeded",
    )
    news_factor = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )
    context_id = _freeze_news_context(panel_setup, "context-news-frozen")
    first = panel_setup["builder"].build(news_factor, context_id, agent_visible=False)
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-after-freeze",
        session_date=sessions[303],
        tickers=("AAPL",),
        provider_status="failed",
    )

    second = panel_setup["builder"].build(news_factor, context_id, agent_visible=False)

    pd.testing.assert_frame_equal(first.features, second.features)
    assert first.manifest_checksum == second.manifest_checksum


def test_agent_coverage_and_manifest_exclude_holdout_news_evidence(
    panel_setup: dict[str, Any],
) -> None:
    sessions = panel_setup["sessions"]
    calendar = xcals.get_calendar("XNYS")
    close = calendar.session_close(pd.Timestamp(sessions[400])).to_pydatetime()
    _add_news_run(
        panel_setup["database"],
        run_id="news-run-holdout",
        session_date=sessions[400],
        tickers=("AAPL",),
        provider_status="succeeded",
    )
    _add_news_event(
        panel_setup["database"],
        event_id="event-holdout",
        ticker="AAPL",
        published_at=close - timedelta(hours=2),
        analysis_at=close - timedelta(hours=1),
    )
    news_factor = _add_factor(
        panel_setup["database"], _recipe(FactorSource.NEWS_AI, "news_ai_impact")
    )
    context_id = _freeze_news_context(panel_setup, "context-news-holdout")

    agent = panel_setup["builder"].build(news_factor, context_id, agent_visible=True)
    judge = panel_setup["builder"].build(news_factor, context_id, agent_visible=False)

    assert agent.coverage.news_sessions is None
    assert agent.coverage.news_clusters is None
    assert "inputs" not in agent.manifest
    assert "news-evidence.json" not in json.dumps(dict(agent.manifest))
    assert judge.coverage.news_sessions == 1
    assert judge.coverage.news_clusters == 1
    assert "news_evidence" in judge.manifest["inputs"]


@pytest.mark.parametrize(
    ("source", "session_count", "sec_quarters", "news_sessions", "news_clusters", "qualified"),
    [
        (FactorSource.PRICE_VOLUME, 1260, None, None, None, True),
        (FactorSource.PRICE_VOLUME, 1259, None, None, None, False),
        (FactorSource.SEC, 20, 12, None, None, True),
        (FactorSource.SEC, 20, 11, None, None, False),
        (FactorSource.NEWS_AI, 20, None, 504, 200, True),
        (FactorSource.NEWS_AI, 20, None, 503, 200, False),
        (FactorSource.NEWS_AI, 20, None, 504, 199, False),
    ],
)
def test_coverage_source_qualification_has_exact_boundaries(
    source: FactorSource,
    session_count: int,
    sec_quarters: int | None,
    news_sessions: int | None,
    news_clusters: int | None,
    qualified: bool,
) -> None:
    sessions = tuple(date(2020, 1, 1) + timedelta(days=index) for index in range(session_count))
    column = {
        FactorSource.PRICE_VOLUME: "momentum_12_1",
        FactorSource.SEC: "sec_margin",
        FactorSource.NEWS_AI: "news_ai_impact",
    }[source]
    features = pd.DataFrame(
        [
            {"session": session, "ticker": ticker, column: 1.0}
            for session in sessions
            for ticker in ("AAPL", "MSFT")
        ]
    )
    facts = None
    if sec_quarters is not None:
        facts = pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "tag": "margin",
                    "fiscal_year": 2020 + index // 4,
                    "fiscal_period": f"Q{index % 4 + 1}",
                    "form": "10-Q" if index % 4 < 3 else "10-K",
                    "available_at": datetime(2030, 1, 1, tzinfo=UTC),
                }
                for ticker in ("AAPL", "MSFT")
                for index in range(sec_quarters)
            ]
        )
    report = PointInTimePanelBuilder._coverage(
        _recipe(source, column),
        features,
        facts,
        news_sessions=news_sessions,
        news_clusters=news_clusters,
        development_sessions=sessions,
    )

    assert report.qualified is qualified
    if source is FactorSource.SEC:
        assert report.price_market_sessions is None
        assert report.sec_quarters == sec_quarters


def test_coverage_uses_median_and_each_fold_and_never_coerces_missing_to_zero() -> None:
    sessions = tuple(date(2025, 1, 1) + timedelta(days=index) for index in range(50))
    rows = []
    for session_index, session in enumerate(sessions):
        for ticker_index in range(10):
            value = 1.0
            if (session_index < 10 and ticker_index >= 6) or (
                session_index >= 10 and ticker_index >= 8
            ):
                value = np.nan
            rows.append({"session": session, "ticker": f"T{ticker_index}", "sec_margin": value})
    report = PointInTimePanelBuilder._coverage(
        _recipe(FactorSource.SEC, "sec_margin"),
        pd.DataFrame(rows),
        None,
        news_sessions=None,
        news_clusters=None,
        development_sessions=sessions,
    )

    assert report.median_coverage == pytest.approx(0.8)
    assert report.minimum_fold_coverage == pytest.approx(0.6)
    assert report.sec_quarters == 0
    assert report.source_qualified["sec"] is False
    assert report.qualified is False


def test_coverage_counts_missing_sessions_and_tickers_on_the_full_expected_grid() -> None:
    sessions = tuple(date(2025, 1, 1) + timedelta(days=index) for index in range(10))
    universe = pd.DataFrame(
        [
            {"session": session, "ticker": ticker}
            for session in sessions
            for ticker in ("AAPL", "MSFT")
        ]
    )
    features = pd.DataFrame(
        [{"session": session, "ticker": "AAPL", "sec_margin": 1.0} for session in sessions[:-1]]
    )
    facts = pd.DataFrame(
        [
            {
                "ticker": "AAPL",
                "tag": "margin",
                "fiscal_year": 2020 + index // 4,
                "fiscal_period": f"Q{index % 4 + 1}",
                "form": "10-Q" if index % 4 < 3 else "10-K",
                "available_at": datetime(2025, 1, 1, tzinfo=UTC),
            }
            for index in range(12)
        ]
        + [
            {
                "ticker": "MSFT",
                "tag": "margin",
                "fiscal_year": 2025 + index,
                "fiscal_period": "FY",
                "form": "10-K",
                "available_at": datetime(2025, 1, 1, tzinfo=UTC),
            }
            for index in range(20)
        ]
    )

    report = PointInTimePanelBuilder._coverage(
        _recipe(FactorSource.SEC, "sec_margin"),
        features,
        facts,
        news_sessions=None,
        news_clusters=None,
        development_sessions=sessions,
        universe=universe,
    )

    assert report.median_coverage == pytest.approx(0.5)
    assert report.fold_coverages[-1] == pytest.approx(0.25)
    assert report.sec_quarters == 0


def test_price_and_market_source_session_proofs_are_independent() -> None:
    sessions = tuple(date(2020, 1, 1) + timedelta(days=index) for index in range(1260))
    features = pd.DataFrame(
        [{"session": session, "ticker": "AAPL", "momentum_12_1": 1.0} for session in sessions]
    )

    report = PointInTimePanelBuilder._coverage(
        _recipe(FactorSource.PRICE_VOLUME, "momentum_12_1"),
        features,
        None,
        news_sessions=None,
        news_clusters=None,
        development_sessions=sessions,
        price_source_sessions=1260,
        market_source_sessions=1259,
    )

    assert report.source_qualified["price_volume"] is True
    assert report.source_qualified["market"] is False
    assert report.price_market_sessions == 1259


def test_tampering_with_pinned_context_file_fails_checksum(panel_setup: dict[str, Any]) -> None:
    panel_setup["builder"].build(panel_setup["price_factor"], "context-pinned", agent_visible=False)
    path = panel_setup["context_root"] / "runs/run-context-pinned/context/ohlcv/AAPL.csv"
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="checksum"):
        panel_setup["builder"].build(
            panel_setup["price_factor"], "context-pinned", agent_visible=False
        )
