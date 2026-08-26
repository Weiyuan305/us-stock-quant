# Personal Account Transaction Ledger Implementation Plan

> **Required sub-skill:** Use `superpowers:executing-plans` to implement this plan task by task. Use `superpowers:test-driven-development` for every behavior change.

**Goal:** Replace editable-position-only account truth with a local immutable transaction ledger that can reconstruct cash, positions, cost basis, realized/unrealized P&L, and decision-versus-actual history.

**Architecture:** Store accounts, immutable transactions, idempotent imports, and daily snapshots in SQLite. Replay the ledger deterministically using FIFO lots, create legacy positions/cash as explicit opening balances on opt-in, and expose manual/paste/standard-CSV workflows. Account-derived content stays local and is excluded from all LLM prompts and exported agent research contexts.

**Tech stack:** Python 3.12, Decimal, SQLAlchemy 2, SQLite/Alembic, FastAPI/Pydantic, pytest, React 19, TypeScript, Vitest.

---

## Task 1: Implement deterministic ledger replay

**Files:**
- Create: `backend/src/us_stock_quant/domain/account_ledger.py`
- Create: `backend/tests/domain/test_account_ledger.py`

- [ ] Write failing tests for opening cash/position, buy, partial sell, FIFO lots, deposit, withdrawal, dividend, fee, tax, split adjustment, reversal, and same-timestamp stable sequence ordering.
- [ ] Assert all money uses `Decimal`; invalid signs/zero quantities/impossible reversals fail explicitly.
- [ ] Assert replay returns settled cash, positions, average cost, FIFO realized P&L, fees/taxes, and an audit trail.
- [ ] Implement immutable transaction/value objects and pure replay functions.
- [ ] Run focused tests and commit: `feat: implement immutable account ledger domain`

## Task 2: Persist accounts and append-only transactions

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/account_schema_v0019.py`
- Create: `backend/alembic/versions/20260826_0019_account_transaction_ledger.py`
- Modify: `backend/src/us_stock_quant/infrastructure/orm.py`
- Modify: `backend/src/us_stock_quant/infrastructure/database.py`
- Create: `backend/src/us_stock_quant/infrastructure/account_repositories.py`
- Create: `backend/tests/infrastructure/test_account_schema.py`
- Create: `backend/tests/infrastructure/test_account_repositories.py`

- [ ] Write failing migration tests for `investment_accounts`, `account_transactions`, `transaction_imports`, and `account_daily_snapshots`.
- [ ] Write failing repository tests for append-only behavior, idempotency keys, reversal linkage, import checksum uniqueness, and account ownership boundaries.
- [ ] Implement schema authority, ORM, migration, parity checks, and repositories; do not expose update/delete methods for financial transactions.
- [ ] Re-run focused tests and commit: `feat: persist personal account transaction truth`

## Task 3: Add account application service and legacy activation

**Files:**
- Create: `backend/src/us_stock_quant/application/account_ledger.py`
- Create: `backend/src/us_stock_quant/application/account_performance.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Modify: `backend/src/us_stock_quant/application/services.py`
- Create: `backend/tests/application/test_account_ledger.py`
- Create: `backend/tests/application/test_account_performance.py`

- [ ] Write failing tests for account creation, transaction append, reversal, ledger view, and daily snapshot.
- [ ] Write failing tests proving legacy positions/cash are converted once into `opening_position`/`opening_cash` at activation and are not fabricated as old trades.
- [ ] Implement TWR over cash-flow boundaries, XIRR with convergence/error states, benchmark comparison using point-in-time market data, and decision-versus-actual variance.
- [ ] Return “insufficient history/evidence” rather than zero or invented metrics.
- [ ] Re-run focused tests and commit: `feat: add personal account performance loop`

## Task 4: Add validated manual, paste, and CSV imports

**Files:**
- Create: `backend/src/us_stock_quant/application/account_imports.py`
- Create: `backend/tests/application/test_account_imports.py`
- Add: `backend/tests/fixtures/accounts/standard-transactions.csv`

- [ ] Write failing tests for the documented standard CSV columns, comma/tab paste, previews, duplicate detection, partial-row errors, and atomic confirmation.
- [ ] Require account, timestamp, type, currency, amount/quantity/price consistency, and an explicit user confirmation before persistence.
- [ ] Implement preview/confirm using normalized row checksums; imports must be idempotent and must not silently skip malformed financial rows.
- [ ] Re-run focused tests and commit: `feat: import account transactions safely`

## Task 5: Expose account APIs and privacy boundary

**Files:**
- Create: `backend/src/us_stock_quant/api/routes/accounts.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Create: `backend/tests/api/test_account_endpoints.py`
- Modify: `backend/tests/application/test_quant_research_adapters.py`
- Modify: `backend/tests/application/test_ai_research.py`

- [ ] Write failing API tests for account CRUD metadata, append/reversal, ledger, import preview/confirm, performance, and daily snapshots.
- [ ] Write privacy regression tests proving account balances, transactions, lots, and P&L are absent from AutoQuant context exports and TradingAgents prompts.
- [ ] Implement strict schemas/routes and register the router.
- [ ] Re-run tests and commit: `feat: expose local personal account APIs`

## Task 6: Build the account history interface

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Create: `frontend/src/features/portfolio/AccountLedgerPanel.tsx`
- Create: `frontend/src/features/portfolio/AccountLedgerPanel.test.tsx`
- Create: `frontend/src/features/portfolio/AccountPerformancePanel.tsx`
- Create: `frontend/src/features/portfolio/AccountPerformancePanel.test.tsx`
- Create: `frontend/src/features/portfolio/accountImport.ts`
- Create: `frontend/src/features/portfolio/accountImport.test.ts`
- Modify: `frontend/src/features/portfolio/PortfolioPage.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioPage.test.tsx`
- Modify: `frontend/src/styles/market.css`

- [ ] Write failing UI tests for account activation, legacy opening-balance confirmation, manual transaction entry, CSV/paste preview, duplicate/error display, ledger timeline, FIFO P&L, cash, and insufficient-history states.
- [ ] Implement compact account truth/performance sections without changing the existing visual language.
- [ ] Require confirmation before activation/import/reversal; never offer delete transaction.
- [ ] Re-run focused frontend tests and commit: `feat: add personal account history workspace`

## Task 7: Subsystem verification

- [ ] Run all new account domain/infrastructure/application/API tests.
- [ ] Run existing portfolio, holding sync, Today, quant research adapter, and AI research tests.
- [ ] Run focused frontend tests plus `npm run typecheck`.
- [ ] Create a temporary runtime, migrate from schema 0017 to head, activate a legacy portfolio, append a buy and a partial sell, restart the app, and prove the reconstructed cash/positions/P&L are unchanged.
- [ ] Run `git diff --check` and confirm no account-derived value appears in generated agent context fixtures/logs.

