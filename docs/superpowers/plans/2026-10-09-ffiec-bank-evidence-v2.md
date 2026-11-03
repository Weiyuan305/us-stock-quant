# FFIEC bank evidence v2 implementation plan

> **For agentic workers:** Use superpowers:executing-plans inline. Main agent owns implementation and acceptance; no delegation or Git publication is requested.

**Goal:** Acquire and independently verify real FRC/SBNY Call Report evidence without converting current revised financials into historical point-in-time facts.

**Architecture:** Extend the existing authenticated FFIEC client with bounded raw responses. Validate bank identity against the period's official reporter panel and XBRL contexts, preserve raw submission timestamps, and publish immutable content-addressed receipts. A command uses the already configured Keychain credential and existing bank-report authorization, with no credentials in receipts or output.

**Tech Stack:** Python 3.12, httpx, bounded stdlib ElementTree with DTD/entity rejection (the existing SEC parser convention), existing secure evidence-store filesystem helpers, pytest.

## Global constraints

- No demo values, automatic trading, changes to v1 formulas, Judge thresholds, trial history, or holdouts.
- No historical availability inferred from period end, download time, or an unspecified-timezone submission timestamp.
- Public PWS facsimiles have no documented revision selector; archive as current-vintage evidence, not original-vintage proof.
- Preserve existing dirty worktree changes; no commit/push/package in this operation.
- Only official FFIEC HTTPS endpoints; at least 1.5 seconds between live requests; bounded response sizes.

## Task 1: capture and validate official bank responses

**Files:** Modify `backend/src/us_stock_quant/infrastructure/ffiec_pws_provider.py`; create `backend/src/us_stock_quant/infrastructure/ffiec_bank_evidence_v2.py`; test `backend/tests/infrastructure/test_ffiec_bank_evidence_v2.py`.

**Interfaces:** `FfiecPublicResponse(endpoint: str, parameters: tuple[tuple[str, str], ...], raw: bytes)`; client `reporter_panel_response(period)`, `submission_response(period, last_update)`, `facsimile_response(period, fdic_cert)`; `build_ffiec_bank_evidence(reference, period, panel, submissions, facsimile, observed_at=...)`.

- [x] Write failing tests for base64 JSON, official identity and quarter checks, absent or ambiguous submission records, entity mismatch, malformed/oversized XML, and immutable PIT=false.
- [x] Run `backend/.venv/bin/pytest backend/tests/infrastructure/test_ffiec_bank_evidence_v2.py -q`; expect missing module initially.
- [x] Add bounded raw response retrieval; retain existing connectivity APIs. Decode only validated base64 and use bounded XML with DTD/entity rejection. Require one matching certificate/RSSD/location and one report context period; preserve raw timestamp without assigning a timezone.

```python
assert evidence.id_rssd == 2942690
assert evidence.submitted_at_raw == "2/28/2023 1:12:02 PM"
assert evidence.point_in_time_qualified is False
assert evidence.first_public_at is None
```

- [x] Run new tests plus existing `test_ffiec_pws_provider.py`; expect all pass.

## Task 2: immutable archival and real acceptance command

**Files:** Extend the new evidence module with `FfiecBankEvidenceStore`; create `backend/src/us_stock_quant/application/ffiec_archive_v2.py`, `scripts/backfill-ffiec-bank-evidence-v2.py`, and `backend/tests/application/test_ffiec_archive_v2.py`; update `docs/bank-factor-source-audit-2026-10-09.md`.

**Interfaces:** Store `publish(evidence, authority_checksum=..., allow_raw_storage=True) -> Path`, `load(checksum) -> evidence`, and `verify(evidence, authority_checksum=...) -> Path`. Application `archive_ffiec_bank_period(onboarding, provider, store, references, period, now=...)` verifies the existing bank-report grant before request and before publication.

