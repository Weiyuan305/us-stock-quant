# Portfolio Cash Balance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Persist an optional USD cash balance with each portfolio and use it to produce cash-funded, executable Today-page share and dollar recommendations without changing results for portfolios whose balance is absent.

**Architecture:** Store cash as nullable integer cents on `portfolios`, expose it as `cash_balance_usd: number | null`, and keep validation/conversion in a small domain money module shared by the API and portfolio service. Portfolio risk remains stock-only, while `TodayDecisionService` derives a separate account-allocation basis from holdings value plus provided cash and returns explicit funding summaries for the React pages.

**Tech Stack:** Python 3.12, Decimal, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, pytest, React 19, TypeScript, Vitest, Testing Library, Vite.

## Global Constraints

- `cash_balance_usd` means uninvested USD cash and excludes equity holdings.
- `null` means not provided; numeric `0` means explicitly no cash.
- Existing portfolios migrate to `NULL`, and absent cash must preserve every existing recommendation value.
- Persist cash as nullable integer cents; accept at most two decimal places and at most `$1,000,000,000,000.00`.
- Stock risk weights remain stock-only; Today action allocation weights use holdings plus provided cash.
- Total proposed buys must be fundable by provided cash plus proposed sells after target cash is retained.
- No broker connection, order creation, order submission, or automatic trading is added.
- LIVE and DEMO portfolio selection remain isolated; all public defaults remain LIVE.
- Production changes follow RED-GREEN-REFACTOR.

---

## File Structure

- Create `backend/src/us_stock_quant/domain/money.py`: strict USD cash validation and cents conversion only.
- Create `backend/alembic/versions/20260813_0008_portfolio_cash_balance.py`: reversible schema migration.
- Create `backend/tests/infrastructure/test_portfolio_cash_migration.py`: fresh/legacy/round-trip migration proof.
- Modify `backend/src/us_stock_quant/infrastructure/orm.py`: nullable cents column and database constraint.
- Modify `backend/src/us_stock_quant/api/schemas.py`: request field and strict pre-validation.
- Modify `backend/src/us_stock_quant/api/routes/portfolio.py`: pass the validated cash value.
- Modify `backend/src/us_stock_quant/application/services.py`: portfolio persistence/read model and cash-aware Today calculations.
- Modify backend portfolio, endpoint, and Today tests for persistence, mode isolation, backward compatibility, and funding invariants.
- Modify `frontend/src/api/contracts.ts` and `frontend/src/api/client.ts`: typed optional input and explicit response fields.
- Modify portfolio components/tests/styles: editable cash field, account summary, validation, persistence hydration.
- Modify Today components/tests/styles: six-value funding summary and explicit balance-basis copy.

---

### Task 1: Exact cash persistence and API contract

**Files:**
- Create: `backend/src/us_stock_quant/domain/money.py`
- Create: `backend/alembic/versions/20260813_0008_portfolio_cash_balance.py`
- Create: `backend/tests/infrastructure/test_portfolio_cash_migration.py`
- Create: `backend/tests/domain/test_money.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/api/routes/portfolio.py`
- Modify: `backend/src/us_stock_quant/application/services.py:464-625`
- Modify: `backend/tests/api/test_endpoints.py`
- Modify: `backend/tests/application/test_live_refresh.py`

**Interfaces:**
- Produces: `validate_cash_balance_usd(value: object | None) -> Decimal | None`.
- Produces: `usd_to_cents(value: object | None) -> int | None`.
- Produces: `cents_to_usd(value: int | None) -> float | None`.
- Changes: `PortfolioService.import_portfolio(name: str, positions: list[dict[str, Any]], *, mode: DataMode | None = None, cash_balance_usd: object | None = None)`.
- Adds public field: `cash_balance_usd: number | null` on import, default-portfolio, and analysis responses.

- [ ] **Step 1: Write failing money and API tests**

Add focused tests that distinguish absence from zero and reject unsafe inputs:

