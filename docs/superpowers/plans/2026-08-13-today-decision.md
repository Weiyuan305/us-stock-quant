# Real Today Decision Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace static Today-page action copy with a snapshot-consistent LIVE decision assembled from real screening and portfolio analysis.

**Architecture:** Add a backend read-model service and route that aggregate existing market, screening, and portfolio services with a before/after snapshot consistency guard. The React page consumes only this response and renders real actions or an honest no-portfolio state.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy, pytest, React 19, TypeScript, Vitest, Testing Library, Vite.

## Global Constraints

- Default mode is `live`; no implicit demo fallback.
- The feature remains research-only and exposes no order or broker mutation.
- Intraday quotes remain observational and do not change daily ranks or actions.
- Production code must follow RED-GREEN-REFACTOR.

---

### Task 1: Snapshot-consistent backend decision read model

**Files:**
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Create: `backend/tests/application/test_today_decision.py`

**Interfaces:**
- Consumes: `DataService.active_snapshot`, `DataService.status`, `MarketService.overview`, `ScreeningService.latest`, `PortfolioService.default`, `PortfolioService.analysis`.
- Produces: `TodayDecisionService.get(mode: DataMode = DataMode.LIVE) -> dict[str, Any]` and portfolio analysis fields `snapshot_id`, `mode`.

- [ ] **Step 1: Write failing service tests**

```python
def test_today_decision_uses_one_snapshot_and_real_portfolio_actions():
    result = service.get(DataMode.LIVE)
    assert result["snapshot_id"] == result["market"]["snapshot_id"]
    assert result["snapshot_id"] == result["screening"]["snapshot_id"]
    assert result["actions"][0]["current_holding"] is True

def test_today_decision_without_portfolio_returns_no_fake_actions():
    result = service_without_portfolio.get(DataMode.LIVE)
    assert result["portfolio"] is None
    assert result["actions"] == []
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_today_decision.py -q`

Expected: collection fails because `TodayDecisionService` does not exist.

- [ ] **Step 3: Implement the minimal service**

```python
class TodayDecisionService:
    def get(self, mode: DataMode = DataMode.LIVE) -> dict[str, Any]:
        for _attempt in range(2):
            before = self.data.active_snapshot(mode)
            status = self.data.status(mode)
            market = self.market.overview(mode)
            screening = self.screenings.latest(mode)
            portfolio = self.portfolios.default(mode)
            analysis = self.portfolios.analysis(portfolio["id"], mode=mode) if portfolio else None
            after = self.data.active_snapshot(mode)
            if self._is_consistent(before, after, status, market, screening, analysis):
                return self._response(before, status, market, screening, portfolio, analysis)
        raise StaleDataError("The active snapshot changed while building today's decision.")
```

- [ ] **Step 4: Verify GREEN**

Run: `backend/.venv/bin/python -m pytest backend/tests/application/test_today_decision.py -q`

Expected: all tests pass.

### Task 2: Public Today decision endpoint

**Files:**
- Create: `backend/src/us_stock_quant/api/routes/today.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/tests/api/test_endpoints.py`

**Interfaces:**
- Consumes: `Container.today.get(mode)`.
- Produces: `GET /api/v1/today/decision?mode=live`.

- [ ] **Step 1: Write failing API tests**

```python
def test_today_decision_endpoint_returns_real_demo_portfolio_evidence(client):
    response = client.get("/api/v1/today/decision?mode=demo")
    assert response.status_code == 200
    assert response.json()["snapshot_id"] == response.json()["screening"]["snapshot_id"]

def test_today_decision_defaults_to_live_in_openapi(client):
    operation = client.get("/openapi.json").json()["paths"]["/api/v1/today/decision"]["get"]
    mode = next(item for item in operation["parameters"] if item["name"] == "mode")
    assert mode["schema"]["default"] == "live"
```

- [ ] **Step 2: Verify RED**

Run: `backend/.venv/bin/python -m pytest backend/tests/api/test_endpoints.py -q`

Expected: the new route is absent.

- [ ] **Step 3: Add the route and register it**

```python
@router.get("/decision")
def decision(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.today.get(mode)
```

- [ ] **Step 4: Verify GREEN**

Run: `backend/.venv/bin/python -m pytest backend/tests/api/test_endpoints.py -q`

Expected: all endpoint tests pass.

### Task 3: Typed frontend client and real Today page

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`
- Modify: `frontend/src/features/today/TodayPage.tsx`
- Modify: `frontend/src/features/today/TodayPage.test.tsx`
- Modify: `frontend/src/styles/market.css`

**Interfaces:**
- Consumes: `GET /api/v1/today/decision?mode=live`.
- Produces: `ApiClient.todayDecision(signal?: AbortSignal): Promise<TodayDecision>`.

- [ ] **Step 1: Write failing client and page tests**

```typescript
it("requests the live today decision", async () => {
  await client.todayDecision();
  expect(fetcher).toHaveBeenCalledWith("/api/v1/today/decision?mode=live", expect.anything());
});

it("renders real personalized actions and portfolio risk", async () => {
  render(<TodayPage />);
  expect(await screen.findByText("AMZN")).toBeInTheDocument();
  expect(screen.getByText("需要复核")).toBeInTheDocument();
  expect(screen.queryByText("关注前 20 名候选")).not.toBeInTheDocument();
});
```

- [ ] **Step 2: Verify RED**

Run: `cd frontend && npm test -- --run src/api/client.test.ts src/features/today/TodayPage.test.tsx`

Expected: `todayDecision` is missing and static action copy remains.

- [ ] **Step 3: Implement client types and dynamic rendering**

```typescript
const actionOrder = ["review", "retain", "add", "cash"] as const;
const actions = actionOrder.flatMap((kind) =>
  decision.actions.filter((item) => item.action === kind).slice(0, 2),
);
```

Render each action's real ticker, rank/score evidence, current-holding state, and target weight. Render an import callout when `portfolio === null`.

- [ ] **Step 4: Verify GREEN**

Run: `cd frontend && npm test -- --run src/api/client.test.ts src/features/today/TodayPage.test.tsx`

Expected: focused tests pass without React warnings.

### Task 4: Regression and rendered verification

**Files:**
- Verify all files changed by Tasks 1-3.

**Interfaces:**
- Consumes: local API at `127.0.0.1:8000` and Vite page at `127.0.0.1:5174/today`.
- Produces: verified desktop and mobile Today decision flows.

- [ ] **Step 1: Run backend and frontend regressions**

Run: `make verify`

Expected: backend tests, frontend tests, Ruff, TypeScript and production build all pass.

- [ ] **Step 2: Verify rendered behavior**

Open `/today`, confirm the LIVE snapshot identity, real holding tickers in actions, no static action copy, no framework overlay, no relevant console error, and responsive layout at desktop and mobile widths.

- [ ] **Step 3: Run safety and diff checks**

Run: `node scripts/verify-no-secret.mjs && git diff --check`

Expected: no provider secret findings and no whitespace errors.
