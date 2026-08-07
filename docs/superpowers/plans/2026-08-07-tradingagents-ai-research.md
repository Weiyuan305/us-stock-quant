# TradingAgents AI Research Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Vendor a pinned, unmodified TradingAgents snapshot and expose its native single-stock analysis through a truthful Northstar backend bridge and responsive “AI 投研” page.

**Architecture:** TradingAgents runs in its own virtual environment and subprocess. A Northstar-owned service validates input, launches a self-contained bridge script, persists a whitelisted JSON result under `runtime/tradingagents`, and exposes status/run/result APIs. The React page polls the existing run endpoint and then renders the persisted native report without accepting model secrets.

**Tech Stack:** Python 3.12, FastAPI, subprocess/JSON/Path stdlib, existing SQLAlchemy RunManager, TradingAgents 0.3.1, React 19, TypeScript 7, Vite 8, Vitest, Testing Library.

## Global Constraints

- Work from `/Users/weiyuan/jinrong/.worktrees/tradingagents-integration` on `codex/tradingagents-integration`.
- Never stage or change the dirty A-share migration in `/Users/weiyuan/jinrong`.
- Do not modify files imported under `third_party/tradingagents`, except adding Northstar-owned `UPSTREAM.md` beside the upstream files.
- Do not add model keys, model selectors, broker integration, automated trading, or AI-to-quant score coupling.
- The subprocess must use an argv list with `shell=False` and inherit secrets only through the process environment.
- Implement Northstar code with red-green-refactor TDD.

---

### Task 1: Import and verify the pinned upstream snapshot

**Files:**
- Create: `third_party/tradingagents/**`
- Create: `third_party/tradingagents/UPSTREAM.md`

- [x] Copy the clean checkout at commit `a33fd4c0f134485a43553a2c23a63cb14adbd88f` into `third_party/tradingagents`, excluding only `.git`.
- [x] Add `UPSTREAM.md` with repository URL, version, commit, Apache-2.0 license, import date, and exact refresh procedure.
- [x] Verify `LICENSE`, `pyproject.toml`, `tradingagents/graph/trading_graph.py`, and `cli/main.py` exist.
- [x] Compare all upstream paths and hashes except `UPSTREAM.md` and confirm no source differences.

### Task 2: Build the isolated subprocess bridge with TDD

**Files:**
- Create: `backend/src/us_stock_quant/application/ai_research.py`
- Create: `backend/scripts/tradingagents_bridge.py`
- Create: `backend/tests/application/test_ai_research.py`

- [x] Write failing tests for status detection, interpreter override, safe argv construction, successful result loading, invalid result JSON, subprocess failure, and timeout.
- [x] Run `pytest tests/application/test_ai_research.py` and confirm RED because the service does not exist.
- [x] Implement `TradingAgentsService` with `status()`, `analyze()`, and `result()`; inject the subprocess runner and clock for tests.
- [x] Generate result IDs server-side, resolve all paths beneath the configured runtime root, and reject missing/invalid result payloads with domain errors.
- [x] Implement the stdlib-only bridge script. It must deep-copy `DEFAULT_CONFIG`, set run-local result/cache/memory paths, map depth to both native debate counts, instantiate `TradingAgentsGraph`, call `propagate`, call `save_reports`, and write only whitelisted string sections plus the final signal and complete report.
- [x] Run the focused tests and confirm GREEN.

### Task 3: Expose truthful AI research APIs with TDD

**Files:**
- Create: `backend/src/us_stock_quant/api/routes/ai_research.py`
- Modify: `backend/src/us_stock_quant/api/routes/__init__.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `backend/src/us_stock_quant/application/container.py`
- Create: `backend/tests/api/test_ai_research_endpoints.py`
- Modify: `backend/tests/api/test_endpoints.py`

- [x] Write failing API tests for engine status, unavailable-environment rejection, validated run creation, successful polling/result retrieval using a fake service, and unknown results.
- [x] Run the focused API tests and confirm RED.
- [x] Add the service to `Container`, allow `create_app` to receive an optional test service, and include the router.
- [x] Add Pydantic input validation for ticker, date, depth 1-3, and the four allowed analyst identifiers.
- [x] Return `409 ai_research_unavailable` before queuing when the environment is not ready; otherwise submit `ai_single_stock` to the existing RunManager.
- [x] Extend the OpenAPI route assertion and run all backend tests.

### Task 4: Add typed client and AI research page with TDD

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`
- Create: `frontend/src/features/ai-research/AiResearchPage.tsx`
- Create: `frontend/src/features/ai-research/AiResearchPage.test.tsx`
- Create: `frontend/src/styles/ai-research.css`
- Modify: `frontend/src/app/App.tsx`
- Modify: `frontend/src/app/App.test.tsx`
- Modify: `frontend/src/styles/global.css`

- [x] Write failing client tests for status/run/result paths and a page test covering unavailable state, form submission, run polling, decision-first result rendering, report sections, and the research-only disclaimer.
- [x] Run the focused frontend tests and confirm RED.
- [x] Add exact TypeScript contracts and client decoding without accepting or retaining secret-like fields.
- [x] Implement the page with engine status, ticker/date/depth/analysts form, run progress, errors, decision-first result, and native report details.
- [x] Add `/ai-research` as the fifth top and bottom navigation destination; update mobile navigation to five columns.
- [x] Add scoped responsive CSS using existing tokens and verify 390px layout has no horizontal overflow.
- [x] Run focused tests, full frontend tests, typecheck, and production build.

### Task 5: Create the isolated TradingAgents environment and verify end to end

**Files:**
- Modify: `README.md`
- Modify: `.env.example`
- Modify: `docs/operations.md`

- [x] Document `python3.12 -m venv third_party/tradingagents/.venv` and `pip install -e third_party/tradingagents`, plus native model environment variables without including real keys.
- [x] Create the ignored local virtual environment and install the vendored package in editable mode.
- [x] Call the status endpoint and confirm source/version/environment fields are truthful.
- [x] Run backend lint/tests and frontend tests/typecheck/build.
- [x] Start the worktree backend/frontend, validate `/ai-research` in desktop and 390px browser view, and confirm there are no console errors or horizontal overflow.
- [x] Run `git diff --check`, verify no secret-like values are tracked, and compare vendor hashes against the pinned checkout again.
- [x] Commit only the TradingAgents integration and safely merge it into local `main` without staging unrelated A-share changes.
