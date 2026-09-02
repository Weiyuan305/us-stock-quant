# Northstar Automatic Factor Lifecycle Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Connect natural-language factor research to immutable factor evidence, automatic five-scenario challenger backtests, hard shadow validation, manual activation, active-only daily decisions, and deterministic risk-sized manual recommendations.

**Architecture:** Reuse the existing `FactorResearchService`, fixed `FactorJudge`, `StrategyCompiler`, `StrategyBacktestService`, `CapitalReferenceService`, `ActiveStrategyResolver`, and `DecisionSnapshot` pipeline. Add a small durable lifecycle orchestrator and append-only event ledger between strategy compilation and versioned backtesting, then expose verified factor/backtest evidence to the UI. Extend the existing deterministic execution-sizing boundary for 2% loss budgeting, quarter-Kelly shrinkage, and a 5% start-of-day equity halt; no model or UI path may submit orders.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy/Alembic, pandas/NumPy/PyArrow, Qlib adapter, exchange-calendars, React 19/TypeScript/Vitest, Tauri 2/Rust, SQLite, macOS Keychain.

## Global Constraints

- LIVE data only; no Demo data, current-data historical fill, fabricated neutral values, or silent fallback.
- Default research budget is 15 rounds; accepted range remains 3–20 rounds and the user may choose any integer in that range.
- Agent output is limited to the registered Factor Contract DSL; no arbitrary Python, shell, network, credential, account, Judge, holdout, risk-policy, activation, or order access.
- Weekly shadow validation requires at least 52 observations and 252 sessions; biweekly 30 and 300; monthly 20 and 420. Users may extend but never shorten these limits.
- Planned loss for a new trade is capped at 2% of account equity and may only be reduced by cash, concentration, liquidity, share increment, or quarter-Kelly limits.
- The start-of-day equity halt defaults to 5%; users may lower but never raise it. A halt blocks new buys/adds and never submits liquidation orders.
- Only factors referenced by the current `active_strategy` may affect the official Decision Snapshot.
- Historical records are append-only and remain bound to their data, code, Judge, dependency, and environment checksums.
- No broker connection, order-submission route, automatic activation, or automatic user approval may be introduced.
- Third-party analytics must pass license, Python 3.12, macOS arm64, deterministic-offline, pinned-version, numerical-parity, and DMG acceptance gates before becoming packaged runtime dependencies.

---

### Task 1: Durable Lifecycle and Semantic Trial Schema

**Files:**
- Create: `backend/src/us_stock_quant/domain/factor_lifecycle.py`
- Create: `backend/src/us_stock_quant/infrastructure/factor_lifecycle_schema_v0028.py`
- Create: `backend/alembic/versions/20260902_0028_automatic_factor_lifecycle.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/schema_revision.py`
- Test: `backend/tests/domain/test_factor_lifecycle.py`
- Test: `backend/tests/infrastructure/test_factor_lifecycle_schema.py`
- Test: `backend/tests/infrastructure/test_database.py`

**Interfaces:**
- Produces: `FactorLifecycleState`, `FactorLifecycleEvent`, `FactorLifecycleJob`.
- Produces tables: `factor_trial_families`, `factor_lifecycle_jobs`, `factor_lifecycle_events`.
- A lifecycle job is mutable operational state; every meaningful transition is also an immutable event.

- [ ] **Step 1: Write failing domain tests for legal state transitions and fixed safe failures**

```python
def test_lifecycle_can_only_follow_the_fixed_order() -> None:
    job = FactorLifecycleJob.pending(
        run_id="quant-run-1",
        context_snapshot_id="context-1",
        strategy_version_id="strategy-1",
        input_checksum="a" * 64,
        now=NOW,
    )
    running, event = job.transition(FactorLifecycleState.BACKTEST_RUNNING, now=NOW)
    assert running.state is FactorLifecycleState.BACKTEST_RUNNING
    assert event.event_type == "backtest_started"
    with pytest.raises(ValueError, match="transition"):
        running.transition(FactorLifecycleState.SHADOW, now=NOW)


def test_lifecycle_failure_codes_are_fixed_and_retryability_is_derived() -> None:
    failure = LifecycleFailure.from_code("provider_rate_limited")
    assert failure.retryable is True
    with pytest.raises(ValueError, match="failure code"):
        LifecycleFailure.from_code("raw-provider-exception")
```

- [ ] **Step 2: Run the domain tests and verify the missing module failure**

Run: `backend/.venv/bin/pytest -q backend/tests/domain/test_factor_lifecycle.py`

Expected: FAIL with `ModuleNotFoundError: us_stock_quant.domain.factor_lifecycle`.

- [ ] **Step 3: Implement the fixed domain model**

```python
class FactorLifecycleState(StrEnum):
    PENDING_BACKTEST = "pending_backtest"
    BACKTEST_RUNNING = "backtest_running"
    QUALIFIED_NOT_ACTIVE = "qualified_not_active"
    STRATEGY_CANDIDATE = "strategy_candidate"
    SHADOW = "shadow"
    ACTIVE = "active"
    REJECTED = "rejected"
    INCONCLUSIVE = "inconclusive"
    DEGRADED = "degraded"
    SUSPENDED = "suspended"
    RETIRED = "retired"


SAFE_LIFECYCLE_FAILURES = MappingProxyType({
    "provider_rate_limited": True,
    "provider_unavailable": True,
    "data_stale": True,
    "coverage_insufficient": False,
    "statistically_rejected": False,
    "overfit_rejected": False,
    "cost_rejected": False,
    "redundant_rejected": False,
    "final_authority_changed": True,
    "execution_failed": True,
})
```

