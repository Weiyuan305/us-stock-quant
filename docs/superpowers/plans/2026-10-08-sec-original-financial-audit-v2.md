# SEC Original Financial Fact Audit v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. This task is executed inline by the main agent because the user already authorized implementation and did not request delegation.

**Goal:** Make each SEC financial diagnostic number depend on an exact, point-in-time, undimensioned USD fact in a verified original filing, rather than accession identity alone.

**Architecture:** Keep the existing immutable filing archive and frozen LIVE snapshot untouched. Parse selected GAAP monetary facts from each archive's extracted XBRL page; match Companyfacts by CIK, accession, concept, unit, period and value; use original SEC acceptance time for the audited output. Unmatched or conflicting facts remain absent with an auditable reason.

**Tech Stack:** Python 3.12, `xml.etree.ElementTree`, `Decimal`, pandas, pytest, Ruff.

## Global Constraints

- No current or historical value may be invented, forward-filled, or replaced with zero.
- No old v1 factor, frozen snapshot, Judge verdict, daily decision, or trading state is modified.
- Only SEC original-filing archives already verified against the explicit `original_filing` grant may be read; no new provider call is needed for this task.
- The current one-session diagnostic remains labelled diagnostic, not a backtest or qualified factor.
- Work in the existing dirty worktree without discarding other changes. Do not package macOS or mutate Git remotes.

---

### Task 1: Parse issuer-level monetary facts from a verified original filing

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/sec_original_financial_v2.py`
- Test: `backend/tests/infrastructure/test_sec_original_financial_v2.py`

**Interfaces:**
- Consumes: `CollectedFilingShares` from `sec_filing_shares_v2.py`.
- Produces: `parse_original_financial_facts(collected: CollectedFilingShares) -> tuple[OriginalFinancialFact, ...]` where each result has CIK, accession, GAAP tag, period start/end, USD value, SEC acceptance time and source SHA.

- [ ] **Step 1: Write failing tests.** Assert an undimensioned issuer USD `Assets` fact is returned; duplicate identical facts collapse; a class/segment fact, wrong CIK, wrong unit, bad period, DTD, ambiguous value or non-finite number cannot be returned as an issuer-level fact.
- [ ] **Step 2: Run the focused test.** `backend/.venv/bin/pytest -q backend/tests/infrastructure/test_sec_original_financial_v2.py` must fail for the missing parser.
- [ ] **Step 3: Implement the parser.** Use `ElementTree.fromstring(collected.pages[-1].content)` after the archive verifier has supplied the collected filing. Restrict tags to `Assets`, `StockholdersEquity`, `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest`, `NetIncomeLoss`, and `ProfitLoss` in `http://fasb.org/us-gaap/` namespaces. Require one `iso4217:USD` unit, a context whose SEC CIK matches the archive, no segment/scenario, and an instant or start/end duration not later than filing acceptance. Parse through `Decimal`, retain exact value, reject contradictory duplicates under one `(tag, start, end)` key, and record the original XML SHA.
- [ ] **Step 4: Run focused tests and formatting.** The test above and `backend/.venv/bin/ruff check backend/src/us_stock_quant/infrastructure/sec_original_financial_v2.py backend/tests/infrastructure/test_sec_original_financial_v2.py` must pass.

### Task 2: Reconcile Companyfacts inputs to original XML

**Files:**
- Create: `backend/src/us_stock_quant/application/sec_original_financial_audit_v2.py`
- Test: `backend/tests/application/test_sec_original_financial_audit_v2.py`
- Modify: `scripts/diagnose-sec-financial-v2.py`

**Interfaces:**
- Consumes: verified `CollectedFilingShares` and the existing SEC fact DataFrame with columns from `SecFundamentalProvider._facts_frame`.
- Produces: `audit_financial_fact_frame(facts: pd.DataFrame, filings: Sequence[CollectedFilingShares]) -> FinancialFactAudit`, including matched facts, missing/mismatched counts and per-CIK reasons. Only matched rows enter `materialize_sec_financial_v2`.

- [ ] **Step 1: Write failing tests.** An exact `(CIK, accession, tag, unit, start, end, value)` match passes and takes the original filing's acceptance time. A matching accession with different value, wrong period, wrong CIK, or dimensioned-only XML stays blocked; no amount of accession-only lineage is sufficient.
- [ ] **Step 2: Run focused tests.** `backend/.venv/bin/pytest -q backend/tests/application/test_sec_original_financial_audit_v2.py` must fail for the absent audit.
- [ ] **Step 3: Implement and connect.** Build an accession index of parsed original filings, reconcile the five financial tags without fuzzy amount tolerances, return only matched rows with `available_at` and `accepted_at` set from original SEC filing acceptance, and make `scripts/diagnose-sec-financial-v2.py` use the audited frame. Include explicit match/gap counts in its JSON output; do not suppress a mismatch to make the diagnostic pass.
- [ ] **Step 4: Run focused and real read-only checks.** Run both new test files and the existing `test_sec_financial_factor_v2.py`; then run `scripts/diagnose-sec-financial-v2.py` against the five-bank 202-filing manifest and frozen 2026-09-04 snapshot. Confirm the result and gaps from actual evidence; update `docs/sec-original-filing-v2-evidence-2026-10-08.md` with exact results and limitations.

### Task 3: Regression and boundary verification

**Files:**
- Modify: `docs/sec-original-filing-v2-evidence-2026-10-08.md`

**Interfaces:**
- Consumes: Task 2's real diagnostic output.
- Produces: reproducible evidence of verified numeric lineage and a clear statement that no Judge or strategy promotion occurred.

- [ ] **Step 1: Run changed-code Ruff and `git diff --check`.** Both must pass.
- [ ] **Step 2: Inspect `/research?view=batches` and `/today` in the running web app.** The existing 0-qualified state and `RESEARCH ONLY` guard must remain; no macOS package.
- [ ] **Step 3: Record exact acceptance gap.** Do not call a single-session audit a ten-year panel, factor return, independent holdout or LIVE refresh.

## Self-review

- Spec coverage: original amounts, dimensions, units, periods, CIK, acceptance time, fail-closed diagnostics and real web guard are covered.
- Remaining distinct subsystem: Wikimedia point-in-time subindustry and live refresh receive a separate plan.
- No placeholders or test-only production methods are planned.

## Execution result (2026-10-08)

Implemented the parser, exact reconciliation, diagnostic integration and focused regression checks. In the real five-issuer diagnostic, 2,366 of 4,194 candidate financial rows matched an archived original XBRL amount exactly; 1,828 were excluded because their filing was outside the 202-archive batch. All five single-date diagnostic rows remained computable. Browser checks preserved 0 qualified factors and the `RESEARCH ONLY` guard. This is not a formal panel or Judge result.