```python
@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), (0, 0), (Decimal("1250.50"), 125_050)],
)
def test_usd_to_cents_preserves_null_and_zero(value: object, expected: int | None) -> None:
    assert usd_to_cents(value) == expected


@pytest.mark.parametrize(
    "value",
    [True, -0.01, float("nan"), float("inf"), "100", Decimal("1.001"), Decimal("1000000000000.01")],
)
def test_cash_balance_rejects_unsafe_values(value: object) -> None:
    with pytest.raises(ValueError, match="cash balance"):
        validate_cash_balance_usd(value)


def test_portfolio_import_persists_explicit_zero_and_positive_cash(client) -> None:
    response = client.post(
        "/api/v1/portfolio/import",
        json={
            "name": "Cash Portfolio",
            "cash_balance_usd": 1250.5,
            "positions": [{"ticker": "AAPL", "shares": 1}],
            "mode": "demo",
        },
    )
    assert response.status_code == 201
    assert response.json()["cash_balance_usd"] == 1250.5
    assert client.get("/api/v1/portfolio/default?mode=demo").json()["portfolio"]["cash_balance_usd"] == 1250.5
```

- [ ] **Step 2: Run the focused tests and verify RED**

Run:

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/api/test_endpoints.py \
  backend/tests/application/test_live_refresh.py -q
```

Expected: failures show `cash_balance_usd` is not accepted, persisted, or returned, and `us_stock_quant.domain.money` is missing.

- [ ] **Step 3: Implement the strict money boundary**

Create `domain/money.py` with these exact rules:

```python
from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")
MAX_CASH_BALANCE_USD = Decimal("1000000000000.00")


def validate_cash_balance_usd(value: object | None) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, str):
        raise ValueError("cash balance must be a numeric USD amount")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError("cash balance must be a numeric USD amount") from error
    if not amount.is_finite() or amount < 0 or amount > MAX_CASH_BALANCE_USD:
        raise ValueError("cash balance must be between 0 and 1000000000000 USD")
    try:
        rounded = amount.quantize(CENT)
    except InvalidOperation as error:
        raise ValueError("cash balance must have at most two decimal places") from error
    if rounded != amount:
        raise ValueError("cash balance must have at most two decimal places")
    return rounded


def usd_to_cents(value: object | None) -> int | None:
    amount = validate_cash_balance_usd(value)
    return None if amount is None else int(amount * 100)


def cents_to_usd(value: int | None) -> float | None:
    return None if value is None else float(Decimal(value) / 100)
```

In `PortfolioImportRequest`, add a `mode="before"` validator that calls `validate_cash_balance_usd`, so JSON numbers are accepted while strings, booleans, non-finite values, precision overflow, and range overflow are rejected.

- [ ] **Step 4: Write and run the migration RED test**

The test must create a database at revision `20260813_0007`, insert one portfolio, upgrade, and assert exact preservation:

```python
BACKEND_ROOT = Path(__file__).resolve().parents[2]


def config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_portfolio_cash_upgrade_preserves_existing_rows(tmp_path: Path) -> None:
    path = tmp_path / "portfolio-cash.sqlite3"
    migration = config(path)
    command.upgrade(migration, "20260813_0007")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO portfolios (id, name, mode, created_at, updated_at) "
            "VALUES ('legacy', 'Legacy', 'live', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
    engine.dispose()
    command.upgrade(migration, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT cash_balance_cents FROM portfolios WHERE id='legacy'"
        ).scalar_one() is None
    engine.dispose()
```

Run:

```bash
backend/.venv/bin/python -m pytest backend/tests/infrastructure/test_portfolio_cash_migration.py -q
```

Expected: RED because revision `20260813_0008` and the column do not exist.

- [ ] **Step 5: Add the ORM column and reversible migration**

Add `cash_balance_cents: Mapped[int | None]` using `BigInteger`, nullable, plus the named constraint `ck_portfolio_cash_balance_nonnegative`. The migration must add the nullable column and constraint in `upgrade()`, and remove the constraint then column in `downgrade()` using Alembic batch operations compatible with SQLite.

Migration tests must cover `0007 -> head -> 0007 -> head`, `PRAGMA foreign_key_check`, a rejected negative direct insert, and preservation of the legacy portfolio plus its child positions.

- [ ] **Step 6: Persist and return the cash value**

Update the service and route with these signatures and mappings:

```python
def import_portfolio(
    self,
    name: str,
    positions: list[dict[str, Any]],
    *,
    mode: DataMode | None = None,
    cash_balance_usd: object | None = None,
) -> dict[str, Any]:
    cash_balance_cents = usd_to_cents(cash_balance_usd)
