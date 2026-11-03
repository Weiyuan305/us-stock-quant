# Wikimedia Subindustry Evidence v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. The main agent executes this inline; no agent delegation or Mac packaging is requested.

**Goal:** Derive an auditable point-in-time subindustry label for historical S&P 500 securities from the revision-pinned Wikimedia pages already used by the frozen snapshot, without guessing missing labels or altering v1 membership.

**Architecture:** Parse subindustry from cached official revision HTML as a separate v2 artifact. For each frozen `universe_exposures` effective date, select the exact cached revision at the provider's anchor observation time, require its timestamp not later than the decision cutoff, and reconcile ticker, sector and CIK against the immutable snapshot. A missing page, ambiguous label or mismatch becomes a coverage gap. This does not make a September snapshot current in October.

**Tech Stack:** Python 3.12, the existing Wikimedia HTML table parser, pandas/Parquet, pytest, Ruff.

## Global Constraints

- Preserve the frozen v1 snapshot and all old trial results; output a new content-addressed v2 research artifact only.
- Do not infer a bank label from today's surviving tickers, financial sector alone, or a later page revision.
- Retain the Wikimedia attribution, CC-BY-SA source and revision ID/hash in the derived artifact.
- No factor is promoted and no daily trading signal changes in this subsystem.
- The current official API timeout is a distinct live-refresh issue; cached evidence is usable only through its own latest timestamp.

---

### Task 1: Extract subindustry from exact page revision

**Files:**
- Create: `backend/src/us_stock_quant/infrastructure/wikimedia_subindustry_v2.py`
- Test: `backend/tests/infrastructure/test_wikimedia_subindustry_v2.py`

**Interfaces:**
- Consumes: revision HTML bytes from `runtime/cache/wikimedia/<title-hash>-<revision-id>.html`.
- Produces: `parse_component_subindustries(raw: bytes) -> Mapping[str, str]`; ticker keys use the existing Wikimedia ticker normalization.

- [ ] **Step 1: Write failing tests.** Parse both `GICS Sub-Industry` and historical `GICS Sub Industry` table headings; reject duplicate tickers with conflicting labels, malformed table headers and blank labels without inventing a category.
- [ ] **Step 2: Run the test.** `backend/.venv/bin/pytest -q backend/tests/infrastructure/test_wikimedia_subindustry_v2.py` must fail for the missing parser.
- [ ] **Step 3: Implement with the existing `_HtmlTableParser` and `_expand_table`.** Identify `Symbol`/`Ticker symbol` plus the two normalized subindustry headings; strip whitespace; return only exact nonblank rows and reject duplicates.
- [ ] **Step 4: Rerun the focused test and Ruff.** Both must pass.

### Task 2: Reconcile classification to frozen historical exposure

**Files:**
- Create: `backend/src/us_stock_quant/application/wikimedia_subindustry_evidence_v2.py`
- Test: `backend/tests/application/test_wikimedia_subindustry_evidence_v2.py`
- Create: `scripts/diagnose-wikimedia-subindustry-v2.py`

**Interfaces:**
- Consumes: verified `SnapshotStore` manifest and `universe_exposures` frame, the cache directory, and snapshot `as_of`.
- Produces: one derived row per matched `(effective_date, ticker)` with subindustry, CIK, sector, revision ID/timestamp, raw SHA and attribution; a separate explicit gap list for unmatched rows.

- [ ] **Step 1: Write failing tests.** An exact in-time revision with matching ticker/sector/CIK yields one row; future revision, missing cache page, altered CIK, conflicting sector and missing subindustry yield gaps, never a carried-forward value.
- [ ] **Step 2: Run focused tests.** `backend/.venv/bin/pytest -q backend/tests/application/test_wikimedia_subindustry_evidence_v2.py` must fail for the missing builder.
- [ ] **Step 3: Implement the join.** Compute `WikimediaSp500Provider._anchor_observed_at(effective_date, as_of)`, read the corresponding cached anchor JSON and revision HTML, validate exact title/revision/timestamp, parse sector/CIK with the existing provider parser and subindustry with Task 1's parser, then join only exact matching exposure identities. Record every missing or disagreeing identity in a deterministic gap list.
- [ ] **Step 4: Run read-only real diagnosis.** Use the frozen `live-2026-09-04-5e2e36fe59` snapshot and cached revisions; report per-year and per-subindustry coverage and a bank-label candidate list. Do not call this a complete trading universe until coverage and historical bars/filings are independently checked.

### Task 3: Live source boundary and web acceptance

**Files:**
- Modify: `docs/sec-original-filing-v2-evidence-2026-10-08.md`

**Interfaces:**
- Consumes: Task 2's observed coverage and a bounded current official Wikimedia API probe.
- Produces: an exact statement of what historical evidence exists and why a current LIVE publication did or did not occur.

- [ ] **Step 1: Confirm source status once.** If official revision endpoints remain unreachable from the host, do not substitute a mutable GitHub list or current-only dump for time-stamped revision evidence.
- [ ] **Step 2: Verify target web flow.** `/research?view=batches` retains 0 qualified factors and `/today` retains its research-only guard; screenshot/console proof is collected without building a Mac package.
- [ ] **Step 3: Record acceptance gaps.** Separate historical classification coverage, original SEC financial coverage and current LIVE refresh. No v2 Judge or strategy promotion is claimed.

## Self-review

- The parsing, point-in-time identity check, raw revision provenance and current-source boundary each have a testable task.
- The SEC numeric audit has its own plan; a bank candidate is not inferred merely from sector or survivor names.
- No placeholder source or synthetic market data is accepted as a replacement.

## Execution result and remaining gate (2026-10-08)

The parser, strict cache-to-exposure join, read-only diagnostic, focused tests and browser guard checks are implemented. For frozen financial exposures, 17,624/18,615 rows matched an exact in-time revision, while 991 remain explicit gaps. The five original-SEC issuers are not one comparable bank cohort: BAC/JPM/WFC are historical `Banks`/`Diversified Banks`, while GS/MS are `Investment Banking & Brokerage`. The cache-derived output has not been promoted to an immutable formal research artifact; that requires closing historical coverage and archiving the raw revision corpus. The official Wikimedia API still times out from this host, so no current LIVE refresh was published.
