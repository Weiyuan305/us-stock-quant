# Unified Company Decision Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Today a multi-company action dashboard and make each stock page show one authoritative, portfolio-bound company decision whose action, shares, dollars, weights, and evidence identity are identical everywhere.

**Architecture:** Keep `TodayDecisionService` as the only action generator, add a versioned v2 persisted Today decision bound to snapshot, active strategy, portfolio contents, cash, and capital-readiness evidence, then build a read-only `CompanyDecisionService` over that record. Today and stock detail consume strict DTOs from the same immutable record; news, AI, factors, and research evidence remain explanatory and can never rewrite the official action.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, SQLite, Pydantic 2, React 19, TypeScript 7, Vitest, Testing Library, Playwright.

## Global Constraints

- Public behavior defaults to `live`; no endpoint or component may fall back to demo data.
- No broker client, order object, order submission, or automatic trading path may be added.
- Only the formal strategy plus real portfolio, cash, and hard risk rules can set action, shares, dollars, and target weight.
- AI and news are explanatory evidence only; conflicting evidence is shown but does not mutate the persisted official decision.
- Today and stock detail must render the same persisted `decision_id` and exact official action fields.
- Missing required evidence remains null or downgrades the official action to `review`; it is never replaced with a neutral or fabricated value.
- Existing v1 Today decisions remain immutable and readable, but historical shares/dollars are never reconstructed.
- Preserve the existing Northstar tokens, typography, navigation, and responsive shell.
- Every production edit follows RED → GREEN TDD and ends with focused verification before commit.

---

## File Structure

- `backend/src/us_stock_quant/infrastructure/today_decision_schema_v0016.py`: frozen SQLite v0016 schema/trigger audit for versioned Today decisions.
- `backend/alembic/versions/20260821_0016_unified_company_decisions.py`: exact v0015→v0016 rebuild and semantic downgrade.
- `backend/src/us_stock_quant/infrastructure/orm.py`: v2 Today decision columns and constraints.
- `backend/src/us_stock_quant/infrastructure/research_repositories.py`: strict v1/v2 record validation and historical/current queries.
- `backend/src/us_stock_quant/application/services.py`: portfolio checksum, capital gate, deterministic action partition/sort, and v2 publication.
- `backend/src/us_stock_quant/application/company_decisions.py`: one read model for persisted official action plus bounded supporting evidence.
- `backend/src/us_stock_quant/application/container.py`: production wiring for capital evidence and company decision reads.
- `backend/src/us_stock_quant/api/schemas.py`: strict Today and company decision DTOs.
- `backend/src/us_stock_quant/api/routes/today.py`, `backend/src/us_stock_quant/api/routes/stocks.py`: exact current/historical company endpoints.
- `frontend/src/api/contracts.ts`, `frontend/src/api/client.ts`: strict TypeScript contracts and recursive decoders.
- `frontend/src/features/today/TodayPage.tsx`: multi-company action-first dashboard and collapsed holds.
- `frontend/src/features/stocks/StockDetailPage.tsx`: unified company decision page.
- `frontend/src/styles/market.css`: existing-token layout for Today and stock detail at desktop/mobile widths.

---

### Task 1: Persist versioned portfolio-bound Today decisions

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/today_decision_schema_v0016.py`
- Create: `backend/alembic/versions/20260821_0016_unified_company_decisions.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Test: `backend/tests/infrastructure/test_unified_company_decision_migration.py`
- Test: `backend/tests/infrastructure/test_database.py`
- Test: `backend/tests/infrastructure/test_immutability.py`

**Interfaces:**
- Consumes: existing `today_decisions`, `portfolios`, `data_snapshots`, `strategy_versions`, and `capital_readiness_assessments` tables.
- Produces: v0016 `today_decisions` columns `schema_version`, `portfolio_id`, `portfolio_checksum`, and `capital_evidence_checksum`; `assert_today_decision_schema_v0016(connection, require_triggers: bool) -> str`.

