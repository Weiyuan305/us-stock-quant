# Northstar Truthful Research Authority Repair Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Repair the three verified gaps without fabricating factor, promotion, provider, or license evidence.

**Architecture:** Keep immutable historical records unchanged. Correct the API classification of the seeded baseline, normalize legacy snapshot provider identities at the health read boundary, and replace web popup scripting with a shared semantic HTTPS-link component while preserving Tauri opener behavior.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy, React 19, TypeScript, Vitest, Playwright.

## Global Constraints

- Never create synthetic factor evaluations, promotion gates, license attestations, or provider success timestamps.
- The seeded price baseline remains usable only as a research comparator until a real candidate passes every fixed gate.
- Web verification only; do not build a macOS package unless the user explicitly requests it.

### Task 1: Reference baseline classification

**Files:**
- Modify: `backend/src/us_stock_quant/application/strategy_promotion.py`
- Modify: `backend/src/us_stock_quant/api/schemas.py`
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/features/research/ResearchOverview.tsx`
- Modify: `frontend/src/features/research/StrategyVersions.tsx`
- Modify: `frontend/src/features/research/FactorLibrary.tsx`
- Test: `backend/tests/application/test_strategy_promotion.py`
- Test: `frontend/src/features/research/ResearchPage.test.tsx`

- [ ] Add failing tests proving the seeded baseline and unevaluated seed factors are labeled as references.
- [ ] Run the focused tests and confirm their expected assertion failures.
- [ ] Implement the `reference` status and reference-only copy without changing immutable rows.
- [ ] Re-run the focused tests.

### Task 2: Legacy snapshot provider evidence

**Files:**
- Modify: `backend/src/us_stock_quant/application/services.py`
- Modify: `backend/src/us_stock_quant/application/provider_health.py`
- Modify: `frontend/src/components/ProviderHealthPanel.tsx`
- Test: `backend/tests/application/test_provider_health.py`

- [ ] Add a failing test with the exact old snapshot provider keys and values.
- [ ] Run it and confirm the current service incorrectly returns pending.
- [ ] Normalize only known fixed aliases and expose historical-universe file evidence.
- [ ] Re-run provider-health tests.

### Task 3: Semantic official links

**Files:**
- Create: `frontend/src/components/OfficialExternalLink.tsx`
- Modify: `frontend/src/features/settings/providers/ProviderCard.tsx`
- Modify: `frontend/src/features/onboarding/OnboardingPage.tsx`
- Test: `frontend/src/features/settings/providers/ProviderSettings.test.tsx`
- Test: `frontend/src/features/onboarding/OnboardingPage.test.tsx`

- [ ] Add failing web tests requiring real anchors with HTTPS href, new-tab target, and safe rel.
- [ ] Run them and confirm the current buttons fail the assertions.
- [ ] Implement the shared browser/Tauri link component and visible Tauri failure callback.
- [ ] Re-run both focused frontend tests.

### Task 4: Full verification

- [ ] Run the relevant backend suites and the full frontend unit suite.
- [ ] Run TypeScript typecheck and production build.
- [ ] Start an isolated upgraded copy of the real runtime and verify research, source status, official links, today, screening, portfolio, news, and AI research in the browser.
- [ ] Run `git diff --check` and inspect the final diff.