- [x] Write failing tests for no-grant/no-request, changed grant/no-publication, repeated archive idempotence, raw/manifest/XML tampering, symlinks, and no credentials in receipts.
- [x] Run focused tests; expect missing archive/store initially.
- [x] Publish four files (panel, submission metadata, raw facsimile JSON, decoded XML) plus a strict manifest using existing secure atomic-write helpers. Content checksum binds identity, period, endpoint parameters, hashes, submission timestamp, and qualification flags; re-validate raw input on load.
- [x] Add a command requiring runtime and explicit quarter; read provider configuration and Keychain inside the process, never emit credential values. Reuse the verified FDIC bank-report grant and record FFIEC as the acquisition source, without inventing a new user attestation.

```sh
backend/.venv/bin/python scripts/backfill-ffiec-bank-evidence-v2.py --runtime /Users/weiyuan/jinrong/us-stock-quant/runtime --period 2022-12-31
```

- [x] Run unit/integration tests and Ruff; run the command against real FFIEC for FRC/SBNY, reload and verify receipts, inspect actual XML metadata and revision evidence. Check the existing web service remains healthy.
- [x] Record exact receipts, raw hashes, identity/time evidence and remaining qualification gaps. If current-vintage PWS cannot establish original availability, pursue official FDIC securities filings and do not promote these raw receipts into the factor panel.

## Completion evidence

Success is real downloadable, validated and durable bank evidence plus accurate qualification status. It is not a claim that the ten-factor batch passed or that today's strategy is capital-ready. Any remaining historical-vintage gaps must be reported with demonstrated evidence.

## Follow-on found during real acceptance: FDIC original annual reports

The official public site exposes `/api/instflng/{filing_id}` and `/api/instflng/{filing_id}/attachment/{attachment_id}`. FRC filing 11265 and SBNY 11266 contain original 2022 10-K PDFs with timezone-aware attachment creation/update metadata. Unlike PWS submission strings, these preserve an identifiable filed document. They are not yet parsed/reconciled factor inputs.

**Files:** Create `backend/src/us_stock_quant/infrastructure/fdic_securities_originals_v2.py`, `backend/tests/infrastructure/test_fdic_securities_originals_v2.py`, and `scripts/archive-fdic-securities-original-v2.py`.

- [x] Write failing tests for identity/filing/attachment mismatch, confidential or non-original attachments, non-PDF responses, missing timezone, storage authorization, idempotence and tampering.
- [x] Implement a bounded official-only client and immutable receipt using the same secure filesystem primitives. Preserve raw metadata, original PDF, original/amended marker and full timezone-aware metadata. Do not infer a 10-Q report quarter from the fiscal-year-end field.
- [x] Run focused tests and the explicit original-archive command for each bank; reload and verify every stored byte.

```sh
backend/.venv/bin/python scripts/archive-fdic-securities-original-v2.py --runtime /Users/weiyuan/jinrong/us-stock-quant/runtime --ticker FRC --filing-id 11265
backend/.venv/bin/python scripts/archive-fdic-securities-original-v2.py --runtime /Users/weiyuan/jinrong/us-stock-quant/runtime --ticker SBNY --filing-id 11266
```

- [x] Update the source audit with receipts and distinguish archived original documents from fully reconciled historical financial factor inputs. No new promotion or Judge result is implied.

## Execution evidence

Real acquisition archived five consecutive quarters for both banks (10 reports, 17,127 XBRL fields) and the two original 2022 annual-report PDFs. All 12 receipts were independently loaded and validated again after the final parser changes. Current-vintage Call Report assets match BankFind after exact unit conversion in all 10 samples; original annual-report values retain their own disclosure precision and version times.

Self-review added red-then-green regressions for duplicate JSON keys, floating-point identity coercion, and numeric qualification flags masquerading as booleans. Related backend tests: 92 passed, four pre-existing NumPy/exchange-calendars deprecation warnings. Scoped Ruff and `git diff --check` passed. The running web service and FFIEC configuration read returned 200. No frontend change, macOS build, model call, Git publication, new factor trial, Judge verdict, or strategy promotion occurred.

This plan's archival scope is complete. Original-report financial-field extraction, disclosure precision, public-availability/version rules, full historical-panel integration and the pre-registered Judge remain separate unfinished work; PIT qualification stays false. See `docs/bank-factor-source-audit-2026-10-09.md` for exact receipts and evidence boundaries.