- [ ] **Step 1: Write migration RED tests**

```python
def test_v0016_preserves_v1_and_accepts_distinct_v2_portfolios(alembic_database):
    upgrade_to("20260820_0015")
    seed_v1_today_decision()
    upgrade_to("head")
    assert read_v1_columns() == {
        "schema_version": 1,
        "portfolio_id": None,
        "portfolio_checksum": None,
        "capital_evidence_checksum": None,
    }
    insert_v2("portfolio-a", "a" * 64)
    insert_v2("portfolio-b", "b" * 64)
    assert count_v2() == 2

def test_v0016_rejects_partial_identity_and_mutation(connection):
    with pytest.raises(IntegrityError):
        insert_v2(portfolio_id=None, portfolio_checksum="a" * 64)
    with pytest.raises(IntegrityError):
        connection.exec_driver_sql("UPDATE today_decisions SET session='2026-08-22'")
```

- [ ] **Step 2: Run the migration tests and verify RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_unified_company_decision_migration.py backend/tests/infrastructure/test_database.py backend/tests/infrastructure/test_immutability.py -q`

Expected: collection or assertions fail because revision `20260821_0016`, v2 columns, and schema audit do not exist.

- [ ] **Step 3: Implement frozen schema and migration**

Define the v2 invariant exactly:

```python
CheckConstraint(
    "(schema_version = 1 AND portfolio_id IS NULL AND portfolio_checksum IS NULL "
    "AND capital_evidence_checksum IS NULL) OR "
    "(schema_version = 2 AND portfolio_id IS NOT NULL "
    "AND length(portfolio_checksum) = 64 "
    "AND length(capital_evidence_checksum) = 64)",
    name="ck_today_decision_version_identity",
)
Index(
    "uq_today_decision_v2_identity",
    "snapshot_id",
    "strategy_version_id",
    "portfolio_id",
    "portfolio_checksum",
    "capital_evidence_checksum",
    unique=True,
    sqlite_where=text("schema_version = 2"),
)
```

The migration rebuilds SQLite `today_decisions`, copies every old row with `schema_version=1`, recreates indexes/FKs/checks/triggers, runs `PRAGMA foreign_key_check`, and provides a downgrade that rejects v2 rows instead of discarding them.

- [ ] **Step 4: Run migration/database/immutability GREEN**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_unified_company_decision_migration.py backend/tests/infrastructure/test_database.py backend/tests/infrastructure/test_immutability.py -q`

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 1**

```bash
git add backend/src/us_stock_quant/infrastructure/today_decision_schema_v0016.py backend/alembic/versions/20260821_0016_unified_company_decisions.py backend/src/us_stock_quant/infrastructure/orm.py backend/src/us_stock_quant/infrastructure/database.py backend/tests/infrastructure/test_unified_company_decision_migration.py backend/tests/infrastructure/test_database.py backend/tests/infrastructure/test_immutability.py
git commit -m "feat: version personalized today decisions"
```

### Task 2: Validate and query exact v1/v2 decision records

**Files:**
- Modify: `backend/src/us_stock_quant/infrastructure/research_repositories.py`
- Test: `backend/tests/infrastructure/test_research_repositories.py`

**Interfaces:**
- Consumes: v0016 ORM.
- Produces: `TodayDecisionRecord` discriminated validation; `TodayDecisionRepository.latest_v2(portfolio_id: str | None = None)`; `TodayDecisionRepository.list_for_ticker(ticker: str, limit: int)`.

- [ ] **Step 1: Write repository RED tests**