- [ ] **Step 4: Write failing migration tests**

```python
def test_v0028_adds_lifecycle_and_semantic_family_authority(database: Database) -> None:
    with database.engine.connect() as connection:
        assert inspect(connection).has_table("factor_trial_families")
        assert inspect(connection).has_table("factor_lifecycle_jobs")
        assert inspect(connection).has_table("factor_lifecycle_events")
        assert connection.execute(text(
            "SELECT version_num FROM alembic_version"
        )).scalar_one() == "20260902_0028"
```

- [ ] **Step 5: Implement ORM rows, strict checks, triggers, and migration**

The schema must enforce one job per research run, one family link per `(attempt_id, family)`, unique semantic checksums, fixed lifecycle states, fixed event types, and immutable lifecycle events. `factor_lifecycle_jobs` stores `attempt_count`, `last_heartbeat_at`, `backtest_id`, `backtest_trial_id`, and `safe_failure_code`; it must not store raw exception text.

- [ ] **Step 6: Run schema and database tests**

Run: `backend/.venv/bin/pytest -q backend/tests/domain/test_factor_lifecycle.py backend/tests/infrastructure/test_factor_lifecycle_schema.py backend/tests/infrastructure/test_database.py`

Expected: PASS.

- [ ] **Step 7: Commit Task 1**

```bash
git add backend/src/us_stock_quant/domain/factor_lifecycle.py backend/src/us_stock_quant/infrastructure/factor_lifecycle_schema_v0028.py backend/src/us_stock_quant/infrastructure/orm.py backend/src/us_stock_quant/infrastructure/schema_revision.py backend/alembic/versions/20260902_0028_automatic_factor_lifecycle.py backend/tests/domain/test_factor_lifecycle.py backend/tests/infrastructure/test_factor_lifecycle_schema.py backend/tests/infrastructure/test_database.py
git commit -m "feat: add durable factor lifecycle authority"
```

### Task 2: Semantic Factor-Family Trial Ledger

**Files:**
- Modify: `backend/src/us_stock_quant/application/factor_research.py`
- Modify: `backend/src/us_stock_quant/infrastructure/research_repositories.py`
- Test: `backend/tests/application/test_factor_trial_ledger.py`
- Test: `backend/tests/infrastructure/test_research_repositories.py`

**Interfaces:**
- Consumes: `factor_trial_families` from Task 1.
- Produces: `AgentTrialLedger.family_trial_count(family: str) -> int` and `family_trials(factor_version_id: str) -> tuple[FactorFamilyTrial, ...]`.

- [ ] **Step 1: Write failing tests proving renames and parameter variants count as the same family**

```python
def test_semantic_family_counts_all_registered_variants(tmp_path: Path) -> None:
    ledger, attempts = prepared_ledger(tmp_path, count=2)
    ledger.record_proposal(attempts[0].id, proposal(family="momentum", window=20))
    ledger.record_proposal(attempts[1].id, proposal(family="momentum", window=21, name="renamed"))
    assert ledger.family_trial_count("momentum") == 2
```

- [ ] **Step 2: Run focused tests and confirm the missing method failure**

Run: `backend/.venv/bin/pytest -q backend/tests/application/test_factor_trial_ledger.py -k semantic_family`

Expected: FAIL with `AttributeError: AgentTrialLedger has no attribute family_trial_count`.

- [ ] **Step 3: Persist family links in the same transaction as a validated proposal**

Extract every strict `AgentStrategyProposal.factor.recipe.family`, normalize it with the same rules as `FactorRecipe`, and save an immutable row keyed by attempt and family. The semantic checksum payload is:

```python
{
    "authority": "northstar-factor-trial-family-v1",
    "attempt_id": attempt_id,
    "family": family,
    "parent_factor_version_id": recipe.parent_factor_version_id,
}
```

- [ ] **Step 4: Implement count/list repository methods and checksum verification**

Repository reads must verify the attempt, proposal, family row, and checksum still agree. A mismatch raises `ValueError("factor trial family authority is invalid")`.

- [ ] **Step 5: Run ledger and repository tests**

Run: `backend/.venv/bin/pytest -q backend/tests/application/test_factor_trial_ledger.py backend/tests/infrastructure/test_research_repositories.py`

Expected: PASS.

- [ ] **Step 6: Commit Task 2**

```bash
git add backend/src/us_stock_quant/application/factor_research.py backend/src/us_stock_quant/infrastructure/research_repositories.py backend/tests/application/test_factor_trial_ledger.py backend/tests/infrastructure/test_research_repositories.py
git commit -m "feat: count semantic factor family trials"
```

### Task 3: Automatic Qualified-to-Backtest Orchestration and Recovery

**Files:**
- Create: `backend/src/us_stock_quant/application/factor_lifecycle.py`
- Modify: `backend/src/us_stock_quant/application/quant_research.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/desktop/scheduler.py`
- Test: `backend/tests/application/test_factor_lifecycle.py`
- Test: `backend/tests/application/test_quant_research.py`
- Test: `backend/tests/desktop/test_scheduler.py`

**Interfaces:**
- Consumes: `StrategyBacktestService.run(strategy_version_id, context_snapshot_id, protocol="promotion")`.
- Produces: `FactorLifecycleService.schedule(...)`, `run(job_id)`, `recover_interrupted()`, and `snapshot_for_run(run_id)`.
- The research run is committed as `succeeded` before promotion backtest reservation because the existing input authority requires durable successful research authority.

