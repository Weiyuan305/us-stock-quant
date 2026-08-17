# Factor Research, Backtest, and Strategy Promotion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a LIVE-only, point-in-time factor research and portfolio backtest workflow whose candidates can affect future Today decisions only after every fixed gate passes and the user explicitly activates a version.

**Architecture:** Keep source visibility, immutable factor evidence, strategy compilation, portfolio execution, promotion, and LIVE publication as separate boundaries. AutoQuant may propose only an allowlisted factor recipe, factor weights, target size, and rebalance rule; Northstar owns the fixed Judge, final holdout, hard risk policy, portfolio simulator, active pointer, and atomic publication transaction. SQLite is the only active-pointer authority, while snapshot files are immutable inputs that are fully materialized before a transaction can reference them.

**Tech Stack:** Python 3.12, pandas, NumPy, SQLAlchemy 2, Alembic, FastAPI/Pydantic, LangGraph/AutoQuant, pytest, React 19, TypeScript 7, Vitest, Testing Library, Playwright.

## Global Constraints

- The feature is LIVE-only. No DEMO snapshot, factor study, backtest, run, strategy, or event may appear in its reads.
- The system remains long-only, unlevered, manual-execution research. It never connects to a broker, creates an order, or submits an order.
- Agent-editable fields are limited to factor recipes, factor direction, factor weights, `target_size`, and `rebalance_rule`.
- The Agent cannot modify cash constraints, hard risk, maximum position exposure, maximum ADV participation, historical-universe rules, purge, embargo, final holdout, Judge thresholds, or activation rights.
- The fixed policy identifier is `factor-promotion-v1`; policy values are immutable once evidence is written.
- Price/volume/market qualification requires 1,260 sessions; SEC requires 12 filed quarters; news AI requires 504 sessions and 200 independent clusters.
- The final holdout is the latest 252 eligible sessions and is absent from every Agent-readable artifact.
- Cross-sectional median coverage must be at least 80%; no walk-forward fold may be below 70%.
- Single-factor and strategy thresholds are copied exactly from the approved design in `docs/superpowers/specs/2026-08-17-factor-research-promotion-design.md`.
- All candidate, evaluation, backtest, activation, rejection, and rollback records are append-only. Existing legacy rows remain unchanged with a null `strategy_version_id`.
- The seeded formal version represents the validated price-only `price-baseline-v2`; existing `current-multifactor-v1` screenings remain immutable legacy research records and are not relabeled as formal evidence.
- The active strategy may change only in the same SQLite transaction that publishes the new LIVE snapshot, screening, signal batch, and Today decision.
- Missing metrics remain null with an explicit reason. They never become numeric zero.
- Provider payloads, model payloads, exception text, credentials, environment values, and arbitrary dictionaries never enter public errors.
- Provider tests are offline and deterministic. Tests do not read `.env` or contact external services.
- The existing Python floor remains `>=3.12,<3.13`; no second Python environment or second backtest runtime is introduced.
- Qlib remains a method reference and optional later validator; it is not a production dependency in this implementation.

## File Structure

- `backend/src/us_stock_quant/domain/research_protocol.py`: strict factor, strategy, gate, policy, and safe-error value objects.
- `backend/src/us_stock_quant/domain/factor_judge.py`: purged splits, point-in-time metrics, fixed single-factor gates, and multiple-trial adjustment.
- `backend/src/us_stock_quant/domain/strategy_backtest.py`: strategy scoring, execution assumptions, rejection reasons, benchmarks, and strategy-level promotion gates.
- `backend/src/us_stock_quant/application/point_in_time.py`: source adapters, availability joins, coverage reports, data manifests, and hidden-holdout views.
- `backend/src/us_stock_quant/application/factor_research.py`: immutable factor registration, evaluation orchestration, and candidate locking.
- `backend/src/us_stock_quant/application/strategy_compiler.py`: allowlisted proposal parsing and content-addressed strategy compilation.
- `backend/src/us_stock_quant/application/strategy_promotion.py`: read models, diffs, activation requests, rollback requests, and stale-evidence checks.
- `backend/src/us_stock_quant/application/active_strategy.py`: active version resolution and the baseline compatibility scorer.
- `backend/src/us_stock_quant/application/live_publication.py`: materialize-first, single-transaction LIVE snapshot/strategy publication.
- `backend/src/us_stock_quant/infrastructure/research_repositories.py`: immutable writes, stable keyset reads, optimistic active-pointer update, and promotion transaction commands.
- `backend/src/us_stock_quant/infrastructure/orm.py`: new factor, strategy, scenario, event, activation, Today-decision, and pointer models plus nullable version links on existing rows.
- `backend/alembic/versions/20260817_0011_factor_research_promotion.py`: additive schema and the initial formal `price-baseline-v2` strategy.
- `backend/src/us_stock_quant/api/routes/research_promotion.py`: strict research overview, factor, strategy, activation, and rollback endpoints.
- `frontend/src/features/research/`: four-domain workbench, factor detail, backtest comparison, version diff, and activation/rollback sheets.
- `frontend/src/api/contracts.ts` and `frontend/src/api/client.ts`: exact runtime decoders and requests for every new public response.

---

### Task 1: Define immutable research protocol and fixed policy

**Files:**
- Create: `backend/src/us_stock_quant/domain/research_protocol.py`
- Create: `backend/tests/domain/test_research_protocol.py`

**Interfaces:**
- Produces: `FactorRecipe`, `FactorVersion`, `FactorGate`, `FactorEvaluation`, `StrategyFactor`, `StrategyRecipe`, `StrategyVersion`, `PromotionPolicy`, and `ResearchFailure`.
- Produces: `FACTOR_PROMOTION_V1`, `canonical_factor_id(recipe)`, and `canonical_strategy_id(parent_id, recipe)`.
- Consumes: `canonical_checksum` from `domain/signals.py`.

- [ ] **Step 1: Write strict domain tests**

```python
def test_promotion_policy_is_exact_and_agent_cannot_override_it() -> None:
    assert FACTOR_PROMOTION_V1.version == "factor-promotion-v1"
    assert FACTOR_PROMOTION_V1.holdout_sessions == 252
    assert FACTOR_PROMOTION_V1.minimum_rank_ic_20d == 0.02
    assert FACTOR_PROMOTION_V1.minimum_icir == 0.30
    assert FACTOR_PROMOTION_V1.maximum_rank_correlation == 0.85
    assert FACTOR_PROMOTION_V1.maximum_adv_participation == 0.05
    with pytest.raises(FrozenInstanceError):
        FACTOR_PROMOTION_V1.holdout_sessions = 1  # type: ignore[misc]


def test_strategy_recipe_accepts_only_agent_editable_fields() -> None:
    recipe = StrategyRecipe.create(
        factors=(StrategyFactor("factor-a", 0.6, 1), StrategyFactor("factor-b", 0.4, -1)),
        target_size=20,
        rebalance_rule="monthly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    assert sum(item.weight for item in recipe.factors) == pytest.approx(1.0)
    with pytest.raises(ValueError, match="rebalance rule"):
        StrategyRecipe.create(
            factors=(StrategyFactor("factor-a", 1.0, 1),),
            target_size=20,
            rebalance_rule="intraday",
            hard_risk_policy_id="northstar-hard-risk-v1",
        )
```

Also test strict non-boolean integers, non-finite values, duplicate factors, weights that do not normalize, unknown sources, malformed expression nodes, invalid directions, blank IDs, and public failure codes outside the approved ten-code allowlist.

- [ ] **Step 2: Run the focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest backend/tests/domain/test_research_protocol.py -q
```

Expected: collection fails because `us_stock_quant.domain.research_protocol` does not exist.

- [ ] **Step 3: Implement the frozen protocol**

```python
class FactorSource(StrEnum):
    PRICE_VOLUME = "price_volume"
    MARKET = "market"
    SEC = "sec"
    NEWS_AI = "news_ai"


@dataclass(frozen=True, slots=True)
class PromotionPolicy:
    version: str
    minimum_price_market_sessions: int
    minimum_sec_quarters: int
    minimum_news_sessions: int
    minimum_news_clusters: int
    minimum_median_coverage: float
    minimum_fold_coverage: float
    holdout_sessions: int
    purge_sessions: int
    embargo_sessions: int
    minimum_rank_ic_20d: float
    minimum_icir: float
    minimum_direction_hit_rate: float
    minimum_aligned_horizons: int
    maximum_reverse_rank_ic: float
    minimum_quintile_fold_ratio: float
    minimum_neutralized_rank_ic: float
    maximum_rank_correlation: float
    minimum_ablation_sharpe_gain: float
    minimum_deflated_sharpe_probability: float
    minimum_holdout_sharpe: float
    minimum_holdout_sharpe_gain: float
    minimum_holdout_net_return_gain: float
    maximum_drawdown_degradation: float
    minimum_better_fold_ratio: float
    base_cost_bps: float
    positive_ir_cost_bps: float
    minimum_positive_ir: float
    stress_cost_bps: float
    minimum_stress_holdout_return: float
    minimum_delayed_excess_return: float
    minimum_breakeven_cost_multiple: float
    maximum_adv_participation: float