```python
def test_v2_today_decision_round_trips_full_action(database):
    record = personalized_decision(action="reduce", target_shares=12.0, dollar_delta=-900.0)
    with ResearchUnitOfWork(database) as unit:
        unit.today_decisions.add(record)
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        assert unit.today_decisions.get(record.id) == record

def test_v2_rejects_unknown_keys_secrets_and_noncanonical_checksum():
    with pytest.raises(ValueError):
        personalized_decision(extra={"raw_payload": {"api_key": "secret"}})

def test_ticker_history_returns_v2_and_safe_v1_without_fabricating_amounts(database):
    assert [item.id for item in repository.list_for_ticker("AAPL", limit=5)] == ["v2", "v1"]
```

- [ ] **Step 2: Verify repository RED**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_research_repositories.py -k 'today_decision or company_decision' -q`

Expected: fails because v2 exact schema and ticker queries are missing.

- [ ] **Step 3: Implement discriminated records and canonical queries**

Use one frozen dataclass whose `schema_version` selects exact allowed keys. v1 retains the existing action schema. v2 requires exact `portfolio_summary`, `rebalance`, `actions`, and `manual_execution=True`; all strings are bounded safe text, finite numeric values are bounded, nullable execution fields remain null for `review`, and `increase` remains distinct from `initiate`.

```python
def list_for_ticker(self, ticker: str, *, limit: int) -> tuple[TodayDecisionRecord, ...]:
    normalized = _ticker(ticker)
    rows = self.session.scalars(
        select(TodayDecisionORM)
        .where(
            text(
                "EXISTS (SELECT 1 FROM json_each(today_decisions.decision_json, '$.actions') "
                "WHERE json_extract(json_each.value, '$.ticker') = :ticker)"
            ).bindparams(ticker=normalized)
        )
        .order_by(TodayDecisionORM.created_at.desc(), TodayDecisionORM.id.desc())
        .limit(_limit(limit))
    ).all()
    return tuple(_decision_from_row(row) for row in rows)
```

- [ ] **Step 4: Verify repository GREEN and migration regression**

Run: `backend/.venv/bin/pytest backend/tests/infrastructure/test_research_repositories.py -k 'today_decision or company_decision' -q && backend/.venv/bin/pytest backend/tests/infrastructure/test_unified_company_decision_migration.py -q`

Expected: all selected tests pass.

- [ ] **Step 5: Commit Task 2**

```bash
git add backend/src/us_stock_quant/infrastructure/research_repositories.py backend/tests/infrastructure/test_research_repositories.py
git commit -m "feat: validate company decision records"
```

### Task 3: Publish the one official personalized decision

**Files:**
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/live_publication.py`
- Test: `backend/tests/application/test_today_decision.py`
- Test: `backend/tests/integration/test_factor_promotion_workflow.py`

**Interfaces:**
- Consumes: `CapitalReferenceService.latest(strategy_version_id)`, immutable portfolio rows, v2 repository.
- Produces: `TodayDecisionService.get()` with `decision_id`, `portfolio_checksum`, `capital_evidence`, ordered `actions`, and separate `holds`; `build_decision_record` remains v1-compatible for atomic live publication.

- [ ] **Step 1: Write Today publication RED tests**

```python
def test_today_persists_same_full_action_it_returns(tmp_path):
    result = today.get(DataMode.LIVE)
    stored = today.historical(result["decision_id"])
    assert stored["decision"]["actions"] == result["actions"] + result["holds"]

def test_new_cash_or_portfolio_creates_new_decision_same_snapshot():
    first = today.get()
    import_portfolio(cash_balance_usd="1000.00")
    second = today.get()
    assert second["decision_id"] != first["decision_id"]

def test_capital_not_ready_downgrades_trade_to_review_without_amounts():
    result = today_with_capital(ready=False).get()
    action = result["actions"][0]
    assert action["action"] == "review"
    assert action["target_shares"] is None
    assert action["dollar_delta"] is None
```

- [ ] **Step 2: Verify Today RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_today_decision.py backend/tests/integration/test_factor_promotion_workflow.py -q`

Expected: new tests fail because current records omit portfolio/capital/full actions and return holds inline.

- [ ] **Step 3: Implement deterministic portfolio/capital publication**

Add canonical portfolio hashing and action partitioning:

```python
ACTION_PRIORITY = {"exit": 0, "reduce": 1, "review": 2, "increase": 3, "initiate": 4}