- [ ] **Step 1: Write a failing end-to-end application test**

```python
def test_qualified_research_automatically_runs_fixed_challenger_once(tmp_path: Path) -> None:
    service, backtests, run_id = qualified_research_service(tmp_path)
    service.approve(run_id, approved=True, note="authorized")
    wait_for_terminal(service, run_id)
    lifecycle = service.lifecycle.snapshot_for_run(run_id)
    assert lifecycle.state in {
        FactorLifecycleState.STRATEGY_CANDIDATE,
        FactorLifecycleState.QUALIFIED_NOT_ACTIVE,
        FactorLifecycleState.REJECTED,
    }
    assert backtests.calls == [(lifecycle.strategy_version_id, lifecycle.context_snapshot_id, "promotion")]
    service.lifecycle.recover_interrupted()
    assert len(backtests.calls) == 1
```

- [ ] **Step 2: Run the test and verify no lifecycle service exists**

Run: `backend/.venv/bin/pytest -q backend/tests/application/test_factor_lifecycle.py::test_qualified_research_automatically_runs_fixed_challenger_once`

Expected: FAIL with missing lifecycle service/import.

- [ ] **Step 3: Implement idempotent scheduling and fixed result classification**

```python
result = self.strategy_backtests.run(
    job.strategy_version_id,
    job.context_snapshot_id,
    protocol="promotion",
)
if result.status != "completed":
    return self._finish(job, FactorLifecycleState.INCONCLUSIVE, "execution_failed")
if any(gate.state != "passed" for gate in result.gates):
    return self._finish(job, FactorLifecycleState.QUALIFIED_NOT_ACTIVE, None)
return self._finish(job, FactorLifecycleState.STRATEGY_CANDIDATE, None)
```

The job must record the returned backtest identity and the actual durable `StrategyBacktestTrialORM.id`. Statistical gate failure is a valid research result, not an infrastructure exception.

- [ ] **Step 4: Integrate after terminal research commit**

`QuantResearchService` must first persist `state="succeeded"`, `formal_state="completed"`, context identity, factor IDs, evaluation IDs, and strategy ID. It then schedules the lifecycle job and invokes it outside that transaction. Timeline nodes are append-only: `backtest_queued`, `backtest_running`, and one of `backtest_completed`, `backtest_inconclusive`, or `backtest_failed`.

- [ ] **Step 5: Add startup/scheduler recovery**

`Container.recover_startup()` and the desktop scheduler call `recover_interrupted()`. `pending_backtest` jobs run; stale `backtest_running` jobs are reconciled against durable trial completion before retry. Completed or non-retryable jobs are never rerun.

- [ ] **Step 6: Run focused orchestration tests**

Run: `backend/.venv/bin/pytest -q backend/tests/application/test_factor_lifecycle.py backend/tests/application/test_quant_research.py backend/tests/desktop/test_scheduler.py`

Expected: PASS, including crash-after-reservation, final-authority-change, idempotent recovery, cancellation, and active-strategy-stability cases.

- [ ] **Step 7: Commit Task 3**

```bash
git add backend/src/us_stock_quant/application/factor_lifecycle.py backend/src/us_stock_quant/application/quant_research.py backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/desktop/scheduler.py backend/tests/application/test_factor_lifecycle.py backend/tests/application/test_quant_research.py backend/tests/desktop/test_scheduler.py
git commit -m "feat: automatically validate qualified challengers"
```

### Task 4: Complete Dual-Benchmark and Factor Evidence Read Model

**Files:**
- Modify: `backend/src/us_stock_quant/application/quant_research_adapters.py`
- Modify: `backend/src/us_stock_quant/infrastructure/backtest_evidence.py`
- Modify: `backend/src/us_stock_quant/infrastructure/research_artifacts.py`
- Create: `backend/src/us_stock_quant/application/factor_evidence.py`
- Modify: `backend/src/us_stock_quant/application/strategy_promotion.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/routes/research_promotion.py`
- Test: `backend/tests/application/test_quant_research_adapters.py`
- Test: `backend/tests/infrastructure/test_backtest_evidence.py`
- Test: `backend/tests/infrastructure/test_research_artifacts.py`
- Test: `backend/tests/api/test_research_promotion_endpoints.py`

**Interfaces:**
- Produces benchmark `investable_equal_weight` using only each session's historical investable membership and point-in-time adjusted closes.
- Produces `FactorEvidenceRead` containing factor analytics, lifecycle, trial count, base-scenario equity curves, partitions, dual benchmarks, metrics, and verified artifact hashes.

- [ ] **Step 1: Write failing tests for the historical equal-weight benchmark**

```python
def test_context_exports_point_in_time_investable_equal_weight(tmp_path: Path) -> None:
    context = freeze_context_with_membership_change(tmp_path)
    artifact = read_csv(context, "benchmarks/investable_equal_weight.levels.csv")
    assert list(artifact.columns) == ["date", "available_at", "level"]
    assert artifact.loc[artifact["date"] == "2025-01-03", "level"].item() == pytest.approx(1.01)
    assert "DELISTED" not in members_after_its_exit(context)
```

- [ ] **Step 2: Run exporter/evidence tests and verify the missing benchmark failure**