```

Write `cash_balance_cents` in the same transaction as the portfolio and positions. Call `cents_to_usd(portfolio.cash_balance_cents)` from `import_portfolio`, `default`, and `analysis`. The API route must pass `request.cash_balance_usd` explicitly.

- [ ] **Step 7: Run Task 1 tests and verify GREEN**

Run:

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/infrastructure/test_portfolio_cash_migration.py \
  backend/tests/api/test_endpoints.py \
  backend/tests/application/test_live_refresh.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/domain/money.py \
  backend/src/us_stock_quant/infrastructure/orm.py \
  backend/src/us_stock_quant/api/schemas.py \
  backend/src/us_stock_quant/api/routes/portfolio.py \
  backend/src/us_stock_quant/application/services.py
```

Expected: all focused tests pass and Ruff reports no errors.

- [ ] **Step 8: Commit Task 1**

```bash
git add \
  us-stock-quant/backend/src/us_stock_quant/domain/money.py \
  us-stock-quant/backend/alembic/versions/20260813_0008_portfolio_cash_balance.py \
  us-stock-quant/backend/src/us_stock_quant/infrastructure/orm.py \
  us-stock-quant/backend/src/us_stock_quant/api/schemas.py \
  us-stock-quant/backend/src/us_stock_quant/api/routes/portfolio.py \
  us-stock-quant/backend/src/us_stock_quant/application/services.py \
  us-stock-quant/backend/tests/infrastructure/test_portfolio_cash_migration.py \
  us-stock-quant/backend/tests/api/test_endpoints.py \
  us-stock-quant/backend/tests/application/test_live_refresh.py
git commit -m "feat: persist portfolio cash balance"
```

---

### Task 2: Cash-aware Today allocation and funding invariants

**Files:**
- Modify: `backend/src/us_stock_quant/application/services.py:625-905`
- Modify: `backend/tests/application/test_today_decision.py`

**Interfaces:**
- Consumes: `analysis["cash_balance_usd"]: float | None` from Task 1.
- Produces: action `current_weight`, `weight_delta`, `target_value`, `target_shares`, `share_delta`, and `dollar_delta` based on `account_value`.
- Produces: `rebalance.holdings_value`, `cash_balance_usd`, `cash_used_for_planning`, `account_value`, `target_cash_value`, `projected_cash_after`, and `balance_basis`.
- Preserves: `rebalance.portfolio_value` as the stock holdings value.

- [ ] **Step 1: Add failing backward-compatibility and positive-cash tests**

First make the fake analysis a valid complete allocation by setting `cash_weight` to `0.9` and adding the existing domain `CASH` action; the two 5% stock targets plus 90% cash then total 100%. Assert both paths:

```python
def test_absent_cash_preserves_existing_recommendation_values() -> None:
    portfolio = {
        "id": "portfolio-1",
        "name": "我的组合",
        "mode": "live",
        "cash_balance_usd": None,
        "positions": [{"ticker": "AAPL", "shares": 1}, {"ticker": "AMZN", "shares": 1}],
    }
    result = service(Data(), portfolio).get(DataMode.LIVE)
    aapl = next(item for item in result["actions"] if item["ticker"] == "AAPL")
    assert aapl["target_value"] == pytest.approx(28.4765)
    assert aapl["current_weight"] == pytest.approx(302.25 / 569.53)
    assert result["rebalance"]["balance_basis"] == "holdings_only"
    assert result["rebalance"]["account_value"] == pytest.approx(569.53)


def test_provided_cash_funds_targets_from_total_account_value() -> None:
    portfolio = {
        "id": "portfolio-1",
        "name": "我的组合",
        "mode": "live",
        "cash_balance_usd": 430.47,
        "positions": [{"ticker": "AAPL", "shares": 1}, {"ticker": "AMZN", "shares": 1}],
    }
    result = service(Data(), portfolio).get(DataMode.LIVE)
    aapl = next(item for item in result["actions"] if item["ticker"] == "AAPL")
    assert result["rebalance"]["account_value"] == pytest.approx(1000.0)
    assert aapl["current_weight"] == pytest.approx(0.30225)
    assert aapl["target_value"] == pytest.approx(50.0)
    assert aapl["target_shares"] == pytest.approx(50.0 / 302.25)
    assert result["rebalance"]["balance_basis"] == "provided_cash"
```