def _portfolio_checksum(portfolio: Mapping[str, object]) -> str:
    positions = sorted(portfolio["positions"], key=lambda item: item["ticker"])
    return canonical_checksum({
        "id": portfolio["id"],
        "mode": portfolio["mode"],
        "cash_balance_usd": portfolio["cash_balance_usd"],
        "positions": positions,
    })

def _action_sort_key(action: Mapping[str, object]) -> tuple[object, ...]:
    return (
        ACTION_PRIORITY[str(action["action"])],
        -abs(float(action["dollar_delta"] or 0.0)),
        -float(action["risk_share"] or 0.0),
        str(action["ticker"]),
    )
```

Keep live publication’s v1 strategy/snapshot anchor intact. Build v2 only for a real portfolio. Before commit, re-read active snapshot, active strategy, current default portfolio ID, and portfolio checksum; retry once on change.

- [ ] **Step 4: Verify Today GREEN**

Run: `backend/.venv/bin/pytest backend/tests/application/test_today_decision.py backend/tests/integration/test_factor_promotion_workflow.py -q`

Expected: all tests pass, including legacy publication tests.

- [ ] **Step 5: Commit Task 3**

```bash
git add backend/src/us_stock_quant/application/services.py backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/application/live_publication.py backend/tests/application/test_today_decision.py backend/tests/integration/test_factor_promotion_workflow.py
git commit -m "feat: publish authoritative company actions"
```

### Task 4: Build the unified company decision read model and API

**Files:**
- Create: `backend/src/us_stock_quant/application/company_decisions.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/routes/today.py`
- Modify: `backend/src/us_stock_quant/api/routes/stocks.py`
- Test: `backend/tests/application/test_company_decisions.py`
- Test: `backend/tests/api/test_company_decision_endpoints.py`

**Interfaces:**
- Consumes: v2 decision repository, `StockService`, `NewsService`, AI run/result store, `CapitalReferenceService`.
- Produces: `CompanyDecisionService.read(decision_id: str, ticker: str)`; `CompanyDecisionService.current(ticker: str)`; strict `CompanyDecisionRead` DTO.

- [ ] **Step 1: Write service/API RED tests**

```python
def test_company_read_uses_exact_persisted_action_not_recomputed_current_values(company_service):
    detail = company_service.read("today-old", "AAPL")
    assert detail["authority"]["decision_id"] == "today-old"
    assert detail["official_decision"]["target_shares"] == 12.0

def test_ai_conflict_is_labeled_and_never_overrides_official_action(company_service):
    detail = company_service.read("today-reduce", "AAPL")
    assert detail["official_decision"]["action"] == "reduce"
    assert detail["ai_research_evidence"]["agreement"] == "conflict"

def test_historical_route_never_switches_to_current_decision(client):
    response = client.get("/api/v1/today/decisions/today-old/companies/AAPL")
    assert response.json()["authority"]["decision_id"] == "today-old"