Run: `backend/.venv/bin/pytest -q backend/tests/application/test_quant_research_adapters.py -k equal_weight backend/tests/infrastructure/test_backtest_evidence.py -k equal_weight`

Expected: FAIL because `investable_equal_weight` is absent.

- [ ] **Step 3: Build and freeze the equal-weight level series**

For every session, select only that session's membership, compute the equal-weight return from the prior tradeable close to the current close, compound from `1.0`, and stamp `available_at` at XNYS close. Missing required member prices make the benchmark evidence unavailable; they are never dropped and renormalized silently.

- [ ] **Step 4: Add safe artifact reading**

`ResearchArtifactStore.read_verified(evaluation_id)` must resolve only manifest-declared files beneath its root, reject symlinks, verify bytes and SHA-256, enforce existing row/size limits, and return JSON-compatible rows for `rolling_metrics`, `quintile_returns`, `neutralization_residuals`, and `gate_evidence`.

- [ ] **Step 5: Build the factor evidence service and API contract**

```python
@dataclass(frozen=True, slots=True)
class FactorEvidenceView:
    lifecycle_state: str
    semantic_trial_count: int
    first_hard_failure: str | None
    analytics: Mapping[str, object]
    equity: tuple[Mapping[str, object], ...]
    partitions: tuple[Mapping[str, object], ...]
    benchmarks: tuple[str, str]
    strategy_version_id: str | None
    backtest_id: str | None
```

The API returns numbers and safe fixed codes, not local paths or raw provider/model output.

- [ ] **Step 6: Run evidence and API tests**

Run: `backend/.venv/bin/pytest -q backend/tests/application/test_quant_research_adapters.py backend/tests/infrastructure/test_backtest_evidence.py backend/tests/infrastructure/test_research_artifacts.py backend/tests/api/test_research_promotion_endpoints.py`

Expected: PASS.

- [ ] **Step 7: Commit Task 4**

```bash
git add backend/src/us_stock_quant/application/quant_research_adapters.py backend/src/us_stock_quant/infrastructure/backtest_evidence.py backend/src/us_stock_quant/infrastructure/research_artifacts.py backend/src/us_stock_quant/application/factor_evidence.py backend/src/us_stock_quant/application/strategy_promotion.py backend/src/us_stock_quant/api/schemas.py backend/src/us_stock_quant/api/routes/research_promotion.py backend/tests/application/test_quant_research_adapters.py backend/tests/infrastructure/test_backtest_evidence.py backend/tests/infrastructure/test_research_artifacts.py backend/tests/api/test_research_promotion_endpoints.py
git commit -m "feat: expose verified dual benchmark factor evidence"
```

### Task 5: Hard Shadow Gate and Append-Only Strategy State

**Files:**
- Modify: `backend/src/us_stock_quant/application/capital_reference.py`
- Modify: `backend/src/us_stock_quant/application/strategy_promotion.py`
- Modify: `backend/src/us_stock_quant/infrastructure/research_repositories.py`
- Modify: `backend/src/us_stock_quant/api/errors.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Test: `backend/tests/application/test_capital_reference.py`
- Test: `backend/tests/application/test_strategy_promotion.py`
- Test: `backend/tests/api/test_research_promotion_endpoints.py`
- Test: `frontend/src/api/client.test.ts`

**Interfaces:**
- Consumes existing `CapitalReadinessAssessmentORM` and hard 52/252, 30/300, 20/420 gates.
- Produces fixed failure `shadow_evidence_incomplete` and strategy events `shadow_started`, `paper_ready`, `degraded`, `suspended`, and `retired`.
- Removes `short_shadow_history` from user-acknowledgeable activation warnings.

- [ ] **Step 1: Write a failing activation test**

```python
def test_passing_backtest_cannot_activate_before_hard_shadow_minimum(tmp_path: Path) -> None:
    service, candidate = promotable_candidate(tmp_path, shadow_observations=51, shadow_sessions=251)
    with pytest.raises(PromotionError) as failure:
        service.request_activation(candidate.id, warnings=(), note="approve", idempotency_key="k-1")
    assert failure.value.failure.code == "shadow_evidence_incomplete"
```

- [ ] **Step 2: Run focused tests and verify the current activation succeeds incorrectly**

Run: `backend/.venv/bin/pytest -q backend/tests/application/test_strategy_promotion.py -k shadow`

Expected: FAIL because promotion currently checks backtest gates but not capital/shadow readiness.

- [ ] **Step 3: Enforce the latest bound capital assessment**

Activation requires the newest checksum-valid assessment for the same candidate and context to have `state="capital_reference_ready"`, `ready=True`, and passed `shadow_observations`, `shadow_duration`, and `shadow_tracking_error` gates. No warning acknowledgement can bypass it.

- [ ] **Step 4: Emit idempotent lifecycle events from capital assessment transitions**

The first incomplete assessment emits `shadow_started`; the first ready assessment emits `paper_ready`. Later fixed monitoring failures emit `degraded` or `suspended` without changing the active strategy automatically. Repeated identical assessments do not duplicate events.

- [ ] **Step 5: Remove the obsolete warning from backend and frontend contracts**

The remaining acknowledgeable warnings are `optional_provider_coverage`, `large_holding_change`, and `small_regime_sample`. Existing legacy rows containing `short_shadow_history` remain readable as legacy history but cannot be submitted in new activation requests.

- [ ] **Step 6: Run promotion, capital, API, and frontend decoder tests**

Run: `backend/.venv/bin/pytest -q backend/tests/application/test_capital_reference.py backend/tests/application/test_strategy_promotion.py backend/tests/api/test_research_promotion_endpoints.py`

Run: `cd frontend && npm test -- --run src/api/client.test.ts`

Expected: PASS.

- [ ] **Step 7: Commit Task 5**

```bash
git add backend/src/us_stock_quant/application/capital_reference.py backend/src/us_stock_quant/application/strategy_promotion.py backend/src/us_stock_quant/infrastructure/research_repositories.py backend/src/us_stock_quant/api/errors.py backend/src/us_stock_quant/api/schemas.py frontend/src/api/contracts.ts frontend/src/api/client.ts backend/tests/application/test_capital_reference.py backend/tests/application/test_strategy_promotion.py backend/tests/api/test_research_promotion_endpoints.py frontend/src/api/client.test.ts
git commit -m "feat: enforce hard shadow activation evidence"
```

### Task 6: Active-Factor Contributions in the Single Decision Snapshot

**Files:**
- Modify: `backend/src/us_stock_quant/domain/screening.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/application/personal_accounts.py`
- Modify: `backend/src/us_stock_quant/infrastructure/today_decision_schema_v0016.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Test: `backend/tests/domain/test_screening.py`
- Test: `backend/tests/application/test_today_decision.py`
- Test: `backend/tests/application/test_personal_accounts.py`
- Test: `frontend/src/api/client.test.ts`

