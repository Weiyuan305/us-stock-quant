# Bank original financial history v2 implementation plan

> **For agentic workers:** Use superpowers:executing-plans inline. The main agent owns implementation and acceptance. The user already authorized continuation; do not ask for another execution choice, spawn agents, mutate Git remotes, or package macOS.

**Goal:** Turn verified bank annual-report originals into exact, traceable historical financial observations, with explicit availability gating and reproducible history coverage rather than two hand-checked samples.

**Architecture:** Reuse the immutable FDIC original-document archive, pypdf for bounded PDF inspection, and pdfminer.six for visible table geometry and Form XObjects. A strict primary-statement parser binds amounts to the actual cover period, table heading, disclosed unit, comparative year, page and original checksum. A separate eligibility function requires independently verified public availability of the same document version; attachment creation or PWS submission time cannot satisfy it. Acquire all annual candidates in the frozen research window from the official index, keeping rejected/mislabelled documents in the audit.

**Tech Stack:** Existing Python 3.12, pypdf 6.20.0, pdfminer.six 20260107, Decimal, existing bounded httpx and secure evidence stores, pytest, Ruff. Poppler is an independent acceptance tool, not a production dependency.

## Global constraints

- Preserve dirty worktree and existing frozen v1 factors, trials, Judge thresholds, holdouts and strategies.
- No financial value from an LLM, missing-as-zero fill, inferred submission timezone, current revised value attached to an older timestamp, or implicit preference for a profitable candidate.
- Extract annual bank assets, total liabilities, total shareholders' equity, total net income and common-attributable income when explicitly disclosed. These are distinct fields; total equity is not automatically common book equity.
- Do not infer the actual report year from `instFyEndDte`: it is metadata, not verified PDF period authority. Never parse a 10-Q as a 10-K just because the API form label says annual.
- Publication eligibility and numeric parsing are separate. No original-publication proof means no historical factor admission, even when all numeric checks pass.
- User credentials stay private. Recheck the existing FDIC raw-storage/research grant before acquisition and publication.

## Task 1: exact annual primary-statement parser

**Files:** Create `backend/src/us_stock_quant/infrastructure/fdic_annual_financial_v2.py`, `backend/tests/infrastructure/test_fdic_annual_financial_v2.py`; add the PDF dependency to `backend/pyproject.toml`.

**Interfaces:** `parse_fdic_annual_financials(original: FdicSecuritiesOriginal) -> FdicAnnualFinancials`. Its immutable facts have field, period start/end, USD Decimal amount, disclosed USD scale, PDF page, source checksum and document checksum. It never emits a publication timestamp.

- [x] Add tests for comparative-year columns, USD thousands/millions, negative amounts, duplicate consistent income rows, missing/ambiguous fields, wrong cover year/form/bank, note subtotals versus primary statements and tampered source.
- [x] Run `backend/.venv/bin/pytest backend/tests/infrastructure/test_fdic_annual_financial_v2.py -q`; verify a missing-module failure before implementation.
- [x] Implement bounded pypdf extraction and strict annual cover/primary-statement recognition. Parse monetary values using Decimal; require table-year columns to agree with the cover and an accounting equality at disclosed precision. Real SBNY legacy Form-XObject failures led to red regression tests and a mature pdfminer geometry adapter, not relaxed financial checks.

```python
assert annual.report_period_end.year == 2022
assert annual.point_in_time_qualified is False
assert {fact.field for fact in annual.facts} >= {"Assets", "StockholdersEquity", "NetIncomeLoss"}
assert all(fact.pdf_page > 0 and fact.source_checksum == original.content_checksum for fact in annual.facts)
```

- [x] Run focused tests and verify both already archived real 2022 originals; visually check newly relied-on statement pages using Poppler. Independently compare every extracted amount against Poppler: 16 reports, 32 pages, 177 exact matches.

## Task 2: official annual index and historical acquisition

**Files:** Extend `backend/src/us_stock_quant/infrastructure/fdic_securities_originals_v2.py`; create `backend/src/us_stock_quant/application/fdic_annual_history_v2.py`, `scripts/backfill-fdic-annual-financials-v2.py`, and focused application tests.

**Interfaces:** Provider `annual_index(reference) -> FdicAnnualIndex` preserves original index bytes and lists public original annual candidates. Application takes the existing grant, original store and an explicit year window. Candidate PDF cover, not an index field, determines the report period. Result includes accepted years, original receipts and safe failure reasons.

- [x] Add failing tests for wrong certificate, duplicate filing identity, changed grant and missing annual years; add regression coverage for API year/form mismatch, a retained bad candidate and grant revocation during download.
- [x] Implement bounded official-only index acquisition, original-document archival/reuse, cover verification and an immutable summary of source hashes, parsed facts, missing years and rejected candidates. No revision selection by profitability or last row.
- [x] Run `backend/.venv/bin/python scripts/backfill-fdic-annual-financials-v2.py --runtime /Users/weiyuan/jinrong/us-stock-quant/runtime --start-year 2015 --end-year 2022` under the confirmed grant; independently reload originals and rerun the parser to verify the summary. Final v2.3 receipt: `fdic-annual-history-v2/ca8d236c676cd585b4667dc0de5da70cefea2b1adb451ab65d8a5376206fb126`. The stricter header-boundary regression also passes all real originals without reducing coverage.

## Task 3: publication eligibility and acceptance

**Files:** Create `backend/src/us_stock_quant/application/fdic_financial_eligibility_v2.py`, `backend/tests/application/test_fdic_financial_eligibility_v2.py`; update `docs/bank-factor-source-audit-2026-10-09.md`.

**Interfaces:** `eligible_fdic_financials(annual, *, original, decision_at, publication_evidence)` independently rebuilds the financial projection and checks source-version-bound availability. The implemented evidence kind is actual public-document observation, which is not historical first publication and cannot be backdated to comparative years. No verified historical-release adapter is claimed.

- [x] Write failing tests for absent proof, observation after the decision, wrong version, forged/backdated observation, naive time, changed facts and qualification flags. Verify comparative figures share the actual observation, not their fiscal year.
- [x] Implement explicit admission checks. Do not use a candidate date derived from a filing deadline, PWS submission string or attachment creation as a verified public date.
- [ ] Obtain independently verifiable historical release/version evidence and implement a tested historical-release adapter. The current official metadata exposes creation/update dates, not an independently verified original public-release audit; current observation does not cover the historical backtest window.
- [x] Run affected parser/archive/eligibility and existing financial-v2 tests, Ruff, `git diff --check`, real archive reload and local web/API health checks. Final related backend suite: 193 passed, 4 existing NumPy/calendar deprecation warnings; dependency check passes. No full-repository/GitHub CI claim. Record exact acquisition coverage, actual unresolved source limitations and current factor batch counts. Do not call numeric extraction a completed Judge/backtest or strategy promotion.

## Primary references inspected

- https://github.com/py-pdf/pypdf/blob/main/docs/user/extract-text.md (layout extraction and PDF limits)
- https://pypi.org/project/pypdf/ (6.20.0 official release)
- https://pypi.org/project/pdfminer.six/ (pure-Python MIT layout parser; pinned 20260107)
- https://securitiesfilings.fdicconnect.fdic.gov/ (original reports and posting policy)
- https://www.fdic.gov/news/financial-institution-letters/2011/electronic-filing-banks-reporting-fdic-under-securities (electronic filing process; deemed filing is not itself first-public evidence)