```

- [ ] **Step 2: Verify company read RED**

Run: `backend/.venv/bin/pytest backend/tests/application/test_company_decisions.py backend/tests/api/test_company_decision_endpoints.py -q`

Expected: collection fails because the service, routes, and DTO do not exist.

- [ ] **Step 3: Implement one bounded aggregate**

Return exact top-level keys:

```python
return {
    "authority": authority,
    "company": company,
    "official_decision": official_action,
    "portfolio_impact": portfolio_impact,
    "price_and_factors": price_and_factors,
    "strategy_evidence": strategy_evidence,
    "news_evidence": news_evidence,
    "ai_research_evidence": ai_evidence,
    "history": history,
    "data_health": data_health,
}
```

Supporting evidence must be no later than `record.session`/`record.created_at`. AI history is filtered by ticker and successful result date. News returns bounded summaries and source-health state, never full article bodies. The strict Pydantic response forbids extras recursively and strips all raw errors/details.

- [ ] **Step 4: Verify service/API GREEN and OpenAPI**

Run: `backend/.venv/bin/pytest backend/tests/application/test_company_decisions.py backend/tests/api/test_company_decision_endpoints.py backend/tests/api/test_endpoints.py -q`

Expected: all selected tests pass and OpenAPI contains both company decision paths.

- [ ] **Step 5: Commit Task 4**

```bash
git add backend/src/us_stock_quant/application/company_decisions.py backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/api/schemas.py backend/src/us_stock_quant/api/routes/today.py backend/src/us_stock_quant/api/routes/stocks.py backend/tests/application/test_company_decisions.py backend/tests/api/test_company_decision_endpoints.py backend/tests/api/test_endpoints.py
git commit -m "feat: expose unified company decisions"
```

### Task 5: Add strict frontend contracts and decoders

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Test: `frontend/src/api/client.test.ts`

**Interfaces:**
- Consumes: Task 4 JSON.
- Produces: `CompanyDecision`, `CompanyDecisionAuthority`, `OfficialCompanyDecision`; `ApiClient.companyDecision(ticker, decisionId?, signal)`.

- [ ] **Step 1: Write decoder RED tests**

```typescript
it("requests the exact historical decision when decisionId is present", async () => {
  await client.companyDecision("AAPL", "today-old");
  expect(path).toBe("/api/v1/today/decisions/today-old/companies/AAPL");
});

it.each(["raw_payload", "api_key", "unexpected"])("rejects unsafe company field %s", async (key) => {
  await expect(clientWith({ ...validCompanyDecision, [key]: {} }).companyDecision("AAPL"))
    .rejects.toMatchObject({ code: "invalid_response" });
});
```

- [ ] **Step 2: Verify decoder RED**

Run: `cd frontend && npm test -- --run src/api/client.test.ts`

Expected: fails because contracts/decoder/method do not exist.

- [ ] **Step 3: Implement exact recursive decoder**

```typescript
async companyDecision(ticker: string, decisionId?: string, signal?: AbortSignal) {
  const path = decisionId
    ? `/api/v1/today/decisions/${encodeURIComponent(decisionId)}/companies/${encodeURIComponent(ticker)}`
    : this.modePath(`/api/v1/stocks/${encodeURIComponent(ticker)}/decision`);
  return decodeCompanyDecision(await this.request<unknown>(path, { signal }));
}
```

Every nested object calls `requiredExactObject`; all enums, finite numbers, bounded arrays, nullable values, ISO dates, and 64-character checksums are validated.

- [ ] **Step 4: Verify decoder GREEN and typecheck**

Run: `cd frontend && npm test -- --run src/api/client.test.ts && npm run typecheck`

Expected: tests and typecheck pass.

- [ ] **Step 5: Commit Task 5**

```bash
git add frontend/src/api/contracts.ts frontend/src/api/client.ts frontend/src/api/client.test.ts
git commit -m "feat: decode company decision evidence"
```

### Task 6: Make Today action-first and link every company to the exact decision

**Files:**
- Modify: `frontend/src/features/today/TodayPage.tsx`
- Modify: `frontend/src/features/today/TodayPage.test.tsx`
- Modify: `frontend/src/styles/market.css`

**Interfaces:**
- Consumes: v2 `TodayDecision.actions`, `TodayDecision.holds`, and `decision_id`.
- Produces: action-first multi-company dashboard with exact historical links and collapsed holds.

- [ ] **Step 1: Write Today UI RED tests**

```typescript
it("shows action and review companies before market evidence", async () => {
  renderToday();
  const text = document.body.textContent ?? "";
  expect(text.indexOf("需要动作与复核")).toBeLessThan(text.indexOf("市场环境"));
});

