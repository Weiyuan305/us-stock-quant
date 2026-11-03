from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from us_stock_quant.application.sec_original_filing_backfill_v2 import (
    SecOriginalFilingBackfillV2,
    plan_original_filings,
)


def _facts() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ticker": "JPM",
                "cik": 19617,
                "accession": "0000019617-25-000270",
                "form": "10-K",
                "filing_date": date(2025, 2, 14),
                "tag": "NetIncomeLoss",
            },
            {
                "ticker": "JPM",
                "cik": 19617,
                "accession": "0000019617-25-000270",
                "form": "10-K",
                "filing_date": date(2025, 2, 14),
                "tag": "StockholdersEquity",
            },
            {
                "ticker": "JPM",
                "cik": 19617,
                "accession": "0001628280-26-008131",
                "form": "10-K",
                "filing_date": date(2026, 2, 13),
                "tag": "NetIncomeLoss",
            },
            {
                "ticker": "JPM",
                "cik": 19617,
                "accession": "0001628280-26-008131",
                "form": "10-K",
                "filing_date": date(2026, 2, 13),
                "tag": "Assets",
            },
            {
                "ticker": "BAC",
                "cik": 70858,
                "accession": "0000070858-26-000001",
                "form": "10-K",
                "filing_date": date(2026, 2, 20),
                "tag": "Assets",
            },
        ]
    )


def test_original_filing_plan_is_bound_to_frozen_snapshot_and_deduplicates_facts() -> None:
    plan = plan_original_filings(
        _facts(),
        snapshot_id="live-2026-09-04-example",
        snapshot_checksum="a" * 64,
        facts_checksum="b" * 64,
        tickers=("JPM",),
        start=date(2025, 1, 1),
        end=date(2026, 2, 18),
    )

    assert [(item.cik, item.accession) for item in plan.filings] == [
        (19617, "0000019617-25-000270"),
        (19617, "0001628280-26-008131"),
    ]
    assert plan.snapshot_checksum == "a" * 64
    assert plan.facts_checksum == "b" * 64


def test_original_filing_plan_fails_closed_on_ambiguous_identity() -> None:
    facts = _facts()
    facts.loc[1, "cik"] = 1234
    with pytest.raises(ValueError, match="identity"):
        plan_original_filings(
            facts,
            snapshot_id="live-2026-09-04-example",
            snapshot_checksum="a" * 64,
            facts_checksum="b" * 64,
            tickers=("JPM",),
            start=date(2025, 1, 1),
            end=date(2026, 2, 18),
        )


def test_original_filing_plan_does_not_drop_missing_accession_silently() -> None:
    facts = _facts()
    facts.loc[0, "accession"] = None
    with pytest.raises(ValueError, match="identity"):
        plan_original_filings(
            facts,
            snapshot_id="live-2026-09-04-example",
            snapshot_checksum="a" * 64,
            facts_checksum="b" * 64,
            tickers=("JPM",),
            start=date(2025, 1, 1),
            end=date(2026, 2, 18),
        )


class _Acquisition:
    def __init__(self) -> None:
        self.calls: list[tuple[int, str]] = []

    def reuse_or_collect(self, *, cik: int, accession: str, filing_date: date):  # type: ignore[no-untyped-def]
        self.calls.append((cik, accession))
        assert filing_date in {date(2025, 2, 14), date(2026, 2, 13)}
        return SimpleNamespace(
            collected=SimpleNamespace(
                form="10-K",
                filing_date=filing_date,
                evidence=SimpleNamespace(
                    cik=cik,
                    accession=accession,
                    accepted_at=datetime(2025 if "-25-" in accession else 2026, 2, 14, tzinfo=UTC),
                    source_sha256="c" * 64,
                    facts=(1,),
                ),
            ),
            archive_relative=Path("sec-filing-shares-v2")
            / ("d" * 64 if "-25-" in accession else "e" * 64),
            authority_document_checksum="f" * 64,
        )

    def current_authority_checksum(self) -> str:
        return "f" * 64


class _Archive:
    def verify(self, relative: Path):  # type: ignore[no-untyped-def]
        accession = "0000019617-25-000270" if relative.name == "d" * 64 else "0001628280-26-008131"
        return SimpleNamespace(
            filing_date=date(2025, 2, 14) if "-25-" in accession else date(2026, 2, 13),
            evidence=SimpleNamespace(
                cik=19617,
                accession=accession,
                accepted_at=datetime(2025 if "-25-" in accession else 2026, 2, 14, tzinfo=UTC),
                source_sha256="c" * 64,
                facts=(1,),
            ),
        )


