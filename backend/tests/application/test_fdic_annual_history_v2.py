import json
from datetime import UTC, datetime

import pytest

from tests.infrastructure.test_fdic_annual_financial_v2 import source
from us_stock_quant.application.bank_reporting_sources_v2 import fdic_reporting_reference
from us_stock_quant.application.fdic_annual_history_v2 import (
    FdicAnnualHistoryStore,
    archive_fdic_annual_history,
)
from us_stock_quant.infrastructure.fdic_securities_originals_v2 import (
    FdicSecuritiesOriginalStore,
    parse_fdic_annual_index,
)

NOW = datetime(2026, 10, 9, tzinfo=UTC)
AUTHORITY = "a" * 64


class Onboarding:
    def __init__(self, checksums=(AUTHORITY,)):
        self.checksums = list(checksums)

    def status(self):
        checksum = self.checksums.pop(0) if len(self.checksums) > 1 else self.checksums[0]
        return [
            {
                "requirement_id": "fdic_bankfind/bank_call_reports",
                "provider": "fdic_bankfind",
                "confirmed_until": datetime(2027, 10, 9, tzinfo=UTC),
                "document_checksum": checksum,
                "permissions": ["historical_backtest", "raw_storage"],
            }
        ]


class Provider:
    def __init__(self):
        self.original = source()
        self.calls = []

    def annual_index(self, reference):
        self.calls.append("index")
        row = json.loads(self.original.metadata)
        row["instFlngEvtCausDttm"] = "2023-02-28"
        return parse_fdic_annual_index(reference, json.dumps([row]).encode())

    def acquire(self, reference, filing_id, *, observed_at):
        self.calls.append(filing_id)
        return self.original


def test_real_archive_parser_and_independent_summary_replay(tmp_path):
    original_store = FdicSecuritiesOriginalStore(tmp_path)
    history = FdicAnnualHistoryStore(tmp_path, original_store)
    receipt = archive_fdic_annual_history(
        onboarding=Onboarding(),
        provider=Provider(),
        original_store=original_store,
        history_store=history,
        references=(fdic_reporting_reference("FRC"),),
        start_year=2021,
        end_year=2022,
        now=NOW,
        clock=lambda: NOW,
    )
    payload = history.verify(receipt)
    assert payload["banks"][0]["accepted_years"] == [2022]
    assert payload["banks"][0]["missing_years"] == [2021]
    assert payload["banks"][0]["reports"][0]["financials"]["facts"]
    assert payload["point_in_time_qualified"] is False
    assert history.verify(receipt) == payload


def test_changed_authority_prevents_original_or_summary_publication(tmp_path):
    original_store = FdicSecuritiesOriginalStore(tmp_path)
    history = FdicAnnualHistoryStore(tmp_path, original_store)
    provider = Provider()
    with pytest.raises(PermissionError):
        archive_fdic_annual_history(
            onboarding=Onboarding((AUTHORITY, "b" * 64)),
            provider=provider,
            original_store=original_store,
            history_store=history,
            references=(fdic_reporting_reference("FRC"),),
            start_year=2022,
            end_year=2022,
            now=NOW,
            clock=lambda: NOW,
        )
    assert not list((tmp_path / "fdic-securities-evidence").iterdir())
    assert not list((tmp_path / "fdic-annual-history-v2").iterdir())


def test_summary_tampering_is_detected_on_independent_replay(tmp_path):
    originals = FdicSecuritiesOriginalStore(tmp_path)
    history = FdicAnnualHistoryStore(tmp_path, originals)
    receipt = archive_fdic_annual_history(
        onboarding=Onboarding(),
        provider=Provider(),
        original_store=originals,
        history_store=history,
        references=(fdic_reporting_reference("FRC"),),
        start_year=2022,
        end_year=2022,
        now=NOW,
        clock=lambda: NOW,
    )
    path = tmp_path / receipt / "manifest.json"
    payload = json.loads(path.read_bytes())
    payload["banks"][0]["reports"][0]["financials"]["facts"][0]["value"] = "0"
    path.write_bytes(json.dumps(payload).encode())
    with pytest.raises(ValueError, match="FDIC annual history"):
        history.verify(receipt)


@pytest.mark.parametrize("change", ["wrong_cert", "duplicate", "duplicate_json"])
def test_official_index_does_not_accept_ambiguous_bank_identity(change):
    row = json.loads(source().metadata)
    row["instFlngEvtCausDttm"] = "2023-02-28"
    if change == "wrong_cert":
        row["orgCertNum"] = 58264
    raw = json.dumps([row, row] if change == "duplicate" else [row]).encode()
    if change == "duplicate_json":
        raw = raw.replace(b'"orgCertNum": 59017', b'"orgCertNum": 58264,"orgCertNum": 59017')
    with pytest.raises(ValueError, match="FDIC annual index"):
        parse_fdic_annual_index(fdic_reporting_reference("FRC"), raw)


def test_api_annual_label_does_not_hide_a_quarterly_original(tmp_path):
    provider = Provider()
    provider.original = source(
        [
            ["FIRST REPUBLIC BANK", "FORM 10-Q", "For the quarter ended March 31, 2022"],
        ]
    )
    originals = FdicSecuritiesOriginalStore(tmp_path)
    history = FdicAnnualHistoryStore(tmp_path, originals)
    receipt = archive_fdic_annual_history(
        onboarding=Onboarding(),
        provider=provider,
        original_store=originals,
        history_store=history,
        references=(fdic_reporting_reference("FRC"),),
        start_year=2022,
        end_year=2022,
        now=NOW,
        clock=lambda: NOW,
    )
    bank = history.verify(receipt)["banks"][0]
    assert bank["accepted_years"] == []
    assert bank["missing_years"] == [2022]
    assert bank["reports"][0]["state"] == "blocked"
    assert bank["reports"][0]["filing_id"] == provider.original.filing_id
    assert "financials" not in bank["reports"][0]


def test_grant_revoked_during_download_prevents_raw_publication(tmp_path):
    provider = Provider()
    originals = FdicSecuritiesOriginalStore(tmp_path)
    history = FdicAnnualHistoryStore(tmp_path, originals)
    with pytest.raises(PermissionError):
        archive_fdic_annual_history(
            onboarding=Onboarding((AUTHORITY, AUTHORITY, AUTHORITY, AUTHORITY, "b" * 64)),
            provider=provider,
            original_store=originals,
            history_store=history,
            references=(fdic_reporting_reference("FRC"),),
            start_year=2022,
            end_year=2022,
            now=NOW,
            clock=lambda: NOW,
        )
    assert provider.calls == ["index", 11265]
    assert not list(originals.root.iterdir())
    assert not list(history.root.iterdir())