it("links an action to the exact persisted decision and collapses holds", async () => {
  renderToday();
  expect(await screen.findByRole("link", { name: "查看 AAPL 完整决策" }))
    .toHaveAttribute("href", "/stocks/AAPL?decision=today-v2");
  expect(screen.queryByText("MSFT 无需调整")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "稳定持有（1）" }));
  expect(screen.getByText("MSFT 无需调整")).toBeInTheDocument();
});
```

- [ ] **Step 2: Verify Today UI RED**

Run: `cd frontend && npm test -- --run src/features/today/TodayPage.test.tsx`

Expected: fails because market appears first, holds are not partitioned, and action links are absent.

- [ ] **Step 3: Implement approved Today hierarchy**

Render sections in this exact order: authority/capital boundary, action companies, account summary, collapsed holds, market, candidates, live monitor, portfolio/research. Cash stays in account summary. The component preserves response order and never sorts/recalculates actions.

- [ ] **Step 4: Verify Today UI GREEN**

Run: `cd frontend && npm test -- --run src/features/today/TodayPage.test.tsx`

Expected: all Today tests pass without act warnings.

- [ ] **Step 5: Commit Task 6**

```bash
git add frontend/src/features/today/TodayPage.tsx frontend/src/features/today/TodayPage.test.tsx frontend/src/styles/market.css
git commit -m "feat: prioritize company actions on today"
```

### Task 7: Build the unified stock decision page

**Files:**
- Modify: `frontend/src/app/App.tsx`
- Modify: `frontend/src/app/App.test.tsx`
- Modify: `frontend/src/features/stocks/StockDetailPage.tsx`
- Modify: `frontend/src/features/stocks/StockDetailPage.test.tsx`
- Modify: `frontend/src/styles/market.css`

**Interfaces:**
- Consumes: `ApiClient.companyDecision(ticker, decisionId?)` and lazy chart bars.
- Produces: one decision-first company page that preserves exact historical query identity.

- [ ] **Step 1: Write stock page RED tests**

```typescript
it("renders one official action before all explanatory evidence", async () => {
  renderStock("AAPL", "today-old");
  expect(await screen.findByRole("heading", { name: "降低仓位" })).toBeInTheDocument();
  expect(screen.getByText("卖出 4 股")).toBeInTheDocument();
  expect(screen.getByText("AI 投研存在分歧")).toBeInTheDocument();
  expect(screen.getAllByText(/正式结论/)).toHaveLength(1);
});

it("passes the decision query through App without losing it", async () => {
  window.history.replaceState({}, "", "/stocks/AAPL?decision=today-old");
  renderApp();
  await waitFor(() => expect(client.companyDecision).toHaveBeenCalledWith(
    "AAPL", "today-old", expect.any(AbortSignal),
  ));
});
```

- [ ] **Step 2: Verify stock page RED**

Run: `cd frontend && npm test -- --run src/features/stocks/StockDetailPage.test.tsx src/app/App.test.tsx`

Expected: fails because the page still fetches stock/bars/factors separately and has no official decision.

- [ ] **Step 3: Implement decision-first company page**

`App` parses `decision` with `new URLSearchParams(window.location.search).get("decision")` and passes it to `StockDetailPage`. The page’s initial request is `companyDecision`; chart range changes lazily fetch bars only. Render authority, official action, conditions, portfolio impact, factors, strategy, news, AI, and five history items in the approved order. A null official decision shows “当前无个人动作” without synthetic shares/dollars.

- [ ] **Step 4: Verify stock page GREEN, full frontend, and build**

Run: `cd frontend && npm test -- --run src/features/stocks/StockDetailPage.test.tsx src/app/App.test.tsx && npm test -- --run && npm run typecheck && npm run build`

Expected: all frontend tests, typecheck, and production build pass.

- [ ] **Step 5: Commit Task 7**

```bash
git add frontend/src/app/App.tsx frontend/src/app/App.test.tsx frontend/src/features/stocks/StockDetailPage.tsx frontend/src/features/stocks/StockDetailPage.test.tsx frontend/src/styles/market.css
git commit -m "feat: unify company decision detail"
```

### Task 8: Verify the real workflow and repository safety

**Files:**
- Modify: `frontend/e2e/demo-workflow.spec.ts`
- Create: `backend/tests/integration/test_unified_company_decision_workflow.py`
- Modify: `docs/superpowers/specs/2026-08-21-unified-company-decision-design.md` only if implementation reveals a necessary, user-consistent clarification.

**Interfaces:**
- Consumes: complete backend/frontend feature.
- Produces: end-to-end proof that Today and detail use one immutable v2 record and never emit an order or demo fallback.

- [ ] **Step 1: Write integration/E2E RED tests**

```python
def test_real_portfolio_cash_today_and_company_detail_share_exact_action(container):
    imported = import_live_portfolio(container, cash_balance_usd="10000.00")
    today = container.today.get(DataMode.LIVE)
    action = today["actions"][0]
    company = container.company_decisions.read(today["decision_id"], action["ticker"])
    assert company["official_decision"] == action
    assert company["authority"]["portfolio_id"] == imported["id"]