Also add explicit-zero, target-cash, funding inequality, and invalid target-weight tests.

- [ ] **Step 2: Run the Today tests and verify RED**

Run:

```bash
backend/.venv/bin/python -m pytest backend/tests/application/test_today_decision.py -q
```

Expected: new rebalance fields are missing and action weights still use stock-only value.

- [ ] **Step 3: Add one allocation-basis helper**

Keep risk math unchanged and add this service-local helper:

```python
@staticmethod
def _allocation_basis(analysis: dict[str, Any]) -> tuple[float, float, float]:
    holdings_value = sum(
        float(position["shares"]) * float(position["reference_price"])
        for position in analysis["positions"]
    )
    provided = analysis.get("cash_balance_usd")
    planning_cash = 0.0 if provided is None else float(provided)
    return holdings_value, planning_cash, holdings_value + planning_cash
```

Call it from `_actions` and `_rebalance`; do not duplicate the formula.

- [ ] **Step 4: Calculate Today actions from account value**

For stock actions, replace the stock-only current weight and target-dollar basis with:

```python
current_weight = current_value / account_value if account_value > 0 else 0.0
target_value = account_value * target_weight
target_shares = target_value / current_price
share_delta = target_shares - current_shares
dollar_delta = target_value - current_value
weight_delta = target_weight - current_weight
```

For the `CASH` action, use `account_value * analysis["cash_weight"]`. Keep the risk contribution denominator and all risk fields unchanged.

- [ ] **Step 5: Return and validate the funding summary**

Compute:

```python
recommended_buy_value = sum(
    max(float(action["dollar_delta"]), 0.0)
    for action in actions
    if action["dollar_delta"] is not None and action["side"] == "buy"
)
recommended_sell_value = sum(
    max(-float(action["dollar_delta"]), 0.0)
    for action in actions
    if action["dollar_delta"] is not None and action["side"] == "sell"
)
target_cash_value = account_value * float(analysis["cash_weight"])
projected_cash_after = planning_cash + recommended_sell_value - recommended_buy_value
if abs(projected_cash_after) < 0.005:
    projected_cash_after = 0.0
if recommended_buy_value > planning_cash + recommended_sell_value - target_cash_value + 0.01:
    raise ValueError("target portfolio exceeds available funding")
```

Before returning, assert the sum of target-position weights plus `cash_weight` is at most `1 + 1e-9`; reject a broken target model with a fixed safe message.

- [ ] **Step 6: Run Task 2 tests and verify GREEN**

Run:

```bash
backend/.venv/bin/python -m pytest \
  backend/tests/application/test_today_decision.py \
  backend/tests/application/test_live_refresh.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/application/services.py \
  backend/tests/application/test_today_decision.py
```

Expected: all tests pass; the absent-cash expected values remain unchanged.

- [ ] **Step 7: Commit Task 2**

```bash
git add \
  us-stock-quant/backend/src/us_stock_quant/application/services.py \
  us-stock-quant/backend/tests/application/test_today_decision.py
git commit -m "feat: fund today actions from account cash"
```

---

### Task 3: Editable cash balance and account value on Portfolio page

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`
- Modify: `frontend/src/features/portfolio/PortfolioImportPanel.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioPage.tsx`
- Modify: `frontend/src/features/portfolio/portfolioImport.ts`
- Modify: `frontend/src/features/portfolio/portfolioImport.test.ts`
- Modify: `frontend/src/features/portfolio/PortfolioPage.test.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioImportPanel.test.tsx`
- Modify: `frontend/src/styles/research.css`

**Interfaces:**
- Produces: `PortfolioInput.cash_balance_usd?: number | null`.
- Produces: `PortfolioAnalysis.cash_balance_usd: number | null`.
- Consumes: `initialCashBalance: number | null` in `PortfolioImportPanel`.
- Sends: an explicit `cash_balance_usd` number or `null` with every portfolio save.

- [ ] **Step 1: Write failing client and component tests**

Add these behaviors:

```typescript
it("sends explicit portfolio cash with live import", async () => {
  const fetcher = vi.fn().mockResolvedValue(jsonResponse({
    id: "portfolio-live",
    name: "我的组合",
    mode: "live",
    cash_balance_usd: 1250.5,
    invalid_tickers: [],
  }, 201));
  const client = new ApiClient("", fetcher);
  await client.importPortfolio({
    name: "我的组合",
    cash_balance_usd: 1250.5,
    positions: [{ ticker: "AAPL", shares: 1 }],
  });
  expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toMatchObject({
    mode: "live",
    cash_balance_usd: 1250.5,
  });
});