FACTOR_PROMOTION_V1 = PromotionPolicy(
    version="factor-promotion-v1",
    minimum_price_market_sessions=1260,
    minimum_sec_quarters=12,
    minimum_news_sessions=504,
    minimum_news_clusters=200,
    minimum_median_coverage=0.80,
    minimum_fold_coverage=0.70,
    holdout_sessions=252,
    purge_sessions=60,
    embargo_sessions=20,
    minimum_rank_ic_20d=0.02,
    minimum_icir=0.30,
    minimum_direction_hit_rate=0.55,
    minimum_aligned_horizons=3,
    maximum_reverse_rank_ic=0.01,
    minimum_quintile_fold_ratio=0.60,
    minimum_neutralized_rank_ic=0.015,
    maximum_rank_correlation=0.85,
    minimum_ablation_sharpe_gain=0.10,
    minimum_deflated_sharpe_probability=0.95,
    minimum_holdout_sharpe=0.0,
    minimum_holdout_sharpe_gain=0.10,
    minimum_holdout_net_return_gain=0.0,
    maximum_drawdown_degradation=0.02,
    minimum_better_fold_ratio=0.60,
    base_cost_bps=15.0,
    positive_ir_cost_bps=30.0,
    minimum_positive_ir=0.0,
    stress_cost_bps=50.0,
    minimum_stress_holdout_return=0.0,
    minimum_delayed_excess_return=0.0,
    minimum_breakeven_cost_multiple=2.0,
    maximum_adv_participation=0.05,
)
```

Represent expressions as an immutable JSON recipe whose operator is one of `column`, `return`, `rolling_mean`, `rolling_std`, `ratio`, `difference`, `negate`, `winsorize`, `zscore`, and `weighted_sum`. Restrict `target_size` to `5..40`, `rebalance_rule` to `weekly`, `biweekly`, or `monthly`, and the hard-risk identity to `northstar-hard-risk-v1`. Use canonical JSON and SHA-256 for IDs; IDs must not depend on timestamps.

- [ ] **Step 4: Run GREEN and lint**

```bash
backend/.venv/bin/python -m pytest backend/tests/domain/test_research_protocol.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/domain/research_protocol.py backend/tests/domain/test_research_protocol.py
```

Expected: all tests pass and Ruff exits 0.

- [ ] **Step 5: Commit Task 1**

```bash
git add backend/src/us_stock_quant/domain/research_protocol.py backend/tests/domain/test_research_protocol.py
git commit -m "feat: define factor promotion protocol"
```

---

### Task 2: Add immutable factor and strategy persistence

**Files:**
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Create: `backend/alembic/versions/20260817_0011_factor_research_promotion.py`
- Create: `backend/tests/infrastructure/test_factor_research_promotion_migration.py`
- Modify: `backend/tests/infrastructure/test_immutability.py`

**Interfaces:**
- Produces tables: `factor_versions`, `factor_evaluations`, `strategy_versions`, `strategy_version_factors`, `backtest_scenarios`, `backtest_rejections`, `strategy_version_events`, `strategy_activations`, `active_strategy`, and `today_decisions`.
- Produces nullable `strategy_version_id` on `backtests`, `screenings`, and `signal_batches`.
- Produces one LIVE baseline version `strategy-price-baseline-v2` and one LIVE active pointer with `lock_version=1`.

- [ ] **Step 1: Write migration and immutability tests**

```python
def test_upgrade_seeds_one_live_formal_strategy_without_rewriting_legacy_rows(tmp_path: Path) -> None:
    database = migrate_from_revision(tmp_path, "20260814_0010")
    with database.connect() as connection:
        connection.exec_driver_sql(
            "INSERT INTO backtests (id,snapshot_id,mode,strategy,parameters_json,metrics_json,checksum,created_at) "
            "VALUES ('legacy','snapshot','live','price-baseline-v2','{}','{}','legacy','2026-08-17')"
        )
    upgrade_to_head(database)
    with database.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT strategy_version_id FROM backtests WHERE id='legacy'"
        ).scalar_one() is None
        assert connection.exec_driver_sql(
            "SELECT strategy_version_id FROM active_strategy WHERE mode='live'"
        ).scalar_one() == "strategy-price-baseline-v2"
```

Add tests for every foreign key, unique content checksum, append-only trigger, enum CHECK, only one pending activation, one pointer per mode, non-null strategy version for new Today decisions, upgrade/downgrade/re-upgrade, and unknown pre-existing table definitions failing without changing user data.

- [ ] **Step 2: Run migration tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/infrastructure/test_factor_research_promotion_migration.py \
  backend/tests/infrastructure/test_immutability.py -q
```

Expected: the new revision and tables are absent.

- [ ] **Step 3: Implement additive ORM and Alembic schema**

```python
class ActiveStrategyORM(Base):
    __tablename__ = "active_strategy"
    __table_args__ = (CheckConstraint("mode = 'live'", name="ck_active_strategy_live"),)
    mode: Mapped[str] = mapped_column(String(8), primary_key=True)
    strategy_version_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_versions.id", ondelete="RESTRICT")
    )
    activation_event_id: Mapped[str] = mapped_column(
        ForeignKey("strategy_version_events.id", ondelete="RESTRICT")
    )
    lock_version: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TodayDecisionORM(Base):
    __tablename__ = "today_decisions"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "strategy_version_id", name="uq_today_decision_identity"),
        CheckConstraint("mode = 'live'", name="ck_today_decision_live"),
    )
```

The migration inserts immutable built-in price momentum and risk factor versions, a baseline strategy whose content checksum is computed from the exact current `price-baseline-v2`, `target_size=20`, `rebalance_rule=monthly`, and `northstar-hard-risk-v1` payload, its factor-link rows, a bootstrap activation row, `created` and `activated` events, and the LIVE pointer referencing that activation event. It does not assign that ID to legacy rows. SQLite append-only triggers reject UPDATE and DELETE on versions, evaluations, scenarios, events, activations, and Today decisions.

- [ ] **Step 4: Verify migration cycles and ORM regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/infrastructure/test_factor_research_promotion_migration.py \
  backend/tests/infrastructure/test_immutability.py \
  backend/tests/infrastructure/test_database.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/infrastructure/orm.py backend/alembic/versions/20260817_0011_factor_research_promotion.py
```

Expected: all selected tests pass; migration checks leave foreign keys enabled.

- [ ] **Step 5: Commit Task 2**

```bash
git add backend/src/us_stock_quant/infrastructure/orm.py \
  backend/alembic/versions/20260817_0011_factor_research_promotion.py \
  backend/tests/infrastructure/test_factor_research_promotion_migration.py \
  backend/tests/infrastructure/test_immutability.py
git commit -m "feat: persist factor and strategy versions"
```

---

### Task 3: Implement research repositories and optimistic pointers

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/research_repositories.py`
- Modify: `backend/src/us_stock_quant/infrastructure/repositories.py`
- Create: `backend/tests/infrastructure/test_research_repositories.py`

**Interfaces:**
- Produces: `ResearchUnitOfWork` with `factors`, `strategies`, `backtests`, `activations`, and `today_decisions` repositories.
- Produces: `compare_and_set_active(mode, expected_version, strategy_version_id, event_id) -> bool`.
- Produces stable cursor methods `list_factor_versions(limit, cursor)` and `list_strategy_versions(limit, cursor)` ordered by `(created_at DESC, id DESC)`.

- [ ] **Step 1: Write repository contract tests**

```python
def test_active_pointer_requires_expected_lock_version(database: Database) -> None:
    with ResearchUnitOfWork(database) as unit:
        first = unit.activations.compare_and_set_active(
            DataMode.LIVE, expected_version=1,
            strategy_version_id="strategy-candidate", event_id="event-activated"
        )
        second = unit.activations.compare_and_set_active(
            DataMode.LIVE, expected_version=1,
            strategy_version_id="strategy-other", event_id="event-other"
        )
        unit.commit()
    assert first is True
    assert second is False
```

Add idempotent content-write tests, same-ID/different-content rejection, cross-mode rejection, cursor round-trip and malformed cursor rejection, no N+1 version detail reads, and transaction rollback after a late activation-event failure.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_research_repositories.py -q
```

Expected: import fails for `research_repositories`.

- [ ] **Step 3: Implement typed records and repositories**

```python
@dataclass(frozen=True, slots=True)
class StrategyVersionRecord:
    id: str
    parent_version_id: str | None
    target_size: int
    rebalance_rule: str
    hard_risk_policy_id: str
    created_by_run_id: str | None
    content_checksum: str
    created_at: datetime


def compare_and_set_active(
    self,
    mode: DataMode,
    *,
    expected_version: int,
    strategy_version_id: str,
    event_id: str,
) -> bool:
    statement = (
        update(ActiveStrategyORM)
        .where(
            ActiveStrategyORM.mode == mode.value,
            ActiveStrategyORM.lock_version == expected_version,
        )
        .values(
            strategy_version_id=strategy_version_id,
            activation_event_id=event_id,
            lock_version=expected_version + 1,
            updated_at=self.clock(),
        )
    )
    return self.session.execute(statement).rowcount == 1
