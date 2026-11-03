from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from us_stock_quant.application.bank_reporting_sources_v2 import fdic_reporting_reference
from us_stock_quant.application.ffiec_archive_v2 import archive_ffiec_bank_period

NOW = datetime(2026, 10, 9, tzinfo=UTC)
PERIOD = date(2022, 12, 31)


class Onboarding:
    def __init__(self, expires=NOW + timedelta(days=1)):
        self.expires = expires
        self.checksum = "a" * 64

    def status(self):
        return (
            {
                "requirement_id": "fdic_bankfind/bank_call_reports",
                "provider": "fdic_bankfind",
                "confirmed_until": self.expires,
                "document_checksum": self.checksum,
                "permissions": ["historical_backtest", "raw_storage"],
            },
        )


def test_missing_grant_stops_before_any_network_or_storage() -> None:
    class Provider:
        def reporter_panel_response(self, *_):
            raise AssertionError("must not make a request")

    with pytest.raises(PermissionError):
        archive_ffiec_bank_period(
            onboarding=Onboarding(None),
            provider=Provider(),
            store=object(),
            references=(object(),),
            period=PERIOD,
            now=NOW,
        )


def test_grant_change_while_downloading_prevents_publication(monkeypatch) -> None:
    onboarding = Onboarding()

    class Provider:
        def reporter_panel_response(self, *_):
            return "panel"

        def submission_response(self, *_):
            return "submissions"

        def facsimile_response(self, *_):
            onboarding.checksum = "b" * 64
            return "facsimile"

    class Store:
        def publish(self, *_args, **_kwargs):
            raise AssertionError("must not publish after grant changed")

    monkeypatch.setattr(
        "us_stock_quant.application.ffiec_archive_v2.build_ffiec_bank_evidence",
        lambda *_a, **_k: "evidence",
    )
    ref = fdic_reporting_reference("SBNY")
    with pytest.raises(PermissionError, match="changed"):
        archive_ffiec_bank_period(
            onboarding=onboarding,
            provider=Provider(),
            store=Store(),
            references=(ref,),
            period=PERIOD,
            now=NOW,
            clock=lambda: NOW,
        )


def test_two_banks_share_panel_and_submission_response_and_verify_every_receipt(monkeypatch):
    calls = []

    class Provider:
        def reporter_panel_response(self, period):
            calls.append(("panel", period))
            return "panel"

        def submission_response(self, period, last):
            calls.append(("submissions", period, last))
            return "submissions"

        def facsimile_response(self, period, cert):
            calls.append(("facsimile", cert))
            return f"report-{cert}"

    class Store:
        def publish(self, bundle, *, authority_checksum, allow_raw_storage):
            assert authority_checksum == "a" * 64
            assert allow_raw_storage is True
            calls.append(("publish", bundle))
            return Path(bundle)

        def verify(self, bundle, *, authority_checksum):
            assert authority_checksum == "a" * 64
            calls.append(("verify", bundle))
            return Path(bundle)

    monkeypatch.setattr(
        "us_stock_quant.application.ffiec_archive_v2.build_ffiec_bank_evidence",
        lambda ref, period, panel, submissions, report, **kwargs: report,
    )
    refs = tuple(fdic_reporting_reference(ticker) for ticker in ("FRC", "SBNY"))
    receipts = archive_ffiec_bank_period(
        onboarding=Onboarding(),
        provider=Provider(),
        store=Store(),
        references=refs,
        period=PERIOD,
        now=NOW,
        clock=lambda: NOW,
    )
    assert receipts == (Path("report-59017"), Path("report-57053"))
    assert sum(item[0] == "panel" for item in calls) == 1
    assert sum(item[0] == "submissions" for item in calls) == 1
    assert sum(item[0] == "verify" for item in calls) == 2


def test_empty_reference_batch_does_not_issue_requests():
    with pytest.raises(ValueError, match="empty"):
        archive_ffiec_bank_period(
            onboarding=Onboarding(),
            provider=object(),
            store=object(),
            references=(),
            period=PERIOD,
            now=NOW,
        )


@pytest.mark.parametrize(
    "period,references",
    [
        (date(2022, 12, 30), (fdic_reporting_reference("SBNY"),)),
        (date(2027, 12, 31), (fdic_reporting_reference("SBNY"),)),
        (PERIOD, (object(),)),
        (PERIOD, (fdic_reporting_reference("SBNY"),) * 2),
    ],
)
def test_invalid_period_identity_or_duplicate_bank_stops_before_network(period, references):
    with pytest.raises(ValueError, match="FFIEC"):
        archive_ffiec_bank_period(
            onboarding=Onboarding(),
            provider=object(),
            store=object(),
            references=references,
            period=period,
            now=NOW,
        )