it("submits blank cash as null and preserves explicit zero", async () => {
  const user = userEvent.setup();
  const onSubmit = vi.fn();
  render(
    <PortfolioImportPanel
      initialName="我的组合"
      initialPositions={[{ ticker: "AAPL", shares: 1 }]}
      initialCashBalance={null}
      submitting={false}
      messages={[]}
      onSubmit={onSubmit}
    />,
  );
  await user.clear(screen.getByLabelText("可用美元现金（USD）"));
  await user.click(screen.getByRole("button", { name: "保存并分析" }));
  expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ cash_balance_usd: null }));
  await user.type(screen.getByLabelText("可用美元现金（USD）"), "0");
  await user.click(screen.getByRole("button", { name: "保存并分析" }));
  expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ cash_balance_usd: 0 }));
});
```

Add cases for hydration, `1.001`, negative, non-numeric text, and the upper bound; invalid input must focus the cash field and must not call the API.

- [ ] **Step 2: Run focused frontend tests and verify RED**

Run:

```bash
cd frontend && npm test -- --run \
  src/api/client.test.ts \
  src/features/portfolio/PortfolioImportPanel.test.tsx \
  src/features/portfolio/PortfolioPage.test.tsx
```

Expected: type failures or assertions show the cash field, payload, and summary are absent.

- [ ] **Step 3: Add the typed cash fields**

Update contracts exactly:

```typescript
export interface PortfolioInput {
  name: string;
  cash_balance_usd?: number | null;
  positions: Array<{ ticker: string; shares: number; cost_basis?: number }>;
}

export interface PortfolioAnalysis {
  portfolio_id: string;
  cash_balance_usd: number | null;
  snapshot_id: string;
  mode: DataMode;
  session: string;
  positions: PositionDetail[];
  weights: Record<string, number>;
  volatility: number;
  beta: number;
  maximum_drawdown: number;
  position_concentration: number;
  sector_weights: Record<string, number>;
  correlation: Record<string, Record<string, number>>;
  risk_contributions: Record<string, number>;
  turnover: number;
  actions: Array<{ ticker: string; action: "add" | "retain" | "review" | "cash"; reason: string }>;
  target_positions: Array<{ ticker: string; sector: string; weight: number; action: string; rank: number; score: number }>;
  cash_weight: number;
}
```

Extend the typed import response with `cash_balance_usd: number | null` and retain the explicit LIVE mode body.

- [ ] **Step 4: Implement accessible string-state input validation**

Add `parseCashBalance(value: string): { value: number | null; error: string | null }` to `portfolioImport.ts`. Use a text input with `inputMode="decimal"`, because string state is required to distinguish blank from `0`. The parser must trim, match `^(?:0|[1-9]\d*)(?:\.\d{1,2})?$`, convert to a finite number, and require `0 <= value <= 1_000_000_000_000`. Add pure parser cases to `portfolioImport.test.ts` before wiring the component.

Render:

```tsx
<label className="portfolio-cash-field">
  <span>可用美元现金（USD）</span>
  <input
    ref={cashErrorRef}
    inputMode="decimal"
    value={cashBalance}
    aria-invalid={cashError ? "true" : undefined}
    aria-describedby="portfolio-cash-help portfolio-cash-error"
    onChange={(event) => setCashBalance(event.target.value)}
  />
  <small id="portfolio-cash-help">仅填写尚未投资的现金，不要填写账户总资产；可以留空。</small>
  {cashError && <small id="portfolio-cash-error" role="alert">{cashError}</small>}