```

All repository conversions validate exact enum values, finite numbers, and JSON shapes by constructing Task 1 domain objects. Repository code must never return mutable ORM JSON references directly.

- [ ] **Step 4: Run GREEN plus transaction regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/infrastructure/test_research_repositories.py \
  backend/tests/infrastructure/test_repositories.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/infrastructure/research_repositories.py backend/src/us_stock_quant/infrastructure/repositories.py
```

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 3**

```bash
git add backend/src/us_stock_quant/infrastructure/research_repositories.py \
  backend/src/us_stock_quant/infrastructure/repositories.py \
  backend/tests/infrastructure/test_research_repositories.py
git commit -m "feat: add immutable research repositories"
```

---

### Task 4: Build point-in-time SEC, news, market, and price panels

**Files:**
- Modify: `backend/src/us_stock_quant/infrastructure/sec_provider.py`
- Modify: `backend/src/us_stock_quant/application/data_coordinator.py`
- Create: `backend/src/us_stock_quant/application/point_in_time.py`
- Create: `backend/tests/application/test_point_in_time.py`
- Modify: `backend/tests/infrastructure/test_sec_provider.py`
- Modify: `backend/tests/application/test_data_coordinator.py`

**Interfaces:**
- Produces snapshot frame `sec_facts` with `ticker`, `tag`, `value`, `unit`, `period_start`, `period_end`, `fiscal_year`, `fiscal_period`, `form`, `filed_at`, and `accession`.
- Produces: `PointInTimePanelBuilder.build(factor_version_id, context_snapshot_id, *, agent_visible) -> ResearchPanel`.
- `ResearchPanel` exposes `features`, `forward_returns`, `universe`, `coverage`, `manifest_checksum`, `development_sessions`, and either an empty or populated `holdout_sessions` depending on caller authority.

- [ ] **Step 1: Write visibility and coverage tests**

```python
def test_sec_value_is_unavailable_before_filed_at(panel_builder: PointInTimePanelBuilder) -> None:
    panel = panel_builder.build("factor-sec-margin", "snapshot-live", agent_visible=False)
    before_session = date(2025, 4, 29)
    after_session = date(2025, 4, 30)
    before = panel.features.loc[
        panel.features["session"].eq(before_session) & panel.features["ticker"].eq("AAPL")
    ]
    after = panel.features.loc[
        panel.features["session"].eq(after_session) & panel.features["ticker"].eq("AAPL")
    ]
    assert before["sec_margin"].isna().all()
    assert after["sec_margin"].notna().all()


def test_agent_panel_excludes_every_final_holdout_session(panel_builder: PointInTimePanelBuilder) -> None:
    agent = panel_builder.build("factor-price", "snapshot-live", agent_visible=True)
    judge = panel_builder.build("factor-price", "snapshot-live", agent_visible=False)
    assert agent.holdout_sessions == ()
    assert set(agent.features["session"]).isdisjoint(judge.holdout_sessions)
    assert len(judge.holdout_sessions) == 252
```

Add tests for `observed_at > session close`, current-fundamental backfill, news AI `available_at=max(event.published_at, analysis.created_at)`, healthy-no-news neutral values, failed provider as missing, 1,260/12-quarter/504-session/200-cluster qualification, median 80% coverage, per-fold 70% coverage, checksum determinism, and one changed source checksum producing a new manifest.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_point_in_time.py \
  backend/tests/infrastructure/test_sec_provider.py \
  backend/tests/application/test_data_coordinator.py -q
```

Expected: `PointInTimePanelBuilder` and the `sec_facts` snapshot frame are absent.

- [ ] **Step 3: Implement source history and availability joins**

```python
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


def _visible_join(
    sessions: pd.DataFrame,
    observations: pd.DataFrame,
    *,
    available_column: str,
) -> pd.DataFrame:
    ordered = observations.sort_values(["ticker", available_column], kind="stable")
    return pd.merge_asof(
        sessions.sort_values(["ticker", "decision_at"]),
        ordered,
        left_on="decision_at",
        right_on=available_column,
        by="ticker",
        direction="backward",
        allow_exact_matches=True,
    )
```

Refactor SEC fetching so one company-facts response supplies both current fundamentals and the immutable `sec_facts` frame. For news, query only successful `NewsAiAnalysisORM` rows joined to exact event versions and source-health evidence; do not store summaries or raw article bodies in the panel. Reject duplicate `(session,ticker,feature)` rows and any observation whose availability exceeds its decision timestamp.

- [ ] **Step 4: Run GREEN and data-leak regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_point_in_time.py \
  backend/tests/domain/test_lookahead.py \
  backend/tests/infrastructure/test_sec_provider.py \
  backend/tests/application/test_data_coordinator.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/application/point_in_time.py backend/src/us_stock_quant/infrastructure/sec_provider.py backend/src/us_stock_quant/application/data_coordinator.py
```

Expected: all selected tests pass with no network access.

- [ ] **Step 5: Commit Task 4**

```bash
git add backend/src/us_stock_quant/application/point_in_time.py \
  backend/src/us_stock_quant/infrastructure/sec_provider.py \
  backend/src/us_stock_quant/application/data_coordinator.py \
  backend/tests/application/test_point_in_time.py \
  backend/tests/infrastructure/test_sec_provider.py \
  backend/tests/application/test_data_coordinator.py
git commit -m "feat: build point in time research panels"
```

---

### Task 5: Implement the fixed FactorJudge

**Files:**
- Create: `backend/src/us_stock_quant/domain/factor_judge.py`
- Create: `backend/tests/domain/test_factor_judge.py`
- Create: `backend/tests/fixtures/factor_judge_panel.parquet`

**Interfaces:**
- Produces: `purged_walk_forward(sessions, *, horizon, folds, purge, embargo)`.
- Produces: `FactorJudge.evaluate(recipe, panel, existing_factors, trial_count) -> FactorEvaluation`.
- Consumes `FACTOR_PROMOTION_V1`; no request-provided thresholds are accepted.

- [ ] **Step 1: Write deterministic metric and boundary tests**

```python
@pytest.mark.parametrize(
    ("actual", "passed"),
    [(0.019999, False), (0.020000, True)],
)
def test_rank_ic_gate_has_an_inclusive_exact_boundary(actual: float, passed: bool) -> None:
    gate = rank_ic_gate(actual, FACTOR_PROMOTION_V1)
    assert (gate.state == "passed") is passed


def test_purge_and_embargo_remove_boundary_samples() -> None:
    split = purged_walk_forward(
        tuple(xnys_sessions(1600)), horizon=60, folds=5, purge=60, embargo=20
    )
    for fold in split:
        assert max(fold.train) < min(fold.validation) - timedelta(days=1)
        assert not set(fold.train).intersection(fold.purged)
        assert not set(fold.validation).intersection(fold.embargoed)
```

The golden fixture must assert exact 1/5/20/60 Pearson IC, Rank IC, ICIR, sign hit rate, quintile spreads, fold success ratio, neutralized Rank IC, maximum correlation, ablation Sharpe gain, turnover, coverage, and Deflated Sharpe probability. Add NaN/Infinity, constant factor, one-sector, insufficient fold, reversed horizon, and trial-count manipulation tests.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest backend/tests/domain/test_factor_judge.py -q
```

Expected: the Judge module is absent.

- [ ] **Step 3: Implement metrics and exact gates**

```python
class FactorJudge:
    def __init__(self, policy: PromotionPolicy = FACTOR_PROMOTION_V1) -> None:
        if policy.version != "factor-promotion-v1":
            raise ValueError("unsupported Judge policy")
        self.policy = policy

    def evaluate(
        self,
        recipe: FactorRecipe,
        panel: ResearchPanel,
        existing_factors: Mapping[str, pd.Series],
        *,
        trial_count: int,
    ) -> FactorEvaluation:
        values = evaluate_expression(recipe.expression, panel.features)
        metrics = calculate_factor_metrics(values, panel, recipe)
        gates = evaluate_factor_gates(metrics, self.policy, trial_count=trial_count)
        verdict = reduce_factor_verdict(gates, panel.coverage)
        return FactorEvaluation.create(recipe, panel, metrics, gates, verdict)
```

Use stable cross-sectional ranking, five equal-frequency groups with deterministic tie handling, per-session industry/size/Beta residualization, and a documented Deflated Sharpe calculation. `qualified` requires every hard gate; `limited` is reserved for unused optional-source warnings and never substitutes for qualification.

- [ ] **Step 4: Run GREEN plus statistical regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/domain/test_factor_judge.py \
  backend/tests/domain/test_research.py \
  backend/tests/domain/test_statistics.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/domain/factor_judge.py backend/tests/domain/test_factor_judge.py
```

Expected: all selected tests pass and fixture results are deterministic on repeated runs.

- [ ] **Step 5: Commit Task 5**