**Interfaces:**
- Produces `FactorContribution { factor_version_id, family, standardized_value, weight, direction, contribution, state }` on each screening and decision action.
- Missing active factors remain missing and never cause weight redistribution.

- [ ] **Step 1: Write failing screening tests**

```python
def test_versioned_screening_exposes_only_active_factor_contributions() -> None:
    result = run_screening(frame(), resolved_strategy("active", factors=("momentum-v1", "risk-v1")))
    row = result.rows[0]
    assert [item.factor_version_id for item in row.factor_contributions] == [
        "momentum-v1", "risk-v1"
    ]
    assert sum(item.contribution for item in row.factor_contributions) == pytest.approx(
        row.total_score
    )
```

- [ ] **Step 2: Run focused tests and verify the missing field failure**

Run: `backend/.venv/bin/pytest -q backend/tests/domain/test_screening.py -k contribution`

Expected: FAIL because `ScreeningRow` has no `factor_contributions`.

- [ ] **Step 3: Add deterministic contribution calculation**

Use the exact normalized factor columns already produced by `score_strategy`. Each contribution records the value before summation and the fixed strategy link weight/direction. If any required factor is null and fixed coverage falls below 70%, keep the existing `low_factor_coverage` exclusion; never renormalize remaining weights.

- [ ] **Step 4: Persist the contribution list in the existing Decision Snapshot**

Today, company detail, news, and AI research continue to reference the same `decision_id`. No consumer may recompute an action or contribution independently.

- [ ] **Step 5: Run domain, application, migration-parity, and decoder tests**

Run: `backend/.venv/bin/pytest -q backend/tests/domain/test_screening.py backend/tests/application/test_today_decision.py backend/tests/application/test_personal_accounts.py backend/tests/infrastructure/test_unified_company_decision_migration.py`

Run: `cd frontend && npm test -- --run src/api/client.test.ts`

Expected: PASS.

- [ ] **Step 6: Commit Task 6**

```bash
git add backend/src/us_stock_quant/domain/screening.py backend/src/us_stock_quant/application/services.py backend/src/us_stock_quant/application/personal_accounts.py backend/src/us_stock_quant/infrastructure/today_decision_schema_v0016.py backend/src/us_stock_quant/api/schemas.py frontend/src/api/contracts.ts frontend/src/api/client.ts backend/tests/domain/test_screening.py backend/tests/application/test_today_decision.py backend/tests/application/test_personal_accounts.py backend/tests/infrastructure/test_unified_company_decision_migration.py frontend/src/api/client.test.ts
git commit -m "feat: bind active factor contributions to decisions"
```

### Task 7: Risk Exit, 2% Planned-Loss Sizing, Quarter Kelly, and Daily Halt

**Files:**
- Create: `backend/src/us_stock_quant/domain/decision_risk.py`
- Modify: `backend/src/us_stock_quant/domain/execution_profile.py`
- Modify: `backend/src/us_stock_quant/domain/execution_sizing.py`
- Modify: `backend/src/us_stock_quant/application/capital_reference.py`
- Modify: `backend/src/us_stock_quant/application/personal_accounts.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Create: `backend/alembic/versions/20260902_0029_decision_risk_policy.py`
- Modify: `backend/src/us_stock_quant/infrastructure/schema_revision.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/features/portfolio/AccountLedgerPanel.tsx`
- Modify: `frontend/src/features/today/TodayPage.tsx`
- Test: `backend/tests/domain/test_decision_risk.py`
- Test: `backend/tests/domain/test_execution_sizing.py`
- Test: `backend/tests/application/test_personal_accounts.py`
- Test: `frontend/src/features/portfolio/AccountLedgerPanel.test.tsx`
- Test: `frontend/src/features/today/TodayPage.test.tsx`

**Interfaces:**
- Extends `ExecutionProfile` with `single_trade_risk_ratio` default `0.02` and `daily_loss_halt_ratio` default `0.05`; both are positive, the former cannot exceed `0.02`, the latter cannot exceed `0.05`.
- Extends `SizingRequest` with `risk_exits`, `kelly_caps`, `opening_equity`, and `current_equity`.
- Extends `ManualOrder` with `risk_exit`, `planned_max_loss`, `risk_budget`, and `kelly_cap`.

- [ ] **Step 1: Write failing property and example tests**

```python
def test_buy_quantity_never_exceeds_two_percent_planned_loss() -> None:
    result = size_manual_actions(request(
        equity="100000", price="100", risk_exit="90", target_weight="0.50"
    ))
    order = result.orders[0]
    assert order.quantity == Decimal("200")
    assert order.planned_max_loss == Decimal("2000")