```

```typescript
test("@desktop Today opens the exact company decision and mobile has no overflow", async ({ page }) => {
  await page.goto("/today");
  const action = page.getByRole("link", { name: /查看 .* 完整决策/ }).first();
  const href = await action.getAttribute("href");
  expect(href).toMatch(/\/stocks\/[A-Z0-9-]+\?decision=today-/);
  await action.click();
  await expect(page.getByText("唯一正式结论")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth)).toBe(false);
});
```

- [ ] **Step 2: Verify integration/E2E RED**

Run: `backend/.venv/bin/pytest backend/tests/integration/test_unified_company_decision_workflow.py -q && cd frontend && npm run e2e -- --grep 'exact company decision'`

Expected: fails until the complete real path and browser flow are wired.

- [ ] **Step 3: Make only integration fixes proven by RED**

Do not add fallback fixtures or weaken strict DTOs. Fix real container wiring, exact fixture capital evidence, responsive layout, or accessible names indicated by the failing tests.

- [ ] **Step 4: Run final verification**

Run:

```bash
backend/.venv/bin/pytest backend/tests -q
backend/.venv/bin/ruff check backend/src backend/tests
backend/.venv/bin/ruff format --check backend/src/us_stock_quant/infrastructure/today_decision_schema_v0016.py backend/alembic/versions/20260821_0016_unified_company_decisions.py backend/src/us_stock_quant/infrastructure/orm.py backend/src/us_stock_quant/infrastructure/research_repositories.py backend/src/us_stock_quant/application/services.py backend/src/us_stock_quant/application/company_decisions.py backend/src/us_stock_quant/application/container.py backend/src/us_stock_quant/application/live_publication.py backend/src/us_stock_quant/api/schemas.py backend/src/us_stock_quant/api/routes/today.py backend/src/us_stock_quant/api/routes/stocks.py backend/tests/infrastructure/test_unified_company_decision_migration.py backend/tests/application/test_company_decisions.py backend/tests/api/test_company_decision_endpoints.py backend/tests/integration/test_unified_company_decision_workflow.py
cd frontend && npm test -- --run && npm run typecheck && npm run build && npm run e2e
cd .. && node scripts/verify-no-secret.mjs && git diff --check && git status --short
```

Expected: backend, frontend, build, browser flows, secret scan, and diff check all pass; only documented opt-in live-provider smoke tests may skip.

- [ ] **Step 5: Commit Task 8**

```bash
git add frontend/e2e/demo-workflow.spec.ts backend/tests/integration/test_unified_company_decision_workflow.py docs/superpowers/specs/2026-08-21-unified-company-decision-design.md
git commit -m "test: verify unified company decision workflow"
```