```bash
git add backend/src/us_stock_quant/domain/factor_judge.py \
  backend/tests/domain/test_factor_judge.py \
  backend/tests/fixtures/factor_judge_panel.parquet
git commit -m "feat: add fixed factor Judge"
```

---

### Task 6: Register factors and compile bounded Agent proposals

**Files:**
- Create: `backend/src/us_stock_quant/application/factor_research.py`
- Create: `backend/src/us_stock_quant/application/strategy_compiler.py`
- Modify: `backend/src/us_stock_quant/application/autoquant_model_researcher.py`
- Modify: `backend/src/us_stock_quant/application/quant_research.py`
- Modify: `backend/src/us_stock_quant/application/quant_research_adapters.py`
- Create: `backend/src/us_stock_quant/infrastructure/research_artifacts.py`
- Create: `backend/tests/application/test_factor_research.py`
- Create: `backend/tests/application/test_strategy_compiler.py`
- Modify: `backend/tests/application/test_quant_research.py`
- Modify: `backend/tests/application/test_autoquant_model_researcher.py`
- Create: `backend/tests/infrastructure/test_research_artifacts.py`

**Interfaces:**
- Produces: `FactorResearchService.register(recipe, run_id)`, `.evaluate(version_id, context_id)`, and `.lock_candidate(run_id)`.
- Produces: `StrategyCompiler.compile(parent_version_id, proposal, run_id) -> StrategyVersion`.
- Produces: `ResearchArtifactStore.write_evaluation(evaluation_id, frames) -> artifacts_manifest` with immutable Parquet/JSON checksums below `runtime/research/factor-evaluations/{evaluation_id}`.
- AutoQuant output becomes exact JSON `{factor_recipes, factor_weights, target_size, rebalance_rule, conclusion}`.

- [ ] **Step 1: Write proposal-boundary and workflow tests**

```python
def test_compiler_ignores_no_agent_supplied_risk_or_judge_field(compiler: StrategyCompiler) -> None:
    proposal = {
        "factor_recipes": [valid_recipe_payload()],
        "factor_weights": {"factor-a": 1.0},
        "target_size": 15,
        "rebalance_rule": "weekly",
        "hard_risk_policy_id": "agent-risk",
        "holdout_sessions": 5,
    }
    with pytest.raises(ValueError, match="proposal fields"):
        compiler.compile("strategy-price-baseline-v2", proposal, "quant-run-1")


def test_agent_context_has_no_final_holdout_metric_or_payload(context_manifest: dict[str, object]) -> None:
    serialized = json.dumps(context_manifest, sort_keys=True)
    assert "final_holdout" not in serialized
    assert "holdout_sessions" not in serialized
```

Add tests for content-addressed idempotency, qualified-factor-only strategy compilation, failed candidates retained in the trial count, final holdout executed only after locking, any content change creating a new generation, TradingAgents report opt-in, unsafe model keys, extra JSON, non-finite weights, and model text never entering safe error fields.
Artifact tests assert atomic directory publication, exact allowlisted members, checksum verification on read, same-ID/different-content rejection, path traversal rejection, no raw provider/model payload, and cleanup of failed staging directories.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_factor_research.py \
  backend/tests/application/test_strategy_compiler.py \
  backend/tests/application/test_quant_research.py \
  backend/tests/application/test_autoquant_model_researcher.py \
  backend/tests/infrastructure/test_research_artifacts.py -q
```

Expected: new services and structured output are absent.

- [ ] **Step 3: Implement registration, evaluation, locking, and proposal decoding**

```python
ALLOWED_PROPOSAL_KEYS = {
    "factor_recipes", "factor_weights", "target_size", "rebalance_rule", "conclusion"
}


def decode_agent_proposal(value: object) -> AgentStrategyProposal:
    if not isinstance(value, dict) or set(value) != ALLOWED_PROPOSAL_KEYS:
        raise ValueError("invalid Agent strategy proposal")
    return AgentStrategyProposal.create(
        factor_recipes=tuple(FactorRecipe.from_json(item) for item in value["factor_recipes"]),
        factor_weights=strict_weights(value["factor_weights"]),
        target_size=strict_int(value["target_size"], minimum=5, maximum=40),
        rebalance_rule=strict_rebalance_rule(value["rebalance_rule"]),
        conclusion=strict_text(value["conclusion"], maximum=4000),
    )
```

Change the LangGraph completion path so trials create immutable factor versions and development evaluations. The Agent sees development and walk-forward feedback only. Once a candidate is locked, the service creates a strategy version and runs final-holdout evaluation exactly once; subsequent changes fork a new generation and cannot reuse that holdout identity.
Write rolling metrics, quintile returns, neutralization residual summaries, gate evidence, and evaluation metadata through `ResearchArtifactStore`, then persist only its exact relative paths, row counts, and SHA-256 checksums in `artifacts_manifest_json`.

- [ ] **Step 4: Run GREEN plus AutoQuant safety regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_factor_research.py \
  backend/tests/application/test_strategy_compiler.py \
  backend/tests/application/test_quant_research.py \
  backend/tests/application/test_autoquant_model_researcher.py \
  backend/tests/application/test_quant_research_adapters.py \
  backend/tests/infrastructure/test_research_artifacts.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/application/factor_research.py backend/src/us_stock_quant/application/strategy_compiler.py backend/src/us_stock_quant/application/quant_research.py backend/src/us_stock_quant/application/autoquant_model_researcher.py backend/src/us_stock_quant/infrastructure/research_artifacts.py
```

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 6**

```bash
git add backend/src/us_stock_quant/application/factor_research.py \
  backend/src/us_stock_quant/application/strategy_compiler.py \
  backend/src/us_stock_quant/application/autoquant_model_researcher.py \
  backend/src/us_stock_quant/application/quant_research.py \
  backend/src/us_stock_quant/application/quant_research_adapters.py \
  backend/src/us_stock_quant/infrastructure/research_artifacts.py \
  backend/tests/application/test_factor_research.py \
  backend/tests/application/test_strategy_compiler.py \
  backend/tests/application/test_quant_research.py \
  backend/tests/application/test_autoquant_model_researcher.py \
  backend/tests/infrastructure/test_research_artifacts.py
git commit -m "feat: compile bounded Agent strategies"
```

---

### Task 7: Generalize the portfolio execution engine

**Files:**
- Create: `backend/src/us_stock_quant/domain/strategy_backtest.py`
- Modify: `backend/src/us_stock_quant/domain/backtest.py`
- Create: `backend/tests/domain/test_strategy_backtest.py`
- Modify: `backend/tests/domain/test_backtest.py`

**Interfaces:**
- Produces: `ExecutionScenario`, `PortfolioAccount`, `DailyPortfolioPoint`, `StrategyBacktestResult`, `StrategyTrade`, `StrategyRejection`, and `PortfolioBacktester.run(strategy, factor_scores, bars, membership, benchmarks, scenario, initial_cash)`.
- Produces typed helpers `rebalance_sessions`, `execution_session_for`, `target_weights_on`, `whole_share_orders`, `validate_orders`, `execute_orders`, `mark_to_market_until_next_rebalance`, and `align_benchmarks`.
- Supports execution `next_open`, `next_vwap`, and `delayed_open`; costs 15/30/50 bps; spread, slippage, square-root impact, whole shares, cash, and 5% 20-day ADV.
- Produces aligned SPY, QQQ, equal-weight-universe, and formal-strategy benchmark paths.

- [ ] **Step 1: Write portfolio golden tests**

```python
def test_execution_uses_the_exact_next_xnys_session() -> None:
    result = backtester().run(
        signals=signals_on(date(2026, 7, 2)),
        bars=holiday_fixture(),
        scenario=ExecutionScenario.next_open(cost_bps=15),
    )
    assert result.trades[0].session == date(2026, 7, 6)


def test_adv_limit_rejects_without_partially_filling() -> None:
    result = backtester().run(
        signals=one_large_target(), bars=thin_volume_fixture(),
        scenario=ExecutionScenario.next_open(cost_bps=15),
    )
    assert result.trades == ()
    assert result.rejections[0].code == "adv_participation_exceeded"
```

Add exact tests for VWAP, extra-day delay, each cost component, 15/30/50 bps, insufficient cash, whole shares, absent open/VWAP, split-adjusted prices, historical membership, rebalance rules, deterministic equal-weight benchmark, QQQ alignment, formal-strategy benchmark, no future reads, and repeated-input checksum equality.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/domain/test_strategy_backtest.py \
  backend/tests/domain/test_backtest.py -q
```

Expected: generalized simulator types and scenarios are absent.

- [ ] **Step 3: Implement the deterministic simulator**

```python
@dataclass(frozen=True, slots=True)
class ExecutionScenario:
    execution: Literal["next_open", "next_vwap", "delayed_open"]
    commission_bps: float
    half_spread_bps: float
    slippage_bps: float
    impact_coefficient: float
    maximum_adv_participation: float = 0.05
    whole_shares: bool = True