</label>
```

Submit `null` for blank, `0` for the literal zero, and the parsed number otherwise.

- [ ] **Step 5: Render Portfolio account totals**

Pass `initialCashBalance={remote.data.portfolio?.cash_balance_usd ?? null}`. In diagnostics use the current observation total from `deriveRealtimePortfolio`:

```typescript
const providedCash = analysis.cash_balance_usd;
const accountValue = live.total + (providedCash ?? 0);
```

Render “持仓市值”, “可用现金”, and “账户总资产”. When `providedCash === null`, render “未填写” instead of `$0.00` and explain that Today decisions retain the holdings-only basis.

- [ ] **Step 6: Run Task 3 tests, typecheck, and verify GREEN**

Run:

```bash
cd frontend && npm test -- --run \
  src/api/client.test.ts \
  src/features/portfolio/PortfolioImportPanel.test.tsx \
  src/features/portfolio/PortfolioPage.test.tsx
npm run typecheck
```

Expected: all focused tests and TypeScript checks pass without React `act` warnings.

- [ ] **Step 7: Commit Task 3**

```bash
git add \
  us-stock-quant/frontend/src/api/contracts.ts \
  us-stock-quant/frontend/src/api/client.ts \
  us-stock-quant/frontend/src/api/client.test.ts \
  us-stock-quant/frontend/src/features/portfolio/PortfolioImportPanel.tsx \
  us-stock-quant/frontend/src/features/portfolio/PortfolioPage.tsx \
  us-stock-quant/frontend/src/features/portfolio/portfolioImport.ts \
  us-stock-quant/frontend/src/features/portfolio/portfolioImport.test.ts \
  us-stock-quant/frontend/src/features/portfolio/PortfolioPage.test.tsx \
  us-stock-quant/frontend/src/features/portfolio/PortfolioImportPanel.test.tsx \
  us-stock-quant/frontend/src/styles/research.css
git commit -m "feat: capture portfolio cash balance"
```

---

### Task 4: Funding summary on Today page

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/features/today/TodayPage.tsx`
- Modify: `frontend/src/features/today/TodayPage.test.tsx`
- Modify: `frontend/src/styles/market.css`

**Interfaces:**
- Consumes: the Task 2 `TodayRebalance` fields.
- Produces: a responsive six-value funding summary and an explicit `provided_cash`/`holdings_only` explanation.

- [ ] **Step 1: Extend the Today fixture and write failing rendering tests**

```typescript
it("shows provided cash and projected funded balance", async () => {
  const decisionWithCash = {
    ...decision,
    portfolio: { ...decision.portfolio!, cash_balance_usd: 430.47 },
    rebalance: {
      ...decision.rebalance!,
      holdings_value: 569.53,
      cash_balance_usd: 430.47,
      cash_used_for_planning: 430.47,
      account_value: 1000,
      target_cash_value: 0,
      projected_cash_after: 0,
      balance_basis: "provided_cash" as const,
    },
  };
  render(<ApiProvider client={makeClient(decisionWithCash)}><TodayPage /></ApiProvider>);
  expect(await screen.findByText("账户总资产")).toBeInTheDocument();
  expect(screen.getByText("可用现金")).toBeInTheDocument();
  expect(screen.getByText("预计调仓后现金")).toBeInTheDocument();
  expect(screen.getByText("已计入可用现金")).toBeInTheDocument();
});


it("explains holdings-only calculations when cash was omitted", async () => {
  const decisionWithoutCash = {
    ...decision,
    portfolio: { ...decision.portfolio!, cash_balance_usd: null },
    rebalance: {
      ...decision.rebalance!,
      holdings_value: 569.53,
      cash_balance_usd: null,
      cash_used_for_planning: 0,
      account_value: 569.53,
      target_cash_value: 0,
      projected_cash_after: 0,
      balance_basis: "holdings_only" as const,
    },
  };
  render(<ApiProvider client={makeClient(decisionWithoutCash)}><TodayPage /></ApiProvider>);
  expect(await screen.findByText("现金未填写")).toBeInTheDocument();
  expect(screen.getByText("按持仓市值计算，未计入额外现金")).toBeInTheDocument();
});
```

- [ ] **Step 2: Run Today page tests and verify RED**

Run:

```bash
cd frontend && npm test -- --run src/features/today/TodayPage.test.tsx
```

Expected: failures show the account value, cash, projected cash, and balance-basis copy are absent.