def test_daily_five_percent_halt_blocks_buys_but_keeps_manual_sell_advice() -> None:
    result = size_manual_actions(request(
        opening_equity="100000", current_equity="94999", buy_and_sell=True
    ))
    assert all(order.side == "sell" for order in result.orders)
    assert "daily_risk_halt" in result.reason_codes
```

- [ ] **Step 2: Run risk/sizing tests and verify current oversizing**

Run: `backend/.venv/bin/pytest -q backend/tests/domain/test_decision_risk.py backend/tests/domain/test_execution_sizing.py`

Expected: FAIL because risk exits, Kelly caps, and daily halt are not part of sizing.

- [ ] **Step 3: Implement deterministic risk policy**

```python
risk_per_share = reference_price - risk_exit
shares_by_risk = floor_to_increment(
    equity * profile.single_trade_risk_ratio / risk_per_share,
    profile.quantity_increment,
)
shares_by_kelly = floor_to_increment(
    equity * min(target_weight, kelly_cap) / reference_price,
    profile.quantity_increment,
)
quantity = min(shares_by_target, shares_by_risk, shares_by_kelly, shares_by_cash)
```

Risk exits come from point-in-time 14-session ATR: `entry - max(2 * ATR14, entry * 0.03)`. If complete OHLC history is unavailable, `risk_exit=None` and no exact buy quantity is emitted. The exit is decision evidence, not an automatic stop order.

- [ ] **Step 4: Derive quarter Kelly only after full capital readiness**

Use the frozen holdout returns plus true future shadow returns. Compute `raw = max(0, mean / variance)` on aligned net daily returns, then `kelly_cap = min(1, raw / 4)`. Fewer than the fixed shadow observations, non-positive variance, non-finite inputs, or incomplete capital evidence yield `None`; Kelly only shrinks a position.

- [ ] **Step 5: Persist configurable profile fields and calculate start-of-day halt**

The first checksum-valid `AccountDailySnapshotORM` for the current XNYS session is the opening equity authority. If it is absent, the daily halt state is `unavailable` and exact buys are withheld. The user must explicitly release a prior halt on a later session; no same-session silent reset is allowed.

- [ ] **Step 6: Show the evidence in Portfolio and Today UI**

For every actionable row show quantity, notional, entry reference, risk exit, planned maximum loss, 2% budget, Kelly cap/availability, and validity. When halted, show the opening/current equity comparison and hide all buy/add executable quantities.

- [ ] **Step 7: Run backend and frontend tests**

Run: `backend/.venv/bin/pytest -q backend/tests/domain/test_decision_risk.py backend/tests/domain/test_execution_sizing.py backend/tests/application/test_capital_reference.py backend/tests/application/test_personal_accounts.py backend/tests/infrastructure/test_personal_account_schema.py`

Run: `cd frontend && npm test -- --run src/features/portfolio/AccountLedgerPanel.test.tsx src/features/today/TodayPage.test.tsx src/api/client.test.ts`

Expected: PASS.

- [ ] **Step 8: Commit Task 7**

```bash
git add backend/src/us_stock_quant/domain/decision_risk.py backend/src/us_stock_quant/domain/execution_profile.py backend/src/us_stock_quant/domain/execution_sizing.py backend/src/us_stock_quant/application/capital_reference.py backend/src/us_stock_quant/application/personal_accounts.py backend/src/us_stock_quant/infrastructure/orm.py backend/alembic/versions/20260902_0029_decision_risk_policy.py backend/src/us_stock_quant/infrastructure/schema_revision.py backend/src/us_stock_quant/api/schemas.py frontend/src/api/contracts.ts frontend/src/features/portfolio/AccountLedgerPanel.tsx frontend/src/features/today/TodayPage.tsx backend/tests/domain/test_decision_risk.py backend/tests/domain/test_execution_sizing.py backend/tests/application/test_personal_accounts.py frontend/src/features/portfolio/AccountLedgerPanel.test.tsx frontend/src/features/today/TodayPage.test.tsx
git commit -m "feat: add deterministic decision risk sizing"
```

### Task 8: Factor Library, Detail Page, and Honest Progress UI

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/features/research/FactorLibrary.tsx`
- Create: `frontend/src/features/research/FactorEvidenceChart.tsx`
- Modify: `frontend/src/features/research/AgentResearchView.tsx`
- Modify: `frontend/src/features/research/BacktestLab.tsx`
- Modify: `frontend/src/styles/research.css`
- Test: `frontend/src/features/research/FactorLibrary.test.tsx`
- Create: `frontend/src/features/research/FactorEvidenceChart.test.tsx`
- Modify: `frontend/src/features/research/AgentResearchView.test.tsx`
- Modify: `frontend/src/features/research/BacktestLab.test.tsx`

**Interfaces:**
- Consumes Task 4 factor evidence and Task 3 lifecycle snapshots.
- Produces library filters: `active`, `qualified_not_active`, `validating`, `inconclusive`, `rejected`.
- Displays one factor page structure for both passing and failed factors.