class PortfolioBacktester:
    def run(
        self,
        *,
        strategy: StrategyRecipe,
        factor_scores: pd.DataFrame,
        bars: pd.DataFrame,
        membership: Mapping[date, set[str]],
        benchmarks: Mapping[str, pd.Series],
        scenario: ExecutionScenario,
        initial_cash: float,
    ) -> StrategyBacktestResult:
        validate_backtest_inputs(
            strategy=strategy,
            factor_scores=factor_scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            initial_cash=initial_cash,
        )
        account = PortfolioAccount.create(initial_cash)
        trades: list[StrategyTrade] = []
        rejections: list[StrategyRejection] = []
        daily: list[DailyPortfolioPoint] = []
        for signal_session in rebalance_sessions(factor_scores, strategy.rebalance_rule):
            execution_session = execution_session_for(signal_session, scenario.execution)
            targets = target_weights_on(
                factor_scores, membership, signal_session, strategy.target_size
            )
            orders = whole_share_orders(
                account, targets, bars, execution_session, whole_shares=scenario.whole_shares
            )
            accepted, rejected = validate_orders(
                orders, bars, execution_session,
                maximum_adv_participation=scenario.maximum_adv_participation,
            )
            account, fills = execute_orders(account, accepted, bars, execution_session, scenario)
            trades.extend(fills)
            rejections.extend(rejected)
            daily.extend(mark_to_market_until_next_rebalance(account, bars, execution_session))
        return StrategyBacktestResult.create(
            strategy=strategy,
            scenario=scenario,
            daily=tuple(daily),
            trades=tuple(trades),
            rejections=tuple(rejections),
            benchmarks=align_benchmarks(daily, benchmarks),
        )
```

Define the called helpers in the same module with typed inputs and immutable outputs. Use explicit daily account state, one target rebalance per allowed session, and structured all-or-none rejection for every invalid order. Use XNYS sessions from `TradingCalendar`; never infer offsets from available rows.

- [ ] **Step 4: Run GREEN and existing backtest regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/domain/test_strategy_backtest.py \
  backend/tests/domain/test_backtest.py \
  backend/tests/domain/test_performance.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/domain/strategy_backtest.py backend/src/us_stock_quant/domain/backtest.py
```

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 7**

```bash
git add backend/src/us_stock_quant/domain/strategy_backtest.py \
  backend/src/us_stock_quant/domain/backtest.py \
  backend/tests/domain/test_strategy_backtest.py \
  backend/tests/domain/test_backtest.py
git commit -m "feat: generalize portfolio backtesting"
```

---

### Task 8: Persist fixed backtest scenarios and strategy gates

**Files:**
- Create: `backend/src/us_stock_quant/application/strategy_backtests.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Create: `backend/tests/application/test_strategy_backtests.py`
- Modify: `backend/tests/application/test_services.py`

**Interfaces:**
- Produces: `StrategyBacktestService.run(strategy_version_id, context_snapshot_id, *, protocol)`.
- Produces one immutable scenario set for `full`, each walk-forward fold, `final_holdout`, 15/30/50 bps, VWAP, +1 day delay, capacity, and breakeven cost.
- Produces the eight strategy gate groups consumed by promotion.

- [ ] **Step 1: Write scenario and promotion-gate tests**

```python
def test_fixed_protocol_cannot_accept_request_supplied_holdout_or_costs(service) -> None:
    with pytest.raises(TypeError):
        service.run(
            "strategy-candidate", "context-1", protocol="promotion",
            holdout_sessions=5,  # type: ignore[call-arg]
        )


def test_candidate_must_pass_every_strategy_gate(service, qualified_fixture) -> None:
    result = service.run("strategy-candidate", "context-1", protocol="promotion")
    assert {gate.code for gate in result.gates if gate.state == "passed"} == {
        "positive_holdout_sharpe", "sharpe_improvement", "net_return_improvement",
        "drawdown_tolerance", "walk_forward_majority", "cost_30bps_ir",
        "stress_50bps", "delay_resilience", "breakeven_cost",
        "adv_capacity", "portfolio_validity", "deflated_sharpe",
    }
```

Add exact-equality boundary tests for +0.10 Sharpe, 2 percentage-point drawdown, 60% folds, 30 bps IR, zero 50 bps return, positive delayed excess, 2x breakeven cost, 5% ADV, and 95% DSR. Add race/idempotency, stale manifest, partial scenario failure, and no-overwrite tests.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_strategy_backtests.py \
  backend/tests/application/test_services.py -q
```

Expected: `StrategyBacktestService` is absent.

- [ ] **Step 3: Implement scenario orchestration and immutable persistence**

```python
PROMOTION_SCENARIOS = (
    ScenarioSpec("base_open", "next_open", 15.0),
    ScenarioSpec("cost_30", "next_open", 30.0),
    ScenarioSpec("cost_50", "next_open", 50.0),
    ScenarioSpec("next_vwap", "next_vwap", 15.0),
    ScenarioSpec("delay_one_session", "delayed_open", 15.0),
)


def run(self, strategy_version_id: str, context_snapshot_id: str, *, protocol: str) -> str:
    if protocol not in {"exploration", "promotion"}:
        raise ValueError("invalid backtest protocol")
    identity = canonical_checksum(
        {"strategy_version_id": strategy_version_id,
         "context_snapshot_id": context_snapshot_id,
         "policy": FACTOR_PROMOTION_V1.version,
         "scenarios": [item.as_dict() for item in PROMOTION_SCENARIOS]}
    )
    return self._run_or_get(identity, strategy_version_id, context_snapshot_id, protocol)
```

Keep legacy `BacktestService.create` behavior for old API calls, but route every versioned promotion backtest through the new service and set non-null `strategy_version_id`. Store rejected orders in `backtest_rejections`, not inside an arbitrary metrics dictionary.

- [ ] **Step 4: Run GREEN plus service regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_strategy_backtests.py \
  backend/tests/application/test_services.py \
  backend/tests/application/test_signal_observation.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/application/strategy_backtests.py backend/src/us_stock_quant/application/services.py
```

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 8**

```bash
git add backend/src/us_stock_quant/application/strategy_backtests.py \
  backend/src/us_stock_quant/application/services.py \
  backend/tests/application/test_strategy_backtests.py \
  backend/tests/application/test_services.py
git commit -m "feat: evaluate strategy promotion scenarios"
```

---

### Task 9: Build promotion decisions, version diffs, and rollback requests

**Files:**
- Create: `backend/src/us_stock_quant/application/strategy_promotion.py`
- Create: `backend/tests/application/test_strategy_promotion.py`

**Interfaces:**
- Produces: `PromotionService.overview()`, `.factor_detail(id)`, `.strategy_detail(id)`, `.diff(id)`, `.request_activation(id, warnings, note, idempotency_key)`, and `.request_rollback(activation_id, note, idempotency_key)`.
- Activation request creates `activation_requested` and a pending activation only; it does not update `active_strategy`.
- Rollback targets the exact replaced formal version and becomes pending until a successful LIVE publication.

- [ ] **Step 1: Write gate, stale-evidence, idempotency, and diff tests**

```python
def test_hard_gate_failure_blocks_activation_even_with_user_acknowledgement(service) -> None:
    with pytest.raises(ResearchFailure) as captured:
        service.request_activation(
            "strategy-failed", warnings=("short_shadow_history",),
            note="I understand", idempotency_key="request-1"
        )
    assert captured.value.code == "judge_gate_failed"


def test_approval_creates_pending_without_changing_the_active_pointer(service) -> None:
    before = service.active_strategy()
    activation = service.request_activation(
        "strategy-qualified", warnings=(), note="Activate after refresh",
        idempotency_key="request-2",
    )
    assert activation.state == "pending"
    assert service.active_strategy() == before
```

Add checksum-staleness, snapshot change, duplicate request, concurrent pending request, changed formal version, required warning acknowledgements, safe note bounds, factor/weight/target/rebalance/holdings/cash diff, rollback chain, and immutable historical-read tests.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest backend/tests/application/test_strategy_promotion.py -q
```

Expected: promotion service is absent.

- [ ] **Step 3: Implement fixed revalidation and append-only requests**

```python
def request_activation(
    self,
    strategy_version_id: str,
    *,
    warnings: tuple[str, ...],
    note: str,
    idempotency_key: str,
) -> StrategyActivation:
    candidate = self._load_complete_candidate(strategy_version_id)
    self._verify_checksums(candidate)
    failed = tuple(gate for gate in candidate.gates if gate.state == "failed")
    if failed:
        raise ResearchFailure("judge_gate_failed", retryable=False)
    self._verify_warning_acknowledgements(candidate, warnings)
    return self.repository.create_pending(candidate, warnings, note, idempotency_key)
```

Derive displayed status from the event stream. Never overwrite a strategy-version row to represent state. Only allow fixed warning codes `short_shadow_history`, `optional_provider_coverage`, `large_holding_change`, and `small_regime_sample`.

- [ ] **Step 4: Run GREEN and persistence regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_strategy_promotion.py \
  backend/tests/infrastructure/test_research_repositories.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/application/strategy_promotion.py
