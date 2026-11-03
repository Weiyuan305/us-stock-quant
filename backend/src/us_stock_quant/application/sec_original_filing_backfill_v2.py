"""Snapshot-bound, restartable historical SEC original-filing evidence batch.

This is an evidence acquisition step, not a factor qualification or a trading
signal.  The caller must first validate the LIVE snapshot and its sec_facts
file; this module freezes the exact requested filings and archives their raw
source lineage in a separate immutable bundle.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import pandas as pd

from us_stock_quant.application.sec_original_filing_acquisition_v2 import (
    ArchivedOriginalFilingV2,
)
from us_stock_quant.infrastructure.sec_evidence_store import (
    _canonical,
    _cleanup,
    _fsync_directory,
    _read,
    _require_directory,
    _secure_directory,
    _write,
)
from us_stock_quant.infrastructure.sec_filing_shares_v2 import CollectedFilingShares

_CHECKSUM = re.compile(r"[0-9a-f]{64}\Z")
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}\Z")
_FORMAL_FORMS = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A", "40-F", "40-F/A"})


@dataclass(frozen=True, slots=True)
class OriginalFilingRequest:
    ticker: str
    cik: int
    accession: str
    filing_date: date
    form: str


@dataclass(frozen=True, slots=True)
class OriginalFilingPlan:
    snapshot_id: str
    snapshot_checksum: str
    facts_checksum: str
    tickers: tuple[str, ...]
    start: date
    end: date
    filings: tuple[OriginalFilingRequest, ...]


def plan_original_filings(
    facts: pd.DataFrame,
    *,
    snapshot_id: str,
    snapshot_checksum: str,
    facts_checksum: str,
    tickers: tuple[str, ...],
    start: date,
    end: date,
) -> OriginalFilingPlan:
    if (
        type(snapshot_id) is not str
        or not re.fullmatch(r"live-[A-Za-z0-9-]{8,100}", snapshot_id)
        or any(
            type(value) is not str or _CHECKSUM.fullmatch(value) is None
            for value in (snapshot_checksum, facts_checksum)
        )
        or type(start) is not date
        or type(end) is not date
        or start > end
        or not tickers
        or any(
            type(ticker) is not str or re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,12}", ticker) is None
            for ticker in tickers
        )
        or len(set(tickers)) != len(tickers)
    ):
        raise ValueError("SEC original-filing backfill plan identity is invalid")
    required = {"ticker", "cik", "accession", "form", "filing_date"}
    if not isinstance(facts, pd.DataFrame) or not required <= set(facts):
        raise ValueError("SEC original-filing source facts are invalid")
    selected = facts.loc[facts["ticker"].isin(tickers)].copy()
    if selected.empty:
        raise ValueError("SEC original-filing backfill has no selected filings")
    selected["filing_date"] = pd.to_datetime(selected["filing_date"], errors="raise").dt.date
    formal = selected["form"].isin(_FORMAL_FORMS)
    if (
        selected.loc[formal, "accession"].isna().any()
        or selected.loc[formal, "cik"].isna().any()
        or selected.loc[formal, "filing_date"].isna().any()
    ):
        raise ValueError("SEC original-filing accession identity is ambiguous")
    selected = selected.loc[selected["filing_date"].between(start, end) & formal]
    if selected.empty or set(tickers) - set(selected["ticker"]):
        raise ValueError("SEC original-filing backfill has missing ticker coverage")
    rows: list[OriginalFilingRequest] = []
    for (ticker, accession), group in selected.groupby(["ticker", "accession"], sort=True):
        if (
            type(ticker) is not str
            or type(accession) is not str
            or _ACCESSION.fullmatch(accession) is None
            or group["cik"].isna().any()
            or group["cik"].nunique() != 1
            or group["form"].nunique() != 1
            or group["filing_date"].nunique() != 1
        ):
            raise ValueError("SEC original-filing accession identity is ambiguous")
        raw_cik = group["cik"].iloc[0]
        if isinstance(raw_cik, bool) or int(raw_cik) <= 0 or float(raw_cik) != int(raw_cik):
            raise ValueError("SEC original-filing accession identity is ambiguous")
        rows.append(
            OriginalFilingRequest(
                ticker=ticker,
                cik=int(raw_cik),
                accession=accession,
                filing_date=group["filing_date"].iloc[0],
                form=group["form"].iloc[0],
            )
        )
    rows.sort(key=lambda item: (item.filing_date, item.ticker, item.accession))
    return OriginalFilingPlan(
        snapshot_id,
        snapshot_checksum,
        facts_checksum,
        tuple(sorted(tickers)),
        start,
        end,
        tuple(rows),
    )


class _Acquisition(Protocol):
    def reuse_or_collect(
        self, *, cik: int, accession: str, filing_date: date
    ) -> ArchivedOriginalFilingV2: ...

    def current_authority_checksum(self) -> str: ...


class _Archive(Protocol):
    def verify(self, relative: Path) -> CollectedFilingShares: ...


class SecOriginalFilingBackfillV2:
    def __init__(self, runtime_root: Path, acquisition: _Acquisition, archive: _Archive) -> None:
        self.runtime_root = _secure_directory(runtime_root)
        self.root = _secure_directory(self.runtime_root / "sec-filing-backfills-v2")
        self.acquisition = acquisition
        self.archive = archive

    def run(self, plan: OriginalFilingPlan) -> Path:
        if not isinstance(plan, OriginalFilingPlan) or not plan.filings:
            raise ValueError("SEC original-filing backfill plan is invalid")
        entries: list[dict[str, object]] = []
        authority_checksum: str | None = None
        for request in plan.filings:
            archived = self.acquisition.reuse_or_collect(
                cik=request.cik,
                accession=request.accession,
                filing_date=request.filing_date,
            )
            evidence = archived.collected.evidence
            if (
                evidence.cik != request.cik
                or evidence.accession != request.accession
                or archived.collected.filing_date != request.filing_date
                or archived.collected.form != request.form
            ):
                raise ValueError("SEC original filing disagrees with frozen source plan")
            if authority_checksum is None:
                authority_checksum = archived.authority_document_checksum
            elif archived.authority_document_checksum != authority_checksum:
                raise PermissionError("SEC original-filing authority changed during backfill")
            entries.append(
                {
                    "ticker": request.ticker,
                    "cik": request.cik,
                    "accession": request.accession,
                    "filing_date": request.filing_date.isoformat(),
                    "form": request.form,
                    "accepted_at": evidence.accepted_at.isoformat(),
                    "source_sha256": evidence.source_sha256,
                    "archive": str(archived.archive_relative),
                }
            )
        if self.acquisition.current_authority_checksum() != authority_checksum:
            raise PermissionError("SEC original-filing authority changed during backfill")
        manifest = {
            "schema_version": 1,
            "snapshot_id": plan.snapshot_id,
            "snapshot_checksum": plan.snapshot_checksum,
            "facts_checksum": plan.facts_checksum,
            "tickers": list(plan.tickers),
            "start": plan.start.isoformat(),
            "end": plan.end.isoformat(),
            "authority_document_checksum": authority_checksum,
            "filings": entries,
        }
        digest = hashlib.sha256(_canonical(manifest)).hexdigest()
        relative = Path("sec-filing-backfills-v2") / digest
        destination = self.runtime_root / relative
        if destination.exists() or destination.is_symlink():
            self.verify(relative, plan)
            return relative
        staging = self.root / f".{digest}.staging-{uuid4().hex}"
        os.mkdir(staging, 0o700)
        try:
            _write(staging / "manifest.json", _canonical(manifest))
            _fsync_directory(staging)
            if self.acquisition.current_authority_checksum() != authority_checksum:
                raise PermissionError("SEC original-filing authority changed before publication")
            os.replace(staging, destination)
            _fsync_directory(self.root)
        finally:
            if staging.exists():
                _cleanup(staging)
        self.verify(relative, plan)
        return relative

    def verify(self, relative: Path, plan: OriginalFilingPlan) -> dict[str, object]:
        if (
            not isinstance(relative, Path)
            or len(relative.parts) != 2
            or relative.parts[0] != "sec-filing-backfills-v2"
            or _CHECKSUM.fullmatch(relative.parts[1]) is None
            or not isinstance(plan, OriginalFilingPlan)
        ):
            raise ValueError("SEC original-filing backfill integrity failed")
        try:
            folder = self.runtime_root / relative
            _require_directory(folder)
            if {item.name for item in folder.iterdir()} != {"manifest.json"}:
                raise ValueError("unexpected backfill files")
            manifest = json.loads(_read(folder / "manifest.json", 16 * 1024 * 1024))
            if (
                not isinstance(manifest, dict)
                or set(manifest)
                != {
                    "schema_version",
                    "snapshot_id",
                    "snapshot_checksum",
                    "facts_checksum",
                    "tickers",
                    "start",
                    "end",
                    "authority_document_checksum",
                    "filings",
                }
                or manifest["schema_version"] != 1
                or hashlib.sha256(_canonical(manifest)).hexdigest() != relative.parts[1]
                or manifest["snapshot_id"] != plan.snapshot_id
                or manifest["snapshot_checksum"] != plan.snapshot_checksum
                or manifest["facts_checksum"] != plan.facts_checksum
                or manifest["tickers"] != list(plan.tickers)
                or manifest["start"] != plan.start.isoformat()
                or manifest["end"] != plan.end.isoformat()
                or not isinstance(manifest["authority_document_checksum"], str)
                or _CHECKSUM.fullmatch(manifest["authority_document_checksum"]) is None
                or not isinstance(manifest["filings"], list)
                or len(manifest["filings"]) != len(plan.filings)
            ):
                raise ValueError("backfill manifest identity mismatch")
            for request, entry in zip(plan.filings, manifest["filings"], strict=True):
                if not isinstance(entry, dict) or set(entry) != {
                    "ticker",
                    "cik",
                    "accession",
                    "filing_date",
                    "form",
                    "accepted_at",
                    "source_sha256",
                    "archive",
                }:
                    raise ValueError("backfill entry identity mismatch")
                if (
                    entry["ticker"] != request.ticker
                    or entry["cik"] != request.cik
                    or entry["accession"] != request.accession
                    or entry["filing_date"] != request.filing_date.isoformat()
                    or entry["form"] != request.form
                ):
                    raise ValueError("backfill entry identity mismatch")
                collected = self.archive.verify(Path(entry["archive"]))
                evidence = collected.evidence
                if (
                    evidence.cik != request.cik
                    or evidence.accession != request.accession
                    or evidence.accepted_at.isoformat() != entry["accepted_at"]
                    or evidence.source_sha256 != entry["source_sha256"]
                    or collected.filing_date != request.filing_date
                ):
                    raise ValueError("backfill source evidence mismatch")
        except (OSError, TypeError, KeyError, ValueError, json.JSONDecodeError) as error:
            raise ValueError("SEC original-filing backfill integrity failed") from error
        return manifest


__all__ = [
    "OriginalFilingPlan",
    "OriginalFilingRequest",
    "SecOriginalFilingBackfillV2",
    "plan_original_filings",
]