def test_backfill_publishes_and_verifies_snapshot_bound_immutable_bundle(tmp_path) -> None:  # type: ignore[no-untyped-def]
    plan = plan_original_filings(
        _facts(),
        snapshot_id="live-2026-09-04-example",
        snapshot_checksum="a" * 64,
        facts_checksum="b" * 64,
        tickers=("JPM",),
        start=date(2025, 1, 1),
        end=date(2026, 2, 18),
    )
    acquisition = _Acquisition()
    backfill = SecOriginalFilingBackfillV2(tmp_path, acquisition, _Archive())

    relative = backfill.run(plan)
    manifest = backfill.verify(relative, plan)

    assert len(manifest["filings"]) == 2
    assert manifest["snapshot_checksum"] == "a" * 64
    assert manifest["facts_checksum"] == "b" * 64
    assert acquisition.calls == [(item.cik, item.accession) for item in plan.filings]
    assert backfill.run(plan) == relative

    (tmp_path / relative / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="integrity"):
        backfill.verify(relative, plan)


def test_backfill_uses_sec_filing_date_when_utc_acceptance_is_next_day(tmp_path) -> None:  # type: ignore[no-untyped-def]
    plan = plan_original_filings(
        _facts(),
        snapshot_id="live-2026-09-04-example",
        snapshot_checksum="a" * 64,
        facts_checksum="b" * 64,
        tickers=("JPM",),
        start=date(2025, 2, 14),
        end=date(2025, 2, 14),
    )

    class AfterMidnight(_Acquisition):
        def reuse_or_collect(self, *, cik: int, accession: str, filing_date: date):  # type: ignore[no-untyped-def]
            archived = super().reuse_or_collect(
                cik=cik, accession=accession, filing_date=filing_date
            )
            archived.collected.evidence.accepted_at = datetime(2025, 2, 15, 0, 8, tzinfo=UTC)
            return archived

    class AfterMidnightArchive(_Archive):
        def verify(self, relative: Path):  # type: ignore[no-untyped-def]
            collected = super().verify(relative)
            collected.evidence.accepted_at = datetime(2025, 2, 15, 0, 8, tzinfo=UTC)
            collected.filing_date = date(2025, 2, 14)
            return collected

    backfill = SecOriginalFilingBackfillV2(tmp_path, AfterMidnight(), AfterMidnightArchive())
    assert backfill.run(plan).parent.name == "sec-filing-backfills-v2"


def test_backfill_does_not_publish_if_authority_changes_after_collection(tmp_path) -> None:  # type: ignore[no-untyped-def]
    plan = plan_original_filings(
        _facts(),
        snapshot_id="live-2026-09-04-example",
        snapshot_checksum="a" * 64,
        facts_checksum="b" * 64,
        tickers=("JPM",),
        start=date(2025, 1, 1),
        end=date(2026, 2, 18),
    )

    class Revoked(_Acquisition):
        def current_authority_checksum(self) -> str:
            raise PermissionError("separate SEC original-filing authority is required")

    backfill = SecOriginalFilingBackfillV2(tmp_path, Revoked(), _Archive())
    with pytest.raises(PermissionError, match="authority"):
        backfill.run(plan)
    assert not list((tmp_path / "sec-filing-backfills-v2").iterdir())


def test_backfill_does_not_publish_if_authority_changes_while_staging(tmp_path) -> None:  # type: ignore[no-untyped-def]
    plan = plan_original_filings(
        _facts(),
        snapshot_id="live-2026-09-04-example",
        snapshot_checksum="a" * 64,
        facts_checksum="b" * 64,
        tickers=("JPM",),
        start=date(2025, 1, 1),
        end=date(2026, 2, 18),
    )

    class RevokedDuringStaging(_Acquisition):
        checks = 0

        def current_authority_checksum(self) -> str:
            self.checks += 1
            if self.checks == 2:
                raise PermissionError("separate SEC original-filing authority is required")
            return super().current_authority_checksum()

    backfill = SecOriginalFilingBackfillV2(tmp_path, RevokedDuringStaging(), _Archive())
    with pytest.raises(PermissionError, match="authority"):
        backfill.run(plan)
    assert not list((tmp_path / "sec-filing-backfills-v2").iterdir())