```

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 9**

```bash
git add backend/src/us_stock_quant/application/strategy_promotion.py backend/tests/application/test_strategy_promotion.py
git commit -m "feat: add strategy promotion decisions"
```

---

### Task 10: Make screening, signals, portfolio targets, and Today decisions strategy-aware

**Files:**
- Create: `backend/src/us_stock_quant/application/active_strategy.py`
- Modify: `backend/src/us_stock_quant/domain/factors.py`
- Modify: `backend/src/us_stock_quant/domain/screening.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/application/signal_observation.py`
- Create: `backend/tests/application/test_active_strategy.py`
- Modify: `backend/tests/domain/test_screening.py`
- Modify: `backend/tests/application/test_services.py`
- Modify: `backend/tests/application/test_signal_observation.py`

**Interfaces:**
- Produces: `ActiveStrategyResolver.resolve(DataMode.LIVE) -> ResolvedStrategy`.
- Produces: `score_strategy(frame, resolved_strategy) -> pd.DataFrame` while preserving fixed eligibility and hard risk.
- New screenings, signals, portfolio target models, and Today decisions carry the exact `strategy_version_id`; the seeded version remains numerically compatible with the existing `price-baseline-v2` ranking and execution logic.

- [ ] **Step 1: Write baseline compatibility and candidate-difference tests**

```python
def test_seeded_baseline_matches_price_baseline_v2_ranking(price_fixture) -> None:
    legacy = price_baseline_candidates(
        price_fixture.bars, price_fixture.benchmark,
        universe=price_fixture.universe, session=price_fixture.session, target_size=20,
    )
    versioned = score_strategy(
        price_fixture.factor_frame, baseline_resolved_strategy()
    ).head(20)
    assert versioned["ticker"].tolist() == [item.ticker for item in legacy]
    assert versioned["rank"].tolist() == [item.rank for item in legacy]


def test_today_decision_exposes_exact_strategy_version(container) -> None:
    decision = container.today.get(DataMode.LIVE)
    assert decision["strategy_version_id"] == "strategy-price-baseline-v2"
    assert decision["screening"]["strategy_version_id"] == decision["strategy_version_id"]
```

Add tests that candidate weights change ranking, target size changes the constrained portfolio, weekly/biweekly/monthly gates use XNYS sessions, no strategy exists outside LIVE, hard-risk values cannot differ, legacy rows remain readable, and active-version changes do not mutate earlier results.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_active_strategy.py \
  backend/tests/domain/test_screening.py \
  backend/tests/application/test_services.py \
  backend/tests/application/test_signal_observation.py -q
```

Expected: resolver and strategy links are absent.

- [ ] **Step 3: Implement version-aware scoring and reads**

```python
@dataclass(frozen=True, slots=True)
class ResolvedStrategy:
    version_id: str
    recipe: StrategyRecipe
    lock_version: int


class ActiveStrategyResolver:
    def resolve(self, mode: DataMode = DataMode.LIVE) -> ResolvedStrategy:
        if mode is not DataMode.LIVE:
            raise ModeMismatchError("formal strategy exists only in LIVE mode")
        return self.repository.get_active_with_recipe(mode)
```

Pass `ResolvedStrategy` explicitly into scoring, portfolio-target construction, signal generation, and Today-decision construction. Keep liquidity, price, history, coverage, cash, sector, concentration, and risk constraints outside the recipe evaluator. The first successful version-aware LIVE publication uses the seeded price-only formal version; it does not relabel the prior `current-multifactor-v1` screening. Persist a strategy-bound Today decision and read it for historical requests instead of recomputing it under the current version.

- [ ] **Step 4: Run GREEN plus holding/Today regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_active_strategy.py \
  backend/tests/domain/test_screening.py \
  backend/tests/application/test_services.py \
  backend/tests/application/test_signal_observation.py \
  backend/tests/application/test_holding_analysis.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/application/active_strategy.py backend/src/us_stock_quant/domain/factors.py backend/src/us_stock_quant/domain/screening.py backend/src/us_stock_quant/application/services.py backend/src/us_stock_quant/application/signal_observation.py
```

Expected: all selected Python tests pass. Frontend Today-page regression is included in the full frontend gate in Task 14.

- [ ] **Step 5: Commit Task 10**

```bash
git add backend/src/us_stock_quant/application/active_strategy.py \
  backend/src/us_stock_quant/domain/factors.py \
  backend/src/us_stock_quant/domain/screening.py \
  backend/src/us_stock_quant/application/services.py \
  backend/src/us_stock_quant/application/signal_observation.py \
  backend/tests/application/test_active_strategy.py \
  backend/tests/domain/test_screening.py \
  backend/tests/application/test_services.py \
  backend/tests/application/test_signal_observation.py
git commit -m "feat: bind decisions to strategy versions"
```

---

### Task 11: Publish LIVE snapshots and pending activations atomically

**Files:**
- Modify: `backend/src/us_stock_quant/infrastructure/snapshot_store.py`
- Modify: `backend/src/us_stock_quant/application/data_coordinator.py`
- Create: `backend/src/us_stock_quant/application/live_publication.py`
- Modify: `backend/src/us_stock_quant/application/signal_observation.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/api/routes/system.py`
- Create: `backend/tests/application/test_live_publication.py`
- Modify: `backend/tests/application/test_live_refresh.py`
- Modify: `backend/tests/infrastructure/test_snapshot_store.py`
- Modify: `backend/tests/api/test_endpoints.py`

**Interfaces:**
- Produces: `DailySnapshotCoordinator.stage(years) -> SnapshotCandidate` without changing file or DB active pointers.
- Produces: `SnapshotStore.materialize(staged) -> manifest` that moves immutable files but does not write `active.json`.
- Produces: `LivePublicationService.run(years) -> SnapshotRef` that writes snapshot, screening, signal outcomes, a new signal batch when due, Today decision, activation event, snapshot active pointer, and strategy active pointer in one DB transaction.
- `POST /api/v1/data/refresh` calls `container.live_publication.run()`; the removed `live_research` name is not kept as a second orchestration path.

- [ ] **Step 1: Write late-failure, concurrency, and rollback tests**

```python
@pytest.mark.parametrize(
    "failure_point",
    ["screening", "signals", "today_decision", "activation_event", "strategy_pointer"],
)
def test_late_failure_keeps_every_old_active_record(container, failure_point: str) -> None:
    before = capture_active_state(container)
    container.live_publication.fail_at = failure_point
    with pytest.raises(RuntimeError):
        container.live_publication.run(years=10)
    assert capture_active_state(container) == before


def test_activation_and_snapshot_switch_in_one_transaction(container) -> None:
    candidate = qualified_pending_activation(container)
    snapshot = container.live_publication.run(years=10)
    state = capture_active_state(container)
    assert state.snapshot_id == snapshot.id
    assert state.strategy_version_id == candidate.strategy_version_id
    assert state.today_strategy_version_id == candidate.strategy_version_id
```

Add tests for materialization failure, DB failure after materialization leaving an unreferenced file only, repeated snapshot identity, duplicate activation request, two refresh workers, optimistic-lock conflict, rollback request, service restart, no pending activation, pointer-file corruption, and historical decisions remaining unchanged.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_live_publication.py \
  backend/tests/application/test_live_refresh.py \
  backend/tests/infrastructure/test_snapshot_store.py \
  backend/tests/api/test_endpoints.py -q
```

Expected: current coordinator promotes files and active pointers before derived records can be committed, so atomic assertions fail.

- [ ] **Step 3: Split staging from publication and implement one transaction**

```python
class LivePublicationService:
    def run(self, *, years: int = 10) -> SnapshotRef:
        with self.data.live_refresh_lock():
            candidate = self.coordinator.stage(years=years)
            manifest = self.store.materialize(candidate.staged)
            pending = self.promotion.pending_for_live()
            resolved = self.promotion.resolve_publication_strategy(pending)
            products = self.builder.build(candidate, manifest, resolved)
            with self.database.session_factory.begin() as session:
                self.repository.publish(
                    session=session,
                    candidate=candidate,
                    manifest=manifest,
                    products=products,
                    strategy=resolved,
                    pending_activation=pending,
                )
            return candidate.snapshot
```

Delete runtime reads of `active.json`; `DataService.active_snapshot` plus `manifest_for(mode, snapshot_id)` is the sole read path. Keep the legacy file only as non-authoritative migration input if it exists. After a failed DB transaction, retain the previous database pointers and allow a bounded orphan cleanup to remove only unreferenced `.staging-*` and finalized snapshot directories older than 24 hours.

- [ ] **Step 4: Run GREEN plus full LIVE-path regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_live_publication.py \
  backend/tests/application/test_live_refresh.py \
  backend/tests/application/test_data_coordinator.py \
  backend/tests/application/test_signal_observation.py \
  backend/tests/infrastructure/test_snapshot_store.py \
  backend/tests/api/test_endpoints.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/application/live_publication.py backend/src/us_stock_quant/application/data_coordinator.py backend/src/us_stock_quant/infrastructure/snapshot_store.py backend/src/us_stock_quant/application/container.py