- [ ] **Step 3: Extend `TodayRebalance` exactly**

```typescript
export interface TodayRebalance {
  portfolio_value: number;
  holdings_value: number;
  cash_balance_usd: number | null;
  cash_used_for_planning: number;
  account_value: number;
  target_cash_value: number;
  projected_cash_after: number;
  balance_basis: "provided_cash" | "holdings_only";
  price_session: string;
  price_basis: "latest_adjusted_close";
  fractional_shares: boolean;
  weight_tolerance: number;
  target_position_count: number;
  target_position_weight: number;
  sector_position_limit: number;
  recommended_buy_value: number;
  recommended_sell_value: number;
}
```

Also add `cash_balance_usd: number | null` to `TodayPortfolio`.

- [ ] **Step 4: Render the six funding values**

Replace the four-cell summary with this order: account total, holdings value, available cash, recommended sells, recommended buys, projected cash. Use “现金未填写” for null and keep `$0.00` for explicit zero. Keep the price-basis warning and append one exact sentence selected by `balance_basis`.

Update CSS to three columns on wide screens, two on tablet, and one on narrow mobile; remove positional `nth-child` borders and use gap/background separators so six cells remain correct at every breakpoint.

- [ ] **Step 5: Run Task 4 tests, full frontend tests, typecheck, and build**

Run:

```bash
cd frontend && npm test -- --run src/features/today/TodayPage.test.tsx
npm test -- --run
npm run typecheck
npm run build
```

Expected: all tests pass, TypeScript succeeds, and Vite builds without new warnings.

- [ ] **Step 6: Commit Task 4**

```bash
git add \
  us-stock-quant/frontend/src/api/contracts.ts \
  us-stock-quant/frontend/src/features/today/TodayPage.tsx \
  us-stock-quant/frontend/src/features/today/TodayPage.test.tsx \
  us-stock-quant/frontend/src/styles/market.css
git commit -m "feat: explain today decision funding"
```

---

### Task 5: Upgrade the local database and verify the real workflow

**Files:**
- Verify all files changed in Tasks 1-4.
- Modify only a failing task-scoped file if a verification step exposes a defect.

**Interfaces:**
- Consumes: current local LIVE portfolio, active LIVE data snapshot, API at `127.0.0.1:8000`, and Vite at `127.0.0.1:5174`.
- Produces: an upgraded local schema and browser-verified Portfolio-to-Today cash workflow.

- [ ] **Step 1: Run backend regressions and migration round trip**

```bash
backend/.venv/bin/python -m pytest backend/tests -q
backend/.venv/bin/ruff check backend
backend/.venv/bin/python -m us_stock_quant.cli db-upgrade
```

Expected: all offline backend tests pass; the only skips are explicitly opt-in live-provider smokes; Ruff passes; the local database reaches revision `20260813_0008`.

- [ ] **Step 2: Run frontend and repository gates**

```bash
cd frontend && npm test -- --run && npm run typecheck && npm run build
cd .. && node scripts/verify-no-secret.mjs && git diff --check
```

Expected: all frontend tests pass, typecheck and production build succeed, no provider secrets are found, and the diff has no whitespace errors.

- [ ] **Step 3: Verify the browser workflow at desktop width**

At `http://127.0.0.1:5174/portfolio`, verify:

- the last LIVE portfolio hydrates its balance;
- blank remains “未填写” after save and reload;
- `0` remains `$0.00` after save and reload;
- a positive amount changes account total without changing the stock-only risk metrics;
- invalid precision and negative values remain local errors and do not replace the saved portfolio.

Then open `/today` and verify the same balance appears, the account total equals holdings plus cash, all proposed buy dollars are fundable by cash plus proposed sells, and no order control exists.

- [ ] **Step 4: Verify mobile layout at 390 × 844**

Confirm the cash input, three account figures, six Today funding figures, action cards, and five-item bottom navigation have no horizontal overflow; labels and dollar values do not overlap.

- [ ] **Step 5: Record final evidence**

If Steps 1-4 expose a defect, return to the owning task, add a focused failing regression, apply the minimal repair, rerun that task's exact gate, and commit only the exact files already listed by that task. Do not create an empty verification commit. Report test counts, migration revision, browser widths, the preserved absent-cash result, and one positive-cash funding equation.