- [ ] **Step 1: Write failing UI tests for rejected factors and dual-benchmark evidence**

```tsx
it("shows the first hard failure and all comparison series", async () => {
  renderLibrary({ lifecycle_state: "rejected", first_hard_failure: "cost_rejected" });
  expect(await screen.findByText("成本后失效")).toBeInTheDocument();
  expect(screen.getByText("候选净值")).toBeInTheDocument();
  expect(screen.getByText("SPY")).toBeInTheDocument();
  expect(screen.getByText("同期可投资股票池等权")).toBeInTheDocument();
});
```

- [ ] **Step 2: Run focused frontend tests and verify missing evidence UI**

Run: `cd frontend && npm test -- --run src/features/research/FactorLibrary.test.tsx src/features/research/FactorEvidenceChart.test.tsx`

Expected: FAIL because lifecycle/equity evidence is not rendered.

- [ ] **Step 3: Implement factor registry filters and detail sections**

Render verdict, gross/net/SPY/equal-weight curves, development/walk-forward/holdout/shadow boundaries, metrics, IC/Rank IC/ICIR/quintiles/decay, DSR/PBO/trial count, parameter stability, regime evidence, correlation/ablation, and immutable lineage. Never convert `null` to zero.

- [ ] **Step 4: Replace percentage-only task progress**

Show actual lifecycle stages, current factor, latest heartbeat, completed/max rounds, model calls/estimated cost when available, wait reason, retryability, and fixed recovery action. A stale heartbeat is shown as `stalled`; it never remains an unexplained `10%`.

- [ ] **Step 5: Update Backtest Lab and activation UI**

Automatically selected challenger evidence must appear without a manual backtest click. Activation remains disabled until `paper_ready`, and the UI explains the exact shadow observations/sessions still required.

- [ ] **Step 6: Run research UI and API decoder tests**

Run: `cd frontend && npm test -- --run src/features/research/FactorLibrary.test.tsx src/features/research/FactorEvidenceChart.test.tsx src/features/research/AgentResearchView.test.tsx src/features/research/BacktestLab.test.tsx src/features/research/StrategyVersions.test.tsx src/api/client.test.ts`

Expected: PASS.

- [ ] **Step 7: Commit Task 8**

```bash
git add frontend/src/api/contracts.ts frontend/src/api/client.ts frontend/src/features/research/FactorLibrary.tsx frontend/src/features/research/FactorEvidenceChart.tsx frontend/src/features/research/AgentResearchView.tsx frontend/src/features/research/BacktestLab.tsx frontend/src/styles/research.css frontend/src/features/research/FactorLibrary.test.tsx frontend/src/features/research/FactorEvidenceChart.test.tsx frontend/src/features/research/AgentResearchView.test.tsx frontend/src/features/research/BacktestLab.test.tsx
git commit -m "feat: show complete factor lifecycle evidence"
```

### Task 9: Mature Analytics Numerical Oracles

**Files:**
- Modify: `backend/pyproject.toml`
- Create: `backend/src/us_stock_quant/infrastructure/analytics_oracle.py`
- Create: `backend/tests/infrastructure/test_analytics_oracle.py`
- Modify: `.github/workflows/ci.yml`
- Modify: `scripts/build-macos-desktop.sh`

**Interfaces:**
- Adds a CI-only `validation` extra pinned to `quantstats==0.0.81` and `skfolio==1.0.0`.
  QuantStats 0.0.78 was replaced because it is not published on PyPI and its upstream
  release has a confirmed circular-import defect fixed by 0.0.81.
- Produces deterministic parity reports; it does not silently switch the packaged formal runtime.
- Qlib and exchange-calendars continue to use the project's existing adapters and Python 3.12 environment.

- [ ] **Step 1: Write failing parity tests**

```python
def test_quantstats_and_northstar_metrics_match_fixed_returns() -> None:
    report = compare_quantstats(pd.Series([0.01, -0.02, 0.03, 0.0]))
    assert report.sharpe_difference <= 1e-10
    assert report.drawdown_difference <= 1e-10


def test_skfolio_cross_validation_uses_purged_time_order() -> None:
    report = compare_skfolio_portfolio(FIXED_RETURNS, FIXED_WEIGHTS)
    assert report.maximum_weight_difference <= 1e-8
    assert report.time_order_preserved is True
```

- [ ] **Step 2: Install the validation extra and run tests**

Run: `backend/.venv/bin/pip install -e 'backend[validation]'`

Run: `backend/.venv/bin/pytest -q backend/tests/infrastructure/test_analytics_oracle.py`

Expected before implementation: FAIL with missing `analytics_oracle`.

- [ ] **Step 3: Implement isolated adapters**

Import third-party packages only inside oracle functions. Inputs are local pandas objects; outbound network calls, plotting, downloads, and monkey-patching pandas are forbidden. Serialize library versions and numerical differences into the CI report.

- [ ] **Step 4: Keep the desktop package gate explicit**

`scripts/build-macos-desktop.sh` must not bundle the validation extra until a separate arm64 package-size/startup test explicitly enables it. The product continues to use the already-tested Northstar deterministic runtime while CI catches numerical drift against mature libraries.

- [ ] **Step 5: Run parity and license/dependency checks**

Run: `backend/.venv/bin/pytest -q backend/tests/infrastructure/test_analytics_oracle.py backend/tests/infrastructure/test_qlib_adapter.py backend/tests/domain/test_factor_judge.py`