```

Expected: all selected tests pass and no test writes an authoritative file pointer.

- [ ] **Step 5: Commit Task 11**

```bash
git add backend/src/us_stock_quant/infrastructure/snapshot_store.py \
  backend/src/us_stock_quant/application/data_coordinator.py \
  backend/src/us_stock_quant/application/live_publication.py \
  backend/src/us_stock_quant/application/signal_observation.py \
  backend/src/us_stock_quant/application/container.py \
  backend/src/us_stock_quant/api/routes/system.py \
  backend/tests/application/test_live_publication.py \
  backend/tests/application/test_live_refresh.py \
  backend/tests/infrastructure/test_snapshot_store.py \
  backend/tests/api/test_endpoints.py
git commit -m "feat: publish strategy activations atomically"
```

---

### Task 12: Expose strict research and promotion APIs

**Files:**
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Create: `backend/src/us_stock_quant/api/routes/research_promotion.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/src/us_stock_quant/api/routes/backtests.py`
- Modify: `backend/src/us_stock_quant/api/errors.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Create: `backend/tests/api/test_research_promotion_endpoints.py`
- Create: `backend/tests/api/test_backtest_endpoints.py`

**Interfaces:**
- Implements every endpoint in design section 9 with strict `extra='forbid'` schemas.
- Lists use opaque stable keyset cursors and default `limit=20`, maximum `50`.
- Activation, rollback, and versioned backtest writes return `202 RunAccepted` and use the existing safe Run poller.

- [ ] **Step 1: Write endpoint shape and security tests**

```python
def test_failed_gate_is_a_safe_fixed_error(client) -> None:
    response = client.post(
        "/api/v1/research/strategy-versions/strategy-failed/activation-requests",
        json={"warnings": [], "note": "reviewed", "idempotency_key": "request-1"},
    )
    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "judge_gate_failed",
            "message": "The strategy has not passed every fixed promotion gate.",
            "details": {},
            "retryable": False,
        }
    }
```

Add exact response-model tests for overview, factor summary/detail/evaluations, strategy summary/detail/diff, activation, rollback, versioned backtest, malformed cursor, unknown ID, non-finite values, extra keys, raw payload injection, secret-like exception, wrong mode, and request attempts to set Judge or risk fields.

- [ ] **Step 2: Run focused tests and record RED**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/api/test_research_promotion_endpoints.py \
  backend/tests/api/test_backtest_endpoints.py -q
```

Expected: routes and response models are absent.

- [ ] **Step 3: Implement strict schemas and routes**

```python
class StrategyActivationRequest(StrictApiModel):
    warnings: tuple[Literal[
        "short_shadow_history", "optional_provider_coverage",
        "large_holding_change", "small_regime_sample"
    ], ...] = ()
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    idempotency_key: Annotated[
        str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
    ]


@router.post(
    "/strategy-versions/{strategy_version_id}/activation-requests",
    status_code=202,
    response_model=RunAccepted,
)
def request_activation(
    strategy_version_id: str,
    request: StrategyActivationRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    return RunAccepted(run_id=container.runs.submit(
        "strategy_activation_request",
        lambda: container.promotion.request_activation(strategy_version_id, **request.model_dump()),
    ))
```

Map only the fixed error taxonomy from the design. Unexpected exceptions remain internal 500 errors with the existing generic safe envelope; they are never copied into `details`.

- [ ] **Step 4: Run GREEN plus API regression**

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/api/test_research_promotion_endpoints.py \
  backend/tests/api/test_backtest_endpoints.py \
  backend/tests/api/test_quant_research_endpoints.py \
  backend/tests/api/test_async_runs.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/api backend/tests/api/test_research_promotion_endpoints.py
```

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 12**

```bash
git add backend/src/us_stock_quant/api/schemas.py \
  backend/src/us_stock_quant/api/routes/research_promotion.py \
  backend/src/us_stock_quant/api/routes/__init__.py \
  backend/src/us_stock_quant/api/routes/backtests.py \
  backend/src/us_stock_quant/api/errors.py \
  backend/src/us_stock_quant/application/container.py \
  backend/tests/api/test_research_promotion_endpoints.py \
  backend/tests/api/test_backtest_endpoints.py
git commit -m "feat: expose research promotion APIs"
```

---

### Task 13: Add strict frontend contracts and client operations

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`

**Interfaces:**
- Produces `ResearchOverview`, `FactorVersionSummary`, `FactorVersionDetail`, `FactorEvaluation`, `StrategyVersionSummary`, `StrategyVersionDetail`, `StrategyVersionDiff`, `BacktestScenario`, and `StrategyActivation` TypeScript types.
- Produces client methods matching all Task 12 endpoints and existing `RunAccepted` polling.

- [ ] **Step 1: Write strict decoder and request tests**

```typescript
it.each([
  ["NaN metric", { ...validFactorDetail, metrics: { rank_ic_20d: Number.NaN } }],
  ["raw provider body", { ...validFactorDetail, raw_payload: { api_key: "secret" } }],
  ["unknown gate", { ...validFactorDetail, gates: [{ code: "agent_override", state: "passed" }] }],
])("rejects unsafe factor detail: %s", async (_name, payload) => {
  mockJson(payload);
  await expect(client.factorVersion("factor-1")).rejects.toMatchObject({ code: "invalid_response" });
});
```

Add tests for every nullable field, missing versus numeric zero, cursor encoding, limits, activation/rollback bodies, top-level and nested extra keys, non-object errors, secret-like error details, versioned backtest body, abort signals, and accepted Run terminal polling.

- [ ] **Step 2: Run focused tests and record RED**

```bash
cd frontend && npm test -- --run src/api/client.test.ts
```

Expected: methods and decoders are absent.

- [ ] **Step 3: Implement exact recursive decoders**

```typescript
function decodeGate(value: unknown, label: string): ResearchGate {
  const row = exactObject(value, ["code", "state", "actual", "threshold", "message"], label);
  return {
    code: fixedGateCode(row.code, `${label}.code`),
    state: oneOf(row.state, ["passed", "failed", "warning"], `${label}.state`),
    actual: nullableFiniteNumber(row.actual, `${label}.actual`),
    threshold: nullableFiniteNumber(row.threshold, `${label}.threshold`),
    message: boundedString(row.message, `${label}.message`, 500),
  };
}
```

Use exact-key decoding at every nested level. Copy failed Run `details` to `{}` after verifying it is an object, matching the existing news-refresh boundary. Do not keep unknown keys in TypeScript objects.

- [ ] **Step 4: Run GREEN, typecheck, and client regression**

```bash
cd frontend && npm test -- --run src/api/client.test.ts
cd frontend && npm run typecheck
```

Expected: tests and typecheck pass.

- [ ] **Step 5: Commit Task 13**

```bash
git add frontend/src/api/contracts.ts frontend/src/api/client.ts frontend/src/api/client.test.ts
git commit -m "feat: add research promotion client"
```

---

### Task 14: Build the four-domain research workbench

**Files:**
- Modify: `frontend/src/features/research/ResearchPage.tsx`
- Create: `frontend/src/features/research/ResearchOverview.tsx`
- Create: `frontend/src/features/research/FactorLibrary.tsx`
- Create: `frontend/src/features/research/BacktestLab.tsx`
- Create: `frontend/src/features/research/StrategyVersions.tsx`
- Create: `frontend/src/features/research/StrategyActivationSheet.tsx`
- Create: `frontend/src/features/research/researchRoute.ts`
- Modify: `frontend/src/styles/research.css`
- Modify: `frontend/src/features/research/ResearchPage.test.tsx`
- Create: `frontend/src/features/research/FactorLibrary.test.tsx`
- Create: `frontend/src/features/research/BacktestLab.test.tsx`
- Create: `frontend/src/features/research/StrategyVersions.test.tsx`

**Interfaces:**
- `/research?view=overview|factors|backtests|versions` is directly linkable and browser-history aware.
- Overview order is formal/candidate, Agent Run, eight gate groups, recent experiments, activation/rollback state.
- Activation and rollback require a dedicated accessible confirmation sheet; a button is enabled only when the API detail says `activation_eligible=true`.

- [ ] **Step 1: Write behavior, accessibility, and responsive tests**

```tsx
it("keeps a hard-failed candidate visible but cannot activate it", async () => {
  renderResearch("/research?view=versions", clientWithFailedCandidate());
  expect(await screen.findByText("strategy-candidate-1")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "申请启用" })).toBeDisabled();
  expect(screen.getByText("20 日 Rank IC 未达到 0.02")).toBeInTheDocument();
});