Expected: PASS with pinned versions recorded.

- [ ] **Step 6: Commit Task 9**

```bash
git add backend/pyproject.toml backend/src/us_stock_quant/infrastructure/analytics_oracle.py backend/tests/infrastructure/test_analytics_oracle.py .github/workflows/ci.yml scripts/build-macos-desktop.sh
git commit -m "test: add mature quant analytics parity oracles"
```

### Task 10: End-to-End, CI, Real Providers, and Apple Silicon Acceptance

**Files:**
- Create: `backend/tests/integration/test_automatic_factor_lifecycle.py`
- Modify: `backend/tests/integration/test_factor_promotion_workflow.py`
- Modify: `.github/workflows/ci.yml`
- Create: `.github/workflows/factor-lifecycle-nightly.yml`
- Modify: `.github/workflows/macos-desktop.yml`
- Create: `scripts/verify-factor-lifecycle.py`
- Modify: `scripts/desktop-acceptance.sh`
- Modify: `docs/operations.md`
- Modify: `docs/desktop-acceptance.md`

**Interfaces:**
- Produces a machine-readable acceptance report with data receipts, run/factor/evaluation/strategy/backtest/trial/lifecycle IDs, dual benchmarks, negative-control gate, active-strategy checksum before/after, decision ID, and package checksum.

- [ ] **Step 1: Write the failing offline E2E test**

```python
def test_phrase_to_rejected_or_shadow_candidate_is_complete_and_idempotent(tmp_path: Path) -> None:
    first = run_fixed_lifecycle(tmp_path, hypothesis="12-1 momentum with quality confirmation")
    second = resume_same_lifecycle(tmp_path, first.run_id)
    assert first.job_id == second.job_id
    assert first.backtest_trial_id == second.backtest_trial_id
    assert first.scenarios == FIXED_SCENARIOS
    assert first.benchmarks == ("SPY", "investable_equal_weight")
    assert first.active_strategy_checksum_before == first.active_strategy_checksum_after
```

- [ ] **Step 2: Run the E2E test and verify missing closed-loop evidence**

Run: `backend/.venv/bin/pytest -q backend/tests/integration/test_automatic_factor_lifecycle.py`

Expected before final integration: FAIL at the first missing lifecycle/benchmark/risk assertion.

- [ ] **Step 3: Add negative controls**

The fixture set includes random noise, explicit future-return leakage, a parameter cliff, and a high-turnover factor. Each must be rejected by the corresponding fixed gate; CI does not require any real candidate to be profitable.

- [ ] **Step 4: Add CI tiers**

PR CI runs offline backend/frontend/Rust, migrations, numerical fixtures, and E2E contracts. Nightly runs real providers with existing Actions Secrets and classifies authentication, entitlement, rate limit, provider outage, stale data, and product defects separately. Release CI builds and verifies the clean arm64 DMG.

- [ ] **Step 5: Run local CI-equivalent verification**

Run: `backend/.venv/bin/ruff check backend/src backend/tests`

Run: `backend/.venv/bin/pytest -q backend/tests`

Run: `cd frontend && npm test -- --run && npm run build`

Run: `cd frontend/src-tauri && cargo test && cargo check`

Run: `git diff --check`

Expected: all commands exit 0.

- [ ] **Step 6: Run authorized real and packaged acceptance**

Run: `backend/.venv/bin/python scripts/verify-factor-lifecycle.py --mode live --hypothesis "12-1 momentum with quality confirmation" --max-rounds 3 --output /private/tmp/northstar-factor-lifecycle.json`

Run: `cd frontend && npm run desktop:build:preview`

Run: `scripts/desktop-acceptance.sh dist/Northstar-0.2.0-arm64.dmg`

Expected: the real report truthfully records `qualified_not_active`, `rejected`, or `inconclusive`; it must include no Demo fallback. The DMG installs, starts Core, reads the same evidence, and exposes no broker/order endpoint.

- [ ] **Step 7: Commit Task 10**

```bash
git add backend/tests/integration/test_automatic_factor_lifecycle.py backend/tests/integration/test_factor_promotion_workflow.py .github/workflows/ci.yml .github/workflows/factor-lifecycle-nightly.yml .github/workflows/macos-desktop.yml scripts/verify-factor-lifecycle.py scripts/desktop-acceptance.sh docs/operations.md docs/desktop-acceptance.md
git commit -m "test: verify the automatic factor lifecycle end to end"
```

## Final Completion Gate

- [ ] Every Task 1–10 commit exists and `git show --stat` matches its intended scope.
- [ ] Full backend, frontend, Rust, migration, `git diff --check`, and secret scans pass.
- [ ] The automatic `qualified -> immutable challenger -> fixed five-scenario backtest` path has database, API, and UI evidence.
- [ ] A negative-control factor is rejected and remains in the immutable failed library.
- [ ] The active strategy checksum is unchanged until hard shadow evidence and explicit user activation.
- [ ] Today decisions use active factors only and expose contributions from the same Decision Snapshot.
- [ ] Exact buy quantities obey risk exit, 2% planned loss, quarter-Kelly shrinkage, cash, concentration, liquidity, and the daily halt.
- [ ] Real provider acceptance reports actual source limitations rather than Demo or fabricated values.
- [ ] A clean Apple Silicon DMG passes installation and packaged-Core acceptance.
- [ ] Only after every applicable item is evidenced may the work be described as complete.