it("opens an activation sheet, sends acknowledgement, and restores focus", async () => {
  const user = userEvent.setup();
  renderResearch("/research?view=versions", clientWithQualifiedCandidate());
  const trigger = await screen.findByRole("button", { name: "申请启用" });
  await user.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "确认策略启用请求" });
  await user.type(within(dialog).getByLabelText("审批备注"), "下一次 LIVE 刷新生效");
  await user.click(within(dialog).getByRole("button", { name: "创建待生效请求" }));
  await waitFor(() => expect(trigger).toHaveFocus());
});
```

Add tests for all four deep links, overview order, new Agent research sheet, factor desktop registry/detail, mobile inline detail, missing metric `—` plus reason, comparison scenarios, event timeline, diff fields, stale evidence, activation conflict refresh, rollback confirmation, Escape, focus trap, scroll lock, loading/error/empty states, no DEMO copy, and no generic failure copy.

- [ ] **Step 2: Run focused tests and record RED**

```bash
cd frontend && npm test -- --run \
  src/features/research/ResearchPage.test.tsx \
  src/features/research/FactorLibrary.test.tsx \
  src/features/research/BacktestLab.test.tsx \
  src/features/research/StrategyVersions.test.tsx
```

Expected: the four workbench components and deep-link routing are absent.

- [ ] **Step 3: Implement the approved workbench without changing global style tokens**

```tsx
const VIEWS = [
  ["overview", "研究总览"],
  ["factors", "因子库"],
  ["backtests", "回测实验"],
  ["versions", "策略版本"],
] as const;

export function ResearchPage() {
  const view = useResearchView();
  return (
    <main className="page-shell research-page" id="main-content">
      <ResearchWorkbenchTabs views={VIEWS} active={view} />
      {view === "overview" ? <ResearchOverview /> : null}
      {view === "factors" ? <FactorLibrary /> : null}
      {view === "backtests" ? <BacktestLab /> : null}
      {view === "versions" ? <StrategyVersions /> : null}
    </main>
  );
}
```

Reuse the current Northstar tokens, system typography, status chips, metric tables, and responsive breakpoints. Desktop factor layout is registry plus detail; mobile is one column with detail immediately after selection. Use semantic tables only where columns remain meaningful; convert comparison matrices to labeled definition groups on 390px.

- [ ] **Step 4: Run GREEN, full frontend tests, typecheck, and build**

```bash
cd frontend && npm test -- --run
cd frontend && npm run typecheck
cd frontend && npm run build
```

Expected: all frontend tests, typecheck, and production build pass without React act warnings.

- [ ] **Step 5: Commit Task 14**

```bash
git add frontend/src/features/research/ResearchPage.tsx \
  frontend/src/features/research/ResearchOverview.tsx \
  frontend/src/features/research/FactorLibrary.tsx \
  frontend/src/features/research/BacktestLab.tsx \
  frontend/src/features/research/StrategyVersions.tsx \
  frontend/src/features/research/StrategyActivationSheet.tsx \
  frontend/src/features/research/researchRoute.ts \
  frontend/src/features/research/ResearchPage.test.tsx \
  frontend/src/features/research/FactorLibrary.test.tsx \
  frontend/src/features/research/BacktestLab.test.tsx \
  frontend/src/features/research/StrategyVersions.test.tsx \
  frontend/src/styles/research.css
git commit -m "feat: build factor research workbench"
```

---

### Task 15: Prove the complete promotion and rollback workflow

**Files:**
- Create: `backend/tests/integration/test_factor_promotion_workflow.py`
- Create: `frontend/e2e/factor-research-promotion.spec.ts`
- Modify: `docs/architecture.md`
- Modify: `docs/data-methodology.md`
- Modify: `docs/operations.md`
- Modify: `README.md`

**Interfaces:**
- Proves Agent Run → factor version → Judge → strategy version → fixed backtest → activation request → pending → successful LIVE publication → versioned Today decision → rollback request → reactivation.
- Proves every failed step preserves the prior LIVE snapshot, active strategy, Today decision, and historical records.

- [ ] **Step 1: Write end-to-end backend and browser acceptance tests**

```python
def test_complete_manual_promotion_and_rollback(container, qualified_panel) -> None:
    run_id = create_approved_agent_run(container, qualified_panel)
    strategy_id = complete_candidate(container, run_id)
    activation = request_activation(container, strategy_id)
    assert container.today.get()["strategy_version_id"] == "strategy-price-baseline-v2"
    first_snapshot = container.live_publication.run(years=10)
    assert container.today.get()["strategy_version_id"] == strategy_id
    rollback = container.promotion.request_rollback(
        activation.id, note="Restore baseline", idempotency_key="rollback-1"
    )
    second_snapshot = container.live_publication.run(years=10)
    assert second_snapshot.id != first_snapshot.id
    assert container.today.get()["strategy_version_id"] == "strategy-price-baseline-v2"
    assert container.promotion.get_activation(rollback.id).state == "completed"
```

```typescript
test("qualified strategy becomes formal only after LIVE refresh and can roll back", async ({ page }) => {
  await page.goto("/research?view=versions");
  await page.getByRole("button", { name: "申请启用" }).click();
  await page.getByLabel("审批备注").fill("Browser acceptance");
  await page.getByRole("button", { name: "创建待生效请求" }).click();
  await expect(page.getByText("等待下一次 LIVE 刷新")).toBeVisible();
  await triggerFixtureLiveRefresh(page);
  await expect(page.getByText("当前正式策略")).toContainText("strategy-candidate");
  await page.getByRole("button", { name: "申请回滚" }).click();
  await page.getByLabel("回滚备注").fill("Restore prior formal version");
  await page.getByRole("button", { name: "创建回滚请求" }).click();
  await triggerFixtureLiveRefresh(page);
  await expect(page.getByText("当前正式策略")).toContainText("price-baseline-v2");
});
```

Define the LIVE-refresh helper in the same Playwright file and validate the safe Run contract:

```typescript
async function triggerFixtureLiveRefresh(page: Page): Promise<string> {
  const response = await page.request.post("/api/v1/data/refresh", {
    data: { mode: "live" },
  });
  expect(response.status()).toBe(202);
  const accepted = await response.json() as { run_id?: unknown };
  expect(typeof accepted.run_id).toBe("string");
  const runId = accepted.run_id as string;
  await expect.poll(async () => {
    const runResponse = await page.request.get(`/api/v1/runs/${runId}`);
    expect(runResponse.status()).toBe(200);
    const run = await runResponse.json() as { state?: unknown; error?: unknown };
    if (run.state === "failed") throw new Error("fixture LIVE refresh failed");
    return run.state;
  }, { timeout: 90_000 }).toBe("succeeded");
  return runId;
}
```

Browser acceptance must also cover a failed gate, stale evidence, activation conflict, refresh failure, 1440x1000 desktop, 390x844 mobile, no horizontal overflow, no DEMO state, and no order submission request.

- [ ] **Step 2: Run acceptance tests and record RED**

```bash
backend/.venv/bin/python -m pytest backend/tests/integration/test_factor_promotion_workflow.py -q
cd frontend && npm run e2e -- factor-research-promotion.spec.ts
```

Expected: orchestration fixtures or workflow assertions fail until all earlier tasks are integrated.

- [ ] **Step 3: Complete container wiring and operational documentation**

Document the exact LIVE research flow, point-in-time timestamps, data minima, all factor and strategy gates, the hidden final holdout, orphan snapshot cleanup, activation conflicts, safe retry, rollback semantics, SQLite backup, and the fact that the feature never creates orders. Add a startup check that `active_strategy`, active LIVE snapshot, latest screening, and latest Today decision either share one version identity or the API reports `live_refresh_failed` while continuing to serve the previous complete state.

- [ ] **Step 4: Run all quality gates**

```bash
make verify
make e2e
backend/.venv/bin/python -m pytest backend/tests/integration/test_factor_promotion_workflow.py -q
node scripts/verify-no-secret.mjs backend frontend docs README.md
git diff --check
```

Expected:

- backend test suite passes with only the existing explicit opt-in provider smoke skipped;
- frontend Vitest suite passes;
- Ruff, TypeScript typecheck, and production build pass;
- Playwright passes desktop and mobile acceptance;
- secret scanner prints `No provider secrets found.`;
- `git diff --check` exits 0.

- [ ] **Step 5: Commit Task 15**

```bash
git add backend/tests/integration/test_factor_promotion_workflow.py \
  frontend/e2e/factor-research-promotion.spec.ts \
  docs/architecture.md docs/data-methodology.md docs/operations.md README.md
git commit -m "test: prove factor promotion workflow"
```

## Final Review Checklist

- [ ] Every one of the 13 acceptance criteria in the approved design maps to at least one automated test above.
- [ ] No Agent-readable file or API response contains the final 252-session holdout.
- [ ] Every new LIVE screening, signal batch, backtest, and Today decision has a non-null `strategy_version_id`.
- [ ] A failed refresh leaves the prior snapshot, active strategy, screening, signal batch, and Today decision active together.
- [ ] Activation and rollback never rewrite prior rows.
- [ ] No endpoint accepts Judge, split, holdout, cost-policy, or hard-risk overrides for promotion runs.
- [ ] No user-visible missing value is rendered as zero.
- [ ] No test or production code contacts a broker or creates an executable order.
- [ ] The implementation contains no second backtest runtime and no second Python version.
- [ ] The feature is usable at 1440x1000 and 390x844 without horizontal overflow.
