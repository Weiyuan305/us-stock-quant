from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.wikimedia_sp500_provider import (
    HttpWikimediaRevisionClient,
    WikimediaMemberExposure,
    WikimediaParsedRevision,
    WikimediaRevision,
    WikimediaRevisionRef,
    WikimediaSp500Provider,
    _ComponentLineage,
)

START = date(2024, 2, 29)
END = date(2024, 3, 18)
AS_OF = datetime(2024, 3, 20, 12, tzinfo=UTC)


class StubRevisionClient:
    def __init__(
        self,
        *,
        current_members: set[str],
        changes: tuple[tuple[date, str, str], ...],
        anchor_members: dict[date, set[str]],
        revision_id: int = 123456789,
        revision_timestamp: datetime = AS_OF,
    ) -> None:
        self.current_members = current_members
        self.changes = changes
        self.anchor_members = anchor_members
        self.revision_id = revision_id
        self.revision_timestamp = revision_timestamp
        self.anchor_exposures = {
            anchor: {
                ticker: WikimediaMemberExposure(
                    sector="Information Technology",
                    cik=1_000_000 + index,
                )
                for index, ticker in enumerate(sorted(members))
            }
            for anchor, members in anchor_members.items()
        }

    def revision_before(self, observed_at: datetime) -> WikimediaRevisionRef:
        return WikimediaRevisionRef(
            self.revision_id,
            self.revision_timestamp,
            "List of S&P 500 companies",
        )

    def parsed_revision(
        self,
        revision: WikimediaRevisionRef,
        observed_at: datetime,
    ) -> WikimediaParsedRevision:
        del observed_at
        return WikimediaParsedRevision(
            self.current_members,
            self.changes,
            b"revision-html",
            (
                WikimediaRevision(
                    revision.revision_id,
                    revision.revision_timestamp,
                    revision.page_title,
                    "a" * 64,
                ),
            ),
        )

    def anchor_revision_members(self, observed_at: datetime) -> set[str]:
        return self.anchor_members[observed_at.date()]

    def anchor_revision_exposures_many(
        self,
        observed_at: tuple[datetime, ...],
    ) -> dict[datetime, dict[str, WikimediaMemberExposure]]:
        return {item: self.anchor_exposures[item.date()] for item in observed_at}


@pytest.fixture
def provider() -> WikimediaSp500Provider:
    return WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"AAPL", "MSFT", "SMCI"},
            changes=((date(2024, 3, 18), "SMCI", "WHR"),),
            anchor_members={
                START: {"AAPL", "MSFT", "WHR"},
                END: {"AAPL", "MSFT", "SMCI"},
            },
        )
    )


def test_historical_membership_is_bound_to_revision_and_anchor_checksums(
    provider: WikimediaSp500Provider,
) -> None:
    evidence = provider.historical(START, END, AS_OF)

    assert evidence.revision_id == 123456789
    assert evidence.revision_timestamp <= AS_OF
    assert len(evidence.content_sha256) == 64
    assert evidence.license == "CC-BY-SA-4.0"
    assert evidence.membership[date(2024, 3, 18)] == {
        "AAPL",
        "MSFT",
        "SMCI",
    }
    assert set(evidence.anchor_checksums) == {START, END}
    assert evidence.exposures[START]["AAPL"].sector == "Information Technology"
    assert evidence.exposures[START]["AAPL"].cik is not None


def test_historical_membership_anchors_exposures_on_each_change_effective_session() -> None:
    changed_on = date(2024, 3, 18)
    client = StubRevisionClient(
        current_members={"AAPL", "MSFT", "SMCI"},
        changes=((changed_on, "SMCI", "WHR"),),
        anchor_members={
            START: {"AAPL", "MSFT", "WHR"},
            changed_on: {"AAPL", "MSFT", "SMCI"},
        },
    )

    evidence = WikimediaSp500Provider(revision_client=client).historical(
        START,
        END,
        AS_OF,
    )

    assert changed_on in evidence.anchor_checksums
    assert evidence.exposures[changed_on]["SMCI"].cik is not None
    assert "WHR" not in evidence.exposures[changed_on]


def test_month_internal_temporary_member_gets_interval_entry_and_exit_anchors() -> None:
    start = date(2024, 3, 1)
    entered_on = date(2024, 3, 5)
    exited_on = date(2024, 3, 15)
    end = date(2024, 3, 29)
    analysis_time = datetime(2024, 4, 2, 12, tzinfo=UTC)
    client = StubRevisionClient(
        current_members={"BASE"},
        changes=(
            (entered_on, "TEMP", None),
            (exited_on, None, "TEMP"),
        ),  # type: ignore[arg-type]
        anchor_members={
            start: {"BASE"},
            entered_on: {"BASE", "TEMP"},
            exited_on: {"BASE"},
        },
    )

    evidence = WikimediaSp500Provider(revision_client=client).historical(
        start,
        end,
        analysis_time,
    )

    assert set(evidence.exposures) == {start, entered_on, exited_on}
    assert evidence.exposures[entered_on]["TEMP"].cik is not None
    assert "TEMP" not in evidence.exposures[exited_on]


def test_historical_membership_anchor_queries_stop_at_exact_xnys_close() -> None:
    class TrackingStubRevisionClient(StubRevisionClient):
        def __init__(self) -> None:
            super().__init__(
                current_members={"AAPL"},
                changes=(),
                anchor_members={START: {"AAPL"}},
            )
            self.observed_at: list[datetime] = []

        def anchor_revision_members(self, observed_at: datetime) -> set[str]:
            self.observed_at.append(observed_at)
            return super().anchor_revision_members(observed_at)

    client = TrackingStubRevisionClient()

    WikimediaSp500Provider(revision_client=client).historical(START, END, AS_OF)

    assert client.observed_at == [TradingCalendar().session_close(START)]


def test_http_anchor_exposures_are_revision_pinned_and_include_sector_and_cik() -> None:
    anchor = datetime(2024, 3, 18, 23, 59, tzinfo=UTC)
    html = """
    <table><thead><tr><th>Symbol</th><th>GICS Sector</th><th>CIK</th></tr></thead>
    <tbody>
      <tr><td>AAPL</td><td>Information Technology</td><td>320193</td></tr>
      <tr><td>JPM</td><td>Financials</td><td>19617</td></tr>
    </tbody></table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["action"] == "query":
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "1": {
                                "title": "List of S&P 500 companies",
                                "revisions": [{"revid": 123, "timestamp": "2024-03-18T20:00:00Z"}],
                            }
                        }
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "parse": {
                    "title": "List of S&P 500 companies",
                    "text": {"*": html},
                }
            },
        )

    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(handler))

    exposures = client.anchor_revision_exposures_many((anchor,))

    assert exposures == {
        anchor: {
            "AAPL": WikimediaMemberExposure("Information Technology", 320193),
            "JPM": WikimediaMemberExposure("Financials", 19617),
        }
    }


def test_http_anchor_exposures_isolate_a_new_member_with_blank_classification() -> None:
    anchor = datetime(2017, 4, 4, 20, 0, tzinfo=UTC)
    html = """
    <table><thead><tr><th>Symbol</th><th>GICS Sector</th><th>CIK</th></tr></thead>
    <tbody>
      <tr><td>AAPL</td><td>Information Technology</td><td>320193</td></tr>
      <tr><td>DXC</td><td></td><td></td></tr>
    </tbody></table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["action"] == "query":
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "1": {
                                "title": "List of S&P 500 companies",
                                "revisions": [{"revid": 123, "timestamp": "2017-04-04T19:00:00Z"}],
                            }
                        }
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "parse": {
                    "title": "List of S&P 500 companies",
                    "text": {"*": html},
                }
            },
        )

    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(handler))

    exposures = client.anchor_revision_exposures_many((anchor,))

    assert exposures == {
        anchor: {"AAPL": WikimediaMemberExposure("Information Technology", 320193)}
    }


def test_historical_membership_preserves_partial_exposure_for_downstream_coverage_gate() -> None:
    client = StubRevisionClient(
        current_members={"AAPL", "MSFT"},
        changes=(),
        anchor_members={START: {"AAPL", "MSFT"}},
    )
    client.anchor_exposures[START].pop("MSFT")

    evidence = WikimediaSp500Provider(revision_client=client).historical(
        START,
        END,
        AS_OF,
    )

    assert set(evidence.exposures[START]) == {"AAPL"}


def test_selected_change_gap_fails_closed() -> None:
    provider_with_anchor_mismatch = WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"AAPL", "MSFT", "SMCI"},
            changes=((date(2024, 3, 18), "SMCI", "WHR"),),
            anchor_members={
                START: {"AAPL", "MSFT", "WHR", "MISSING"},
                END: {"AAPL", "MSFT", "SMCI"},
            },
        )
    )

    with pytest.raises(ProviderError) as captured:
        provider_with_anchor_mismatch.historical(START, END, AS_OF)

    assert captured.value.category == "point_in_time_incomplete"


def test_revision_later_than_as_of_fails_closed() -> None:
    provider = WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"AAPL", "MSFT", "SMCI"},
            changes=((date(2024, 3, 18), "SMCI", "WHR"),),
            anchor_members={START: {"AAPL", "MSFT", "WHR"}},
            revision_timestamp=datetime(2024, 3, 20, 12, 0, 1, tzinfo=UTC),
        )
    )

    with pytest.raises(ProviderError) as captured:
        provider.historical(START, END, AS_OF)

    assert captured.value.category == "point_in_time_incomplete"


def test_latest_revision_remains_effective_until_the_analysis_time() -> None:
    analysis_time = datetime(2024, 3, 21, 12, tzinfo=UTC)
    provider = WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"AAPL", "MSFT", "SMCI"},
            changes=((date(2024, 3, 18), "SMCI", "WHR"),),
            anchor_members={analysis_time.date(): {"AAPL", "MSFT", "SMCI"}},
            revision_timestamp=datetime(2024, 3, 20, 12, tzinfo=UTC),
        )
    )

    evidence = provider.historical(analysis_time.date(), analysis_time.date(), analysis_time)

    assert evidence.membership[analysis_time.date()] == {"AAPL", "MSFT", "SMCI"}


def test_historical_membership_uses_evidence_backed_supplemental_change() -> None:
    start = date(2017, 2, 28)
    end = date(2017, 3, 1)
    analysis_time = datetime(2017, 3, 2, 12, tzinfo=UTC)
    client = StubRevisionClient(
        current_members={"CBOE"},
        changes=(),
        anchor_members={start: {"CBOE"}, end: {"CBOE"}},
        revision_timestamp=datetime(2017, 3, 2, 11, tzinfo=UTC),
    )
    client.supplemental_membership_changes = lambda: ((date(2017, 3, 1), "CBOE", "PBI"),)
    provider = WikimediaSp500Provider(revision_client=client)

    evidence = provider.historical(start, end, analysis_time)

    assert evidence.membership[start] == {"PBI"}
    assert evidence.membership[date(2017, 3, 1)] == {"CBOE"}


def test_anchor_validation_accepts_exact_recorded_state_within_source_lag() -> None:
    start = date(2020, 6, 1)
    end = date(2020, 6, 30)
    analysis_time = datetime(2020, 7, 1, 12, tzinfo=UTC)
    provider = WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"BIO"},
            changes=((date(2020, 6, 22), "BIO", "ADS"),),
            anchor_members={
                start: {"ADS"},
                date(2020, 6, 22): {"ADS"},
                end: {"ADS"},
            },
            revision_timestamp=datetime(2020, 6, 30, 23, tzinfo=UTC),
        )
    )

    evidence = provider.historical(start, end, analysis_time)

    assert evidence.membership[date(2020, 6, 22)] == {"BIO"}


def test_anchor_validation_accepts_staged_next_day_recorded_replacement() -> None:
    anchor = date(2022, 10, 31)
    analysis_time = datetime(2022, 11, 2, 12, tzinfo=UTC)
    provider = WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"AAPL", "ACGL"},
            changes=((date(2022, 11, 1), "ACGL", "TWTR"),),
            anchor_members={anchor: {"AAPL"}},
            revision_timestamp=datetime(2022, 10, 31, 23, tzinfo=UTC),
        )
    )

    evidence = provider.historical(anchor, anchor, analysis_time)

    assert evidence.membership[anchor] == {"AAPL", "TWTR"}


def test_anchor_validation_accepts_staged_recent_recorded_replacement() -> None:
    start = date(2025, 11, 20)
    end = date(2025, 11, 30)
    analysis_time = datetime(2025, 12, 1, 12, tzinfo=UTC)
    provider = WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"AAPL", "SNDK"},
            changes=((date(2025, 11, 28), "SNDK", "IPG"),),
            anchor_members={
                start: {"AAPL", "IPG"},
                date(2025, 11, 28): {"AAPL"},
                end: {"AAPL"},
            },
            revision_timestamp=datetime(2025, 11, 30, 23, tzinfo=UTC),
        )
    )

    evidence = provider.historical(start, end, analysis_time)

    assert evidence.membership[date(2025, 11, 28)] == {"AAPL", "SNDK"}


def test_anchor_validation_accepts_isolated_revision_omission_between_matching_anchors() -> None:
    start = date(2024, 1, 2)
    changed_on = date(2024, 1, 16)
    end = date(2024, 1, 31)
    analysis_time = datetime(2024, 2, 1, 12, tzinfo=UTC)
    provider = WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"STABLE", "NEW"},
            changes=((changed_on, "NEW", "OLD"),),
            anchor_members={
                start: {"STABLE", "OLD"},
                changed_on: {"OLD"},
                end: {"STABLE", "NEW"},
            },
            revision_timestamp=datetime(2024, 1, 31, 23, tzinfo=UTC),
        )
    )

    evidence = provider.historical(start, end, analysis_time)

    assert evidence.membership[changed_on] == {"STABLE", "NEW"}
    assert changed_on in evidence.anchor_checksums


def test_http_revision_client_parses_component_and_change_tables() -> None:
    html = b"""
    <table>
      <thead><tr><th>Symbol</th><th>Security</th></tr></thead>
      <tbody><tr><td>AAPL</td><td>Apple</td></tr><tr><td>BRK.B</td><td>Berkshire</td></tr></tbody>
    </table>
    <table>
      <thead>
        <tr><th rowspan='2'>Date</th><th colspan='2'>Added</th><th colspan='2'>Removed</th></tr>
        <tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr>
      </thead>
      <tbody><tr><td>March 18, 2024</td><td>SMCI</td><td>Super Micro</td>
      <td>WHR</td><td>Whirlpool</td></tr></tbody>
    </table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        action = request.url.params["action"]
        if action == "query":
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "2676045": {
                                "title": "List of S&P 500 companies",
                                "revisions": [
                                    {
                                        "revid": 123,
                                        "timestamp": "2024-03-20T11:59:00Z",
                                    }
                                ],
                            }
                        }
                    }
                },
            )
        assert action == "parse"
        assert request.url.params["oldid"] == "123"
        return httpx.Response(
            200,
            json={
                "parse": {
                    "title": "List of S&P 500 companies",
                    "text": {"*": html.decode()},
                }
            },
        )

    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(handler))

    revision = client.revision_before(AS_OF)
    parsed = client.parsed_revision(revision, AS_OF)

    assert revision.revision_id == 123
    assert revision.revision_timestamp == datetime(2024, 3, 20, 11, 59, tzinfo=UTC)
    assert parsed.members == {"AAPL", "BRK-B"}
    assert parsed.changes == ((date(2024, 3, 18), "SMCI", "WHR"),)
    assert html in parsed.raw_content


def test_http_revision_client_combines_split_current_and_history_revisions() -> None:
    component_html = b"""
    <table><thead><tr><th>Symbol</th><th>Security</th></tr></thead>
    <tbody><tr><td>AAPL</td><td>Apple</td></tr><tr><td>SPIN</td><td>Spin</td></tr></tbody>
    </table>
    """
    history_html = b"""
    <table><thead>
      <tr><th rowspan='2'>Effective Date</th><th colspan='2'>Added</th>
      <th colspan='2'>Removed</th></tr>
      <tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr>
    </thead><tbody>
      <tr><td>March 4, 2024</td><td>SPIN</td><td>Spin</td><td></td><td></td></tr>
      <tr><td>March 1, 2024</td><td></td><td></td><td>OLD</td><td>Old</td></tr>
      <tr><td>February 1, 2024</td><td>SAME</td><td>New name</td><td>SAME</td><td>Old name</td></tr>
    </tbody></table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        action = request.url.params["action"]
        if action == "query":
            title = request.url.params["titles"]
            revision = (
                {"revid": 123, "timestamp": "2024-03-20T11:59:00Z"}
                if title == "List of S&P 500 companies"
                else {"revid": 456, "timestamp": "2024-03-20T11:58:00Z"}
            )
            return httpx.Response(
                200,
                json={"query": {"pages": {"1": {"title": title, "revisions": [revision]}}}},
            )
        revision_id = int(request.url.params["oldid"])
        title, html = (
            ("List of S&P 500 companies", component_html)
            if revision_id == 123
            else ("Historical components of the S&P 500", history_html)
        )
        return httpx.Response(
            200,
            json={"parse": {"title": title, "text": {"*": html.decode()}}},
        )

    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(handler))
    revision = client.revision_before(AS_OF)
    parsed = client.parsed_revision(revision, AS_OF)

    assert parsed.members == {"AAPL", "SPIN"}
    assert parsed.changes == (
        (date(2024, 3, 4), "SPIN", None),
        (date(2024, 3, 1), None, "OLD"),
    )
    assert [item.revision_id for item in parsed.source_revisions] == [123, 456]
    assert component_html in parsed.raw_content
    assert history_html in parsed.raw_content


def test_http_revision_client_normalizes_current_ticker_rename_by_company_and_add_date() -> None:
    component_html = b"""
    <table><thead><tr><th>Symbol</th><th>Security</th><th>Date added</th></tr></thead>
    <tbody><tr><td>ECHO</td><td>EchoStar Corporation</td><td>2026-03-23</td></tr></tbody>
    </table>
    """
    history_html = b"""
    <table><thead>
      <tr><th rowspan='2'>Effective Date</th><th colspan='2'>Added</th>
      <th colspan='2'>Removed</th></tr>
      <tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr>
    </thead><tbody>
      <tr><td>March 23, 2026</td><td>SATS</td><td>EchoStar</td>
      <td>PAYC</td><td>Paycom</td></tr>
    </tbody></table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        action = request.url.params["action"]
        if action == "query":
            title = request.url.params["titles"]
            revision = (
                {"revid": 123, "timestamp": "2026-08-31T11:59:00Z"}
                if title == "List of S&P 500 companies"
                else {"revid": 456, "timestamp": "2026-08-31T11:58:00Z"}
            )
            return httpx.Response(
                200,
                json={"query": {"pages": {"1": {"title": title, "revisions": [revision]}}}},
            )
        revision_id = int(request.url.params["oldid"])
        title, html = (
            ("List of S&P 500 companies", component_html)
            if revision_id == 123
            else ("Historical components of the S&P 500", history_html)
        )
        return httpx.Response(
            200,
            json={"parse": {"title": title, "text": {"*": html.decode()}}},
        )

    analysis_time = datetime(2026, 9, 1, 12, tzinfo=UTC)
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(handler))
    parsed = client.parsed_revision(
        client.revision_before(analysis_time),
        analysis_time,
    )

    assert parsed.members == {"ECHO"}
    assert parsed.changes == ((date(2026, 3, 23), "ECHO", "PAYC"),)


def test_http_revision_client_preserves_recorded_intermediate_ticker_transition() -> None:
    component_html = b"""
    <table><thead><tr><th>Symbol</th><th>Security</th><th>Date added</th></tr></thead>
    <tbody><tr><td>AMCR</td><td>Amcor</td><td>2019-06-07</td></tr></tbody>
    </table>
    """
    history_html = b"""
    <table><thead>
      <tr><th rowspan='2'>Effective Date</th><th colspan='2'>Added</th>
      <th colspan='2'>Removed</th></tr>
      <tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr>
    </thead><tbody>
      <tr><td>June 11, 2019</td><td>AMCR</td><td>Amcor</td>
      <td>BMS</td><td>Bemis</td></tr>
      <tr><td>June 7, 2019</td><td>BMS</td><td>Bemis</td>
      <td>MAT</td><td>Mattel</td></tr>
    </tbody></table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        action = request.url.params["action"]
        if action == "query":
            title = request.url.params["titles"]
            revision = (
                {"revid": 123, "timestamp": "2026-08-31T11:59:00Z"}
                if title == "List of S&P 500 companies"
                else {"revid": 456, "timestamp": "2026-08-31T11:58:00Z"}
            )
            return httpx.Response(
                200,
                json={"query": {"pages": {"1": {"title": title, "revisions": [revision]}}}},
            )
        revision_id = int(request.url.params["oldid"])
        title, html = (
            ("List of S&P 500 companies", component_html)
            if revision_id == 123
            else ("Historical components of the S&P 500", history_html)
        )
        return httpx.Response(
            200,
            json={"parse": {"title": title, "text": {"*": html.decode()}}},
        )

    analysis_time = datetime(2026, 9, 1, 12, tzinfo=UTC)
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(handler))
    parsed = client.parsed_revision(
        client.revision_before(analysis_time),
        analysis_time,
    )

    assert parsed.members == {"AMCR"}
    assert parsed.changes == (
        (date(2019, 6, 11), "AMCR", "BMS"),
        (date(2019, 6, 7), "BMS", "MAT"),
    )


def test_http_revision_client_does_not_alias_unrelated_same_date_company() -> None:
    component_html = b"""
    <table><thead><tr><th>Symbol</th><th>Security</th><th>Date added</th></tr></thead>
    <tbody><tr><td>PSKY</td><td>Paramount Skydance</td><td>1994-09-30</td></tr></tbody>
    </table>
    """
    history_html = b"""
    <table><thead>
      <tr><th rowspan='2'>Effective Date</th><th colspan='2'>Added</th>
      <th colspan='2'>Removed</th></tr>
      <tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr>
    </thead><tbody>
      <tr><td>September 30, 1994</td><td>MCK</td><td>McKesson</td>
      <td>OLD</td><td>Old company</td></tr>
    </tbody></table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["action"] == "query":
            title = request.url.params["titles"]
            revision = (
                {"revid": 123, "timestamp": "2026-08-31T11:59:00Z"}
                if title == "List of S&P 500 companies"
                else {"revid": 456, "timestamp": "2026-08-31T11:58:00Z"}
            )
            return httpx.Response(
                200,
                json={"query": {"pages": {"1": {"title": title, "revisions": [revision]}}}},
            )
        revision_id = int(request.url.params["oldid"])
        title, html = (
            ("List of S&P 500 companies", component_html)
            if revision_id == 123
            else ("Historical components of the S&P 500", history_html)
        )
        return httpx.Response(
            200,
            json={"parse": {"title": title, "text": {"*": html.decode()}}},
        )

    analysis_time = datetime(2026, 9, 1, 12, tzinfo=UTC)
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(handler))
    parsed = client.parsed_revision(
        client.revision_before(analysis_time),
        analysis_time,
    )

    assert parsed.changes == ((date(1994, 9, 30), "MCK", "OLD"),)


def test_http_revision_client_accepts_legacy_ticker_symbol_header_for_anchor() -> None:
    legacy_component_html = b"""
    <table><thead><tr><th>Ticker symbol</th><th>Security</th></tr></thead>
    <tbody><tr><td>AAPL</td><td>Apple</td></tr>
    <tr><td>BRK.B</td><td>Berkshire</td></tr></tbody></table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["action"] == "query":
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "1": {
                                "title": "List of S&P 500 companies",
                                "revisions": [{"revid": 123, "timestamp": "2016-08-22T07:22:52Z"}],
                            }
                        }
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "parse": {
                    "title": "List of S&P 500 companies",
                    "text": {"*": legacy_component_html.decode()},
                }
            },
        )

    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(handler))

    assert client.anchor_revision_members(datetime(2016, 8, 28, 23, 59, tzinfo=UTC)) == {
        "AAPL",
        "BRK-B",
    }


def test_http_revision_client_batches_anchor_metadata_and_selected_revisions(
    tmp_path: Path,
) -> None:
    request_counts = {"query": 0, "parse": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        action = request.url.params["action"]
        request_counts[action] += 1
        if action == "query":
            september_anchor = request.url.params["rvstart"].startswith("2016-09-30")
            revision = (
                {"revid": 200, "timestamp": "2016-09-20T10:00:00Z"}
                if september_anchor
                else {"revid": 100, "timestamp": "2016-08-22T07:22:52Z"}
            )
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "1": {
                                "title": "List of S&P 500 companies",
                                "revisions": [revision],
                            }
                        }
                    }
                },
            )
        revision_id = int(request.url.params["oldid"])
        symbol = "MSFT" if revision_id == 200 else "AAPL"
        html = (
            "<table><thead><tr><th>Ticker symbol</th></tr></thead>"
            f"<tbody><tr><td>{symbol}</td></tr></tbody></table>"
        )
        return httpx.Response(
            200,
            json={
                "parse": {
                    "title": "List of S&P 500 companies",
                    "text": {"*": html},
                }
            },
        )

    client = HttpWikimediaRevisionClient(
        transport=httpx.MockTransport(handler),
        cache_directory=tmp_path / "wikimedia-cache",
    )
    august = datetime(2016, 8, 28, 23, 59, tzinfo=UTC)
    september = datetime(2016, 9, 30, 23, 59, tzinfo=UTC)

    observed = client.anchor_revision_members_many((august, september))
    cached = client.anchor_revision_members_many((august, september))

    assert observed == {august: {"AAPL"}, september: {"MSFT"}}
    assert cached == observed
    assert request_counts == {"query": 2, "parse": 2}


def test_anchor_alias_inference_subtracts_recorded_membership_changes() -> None:
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(lambda _request: None))
    client._membership_changes = ((date(2018, 11, 6), "KEYS", "CA"),)
    october = datetime(2018, 10, 31, 23, 59, tzinfo=UTC)
    november = datetime(2018, 11, 30, 23, 59, tzinfo=UTC)

    aliases = client._infer_anchor_aliases(
        (
            (
                october,
                {"PX", "CA"},
                {
                    "PX": _ComponentLineage(
                        cik="884905", security_name="praxair", added_on=date(1992, 7, 1)
                    ),
                    "CA": _ComponentLineage(cik="356028"),
                },
            ),
            (
                november,
                {"LIN", "KEYS"},
                {
                    "LIN": _ComponentLineage(
                        cik="1707925", security_name="linde", added_on=date(1992, 7, 1)
                    ),
                    "KEYS": _ComponentLineage(cik="1601046"),
                },
            ),
        )
    )

    assert aliases == {"PX": "LIN"}


def test_anchor_alias_inference_pairs_multiple_renames_only_by_stable_cik() -> None:
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(lambda _request: None))
    client._membership_changes = ()
    may = datetime(2022, 5, 31, 23, 59, tzinfo=UTC)
    june = datetime(2022, 6, 30, 23, 59, tzinfo=UTC)

    aliases = client._infer_anchor_aliases(
        (
            (
                may,
                {"ANTM", "FB"},
                {
                    "ANTM": _ComponentLineage(cik="1156039"),
                    "FB": _ComponentLineage(cik="1326801"),
                },
            ),
            (
                june,
                {"ELV", "META"},
                {
                    "ELV": _ComponentLineage(cik="1156039"),
                    "META": _ComponentLineage(cik="1326801"),
                },
            ),
        )
    )

    assert aliases == {"ANTM": "ELV", "FB": "META"}


def test_anchor_alias_inference_does_not_guess_ambiguous_replacements() -> None:
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(lambda _request: None))
    client._membership_changes = ()
    january = datetime(2024, 1, 31, 23, 59, tzinfo=UTC)
    february = datetime(2024, 2, 29, 23, 59, tzinfo=UTC)

    aliases = client._infer_anchor_aliases(
        (
            (january, {"OLD-A", "OLD-B"}, {}),
            (february, {"NEW-A", "NEW-B"}, {}),
        )
    )

    assert aliases == {}


def test_anchor_alias_inference_does_not_guess_unrelated_single_replacement() -> None:
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(lambda _request: None))
    client._membership_changes = ()
    january = datetime(2017, 1, 31, 23, 59, tzinfo=UTC)
    february = datetime(2017, 2, 28, 23, 59, tzinfo=UTC)

    aliases = client._infer_anchor_aliases(
        (
            (january, {"PBI"}, {"PBI": _ComponentLineage(cik="78814")}),
            (
                february,
                {"CBOE"},
                {"CBOE": _ComponentLineage(cik="1374310", added_on=date(2017, 3, 1))},
            ),
        )
    )

    assert aliases == {}
    assert client.supplemental_membership_changes() == ((date(2017, 3, 1), "CBOE", "PBI"),)


def test_anchor_alias_inference_does_not_duplicate_next_day_recorded_change() -> None:
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(lambda _request: None))
    client._membership_changes = ((date(2017, 3, 1), "CBOE", "PBI"),)
    january = datetime(2017, 1, 31, 23, 59, tzinfo=UTC)
    february = datetime(2017, 2, 28, 23, 59, tzinfo=UTC)

    aliases = client._infer_anchor_aliases(
        (
            (january, {"PBI"}, {"PBI": _ComponentLineage(cik="78814")}),
            (
                february,
                {"CBOE"},
                {"CBOE": _ComponentLineage(cik="1374310", added_on=date(2017, 3, 1))},
            ),
        )
    )

    assert aliases == {}
    assert client.supplemental_membership_changes() == ()


def test_anchor_alias_inference_does_not_duplicate_nearby_recorded_change() -> None:
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(lambda _request: None))
    client._membership_changes = ((date(2016, 9, 30), "COTY", "DO"),)
    september = datetime(2016, 9, 30, 20, 0, tzinfo=UTC)
    october = datetime(2016, 10, 31, 20, 0, tzinfo=UTC)

    aliases = client._infer_anchor_aliases(
        (
            (september, {"DO"}, {"DO": _ComponentLineage(cik="949039")}),
            (
                october,
                {"COTY"},
                {"COTY": _ComponentLineage(cik="1024305", added_on=date(2016, 10, 3))},
            ),
        )
    )

    assert aliases == {}
    assert client.supplemental_membership_changes() == ()


def test_anchor_alias_inference_preserves_recorded_rename_at_previous_anchor() -> None:
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(lambda _request: None))
    client._membership_changes = ((date(2022, 1, 10), "WTW", "WLTW"),)
    effective_anchor = datetime(2022, 1, 10, 21, 0, tzinfo=UTC)
    later_anchor = datetime(2022, 1, 31, 21, 0, tzinfo=UTC)

    aliases = client._infer_anchor_aliases(
        (
            (
                effective_anchor,
                {"WLTW"},
                {"WLTW": _ComponentLineage(cik="1140536")},
            ),
            (
                later_anchor,
                {"WTW"},
                {"WTW": _ComponentLineage(cik="1140536")},
            ),
        )
    )

    assert aliases == {}
    assert client.supplemental_membership_changes() == ()


def test_anchor_alias_inference_collapses_ticker_reversion_to_latest_symbol() -> None:
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(lambda _request: None))
    client._membership_changes = ()
    before = datetime(2023, 5, 31, 23, 59, tzinfo=UTC)
    renamed = datetime(2023, 6, 30, 23, 59, tzinfo=UTC)
    reverted = datetime(2025, 11, 30, 23, 59, tzinfo=UTC)

    aliases = client._infer_anchor_aliases(
        (
            (before, {"FISV"}, {"FISV": _ComponentLineage(cik="798354")}),
            (renamed, {"FI"}, {"FI": _ComponentLineage(cik="798354")}),
            (reverted, {"FISV"}, {"FISV": _ComponentLineage(cik="798354")}),
        )
    )

    assert aliases == {"FI": "FISV"}


def test_http_revision_client_retries_rate_limit_with_retry_after() -> None:
    calls = 0
    delays: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "1": {
                            "title": "List of S&P 500 companies",
                            "revisions": [{"revid": 123, "timestamp": "2024-03-20T11:59:00Z"}],
                        }
                    }
                }
            },
        )

    client = HttpWikimediaRevisionClient(
        transport=httpx.MockTransport(handler),
        sleep=delays.append,
    )

    revision = client.revision_before(AS_OF)

    assert revision.revision_id == 123
    assert calls == 2
    assert delays == [2.0]


def test_http_revision_client_retries_a_transient_network_failure() -> None:
    calls = 0
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("temporary network failure", request=request)
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "1": {
                            "title": "List of S&P 500 companies",
                            "revisions": [{"revid": 123, "timestamp": "2024-03-20T11:59:00Z"}],
                        }
                    }
                }
            },
        )

    client = HttpWikimediaRevisionClient(
        transport=httpx.MockTransport(handler),
        sleep=delays.append,
    )

    revision = client.revision_before(AS_OF)

    assert revision.revision_id == 123
    assert calls == 2
    assert delays == [1.0]


def test_anchor_revision_members_canonicalizes_legacy_ticker_by_stable_cik() -> None:
    current_html = b"""
    <table><thead><tr><th>Symbol</th><th>Security</th><th>CIK</th></tr></thead>
    <tbody><tr><td>ECHO</td><td>EchoStar</td><td>0001415404</td></tr></tbody></table>
    <table><thead>
      <tr><th rowspan='2'>Effective Date</th><th colspan='2'>Added</th>
      <th colspan='2'>Removed</th></tr>
      <tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr>
    </thead><tbody>
      <tr><td>March 23, 2026</td><td>SATS</td><td>EchoStar</td>
      <td>PAYC</td><td>Paycom</td></tr>
    </tbody></table>
    """
    anchor_html = b"""
    <table><thead><tr><th>Ticker symbol</th><th>Security</th><th>CIK</th></tr></thead>
    <tbody><tr><td>SATS</td><td>EchoStar</td><td>0001415404</td></tr></tbody></table>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["action"] == "query":
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "1": {
                                "title": "List of S&P 500 companies",
                                "revisions": [{"revid": 100, "timestamp": "2016-08-22T07:22:52Z"}],
                            }
                        }
                    }
                },
            )
        revision_id = int(request.url.params["oldid"])
        return httpx.Response(
            200,
            json={
                "parse": {
                    "title": "List of S&P 500 companies",
                    "text": {"*": (current_html if revision_id == 200 else anchor_html).decode()},
                }
            },
        )

    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(handler))
    current_revision = WikimediaRevisionRef(
        200,
        datetime(2026, 8, 31, 11, 59, tzinfo=UTC),
        "List of S&P 500 companies",
    )
    client.parsed_revision(current_revision, datetime(2026, 9, 1, 12, tzinfo=UTC))

    assert client.anchor_revision_members(datetime(2016, 8, 28, 23, 59, tzinfo=UTC)) == {"ECHO"}


def test_anchor_cik_canonicalization_preserves_share_classes_and_existing_ticker() -> None:
    client = HttpWikimediaRevisionClient(transport=httpx.MockTransport(lambda _request: None))
    client._canonical_tickers_by_cik = {
        "1437107": {"WBD"},
        "833444": {"JCI"},
        "1140536": {"WTW"},
    }
    client._recorded_removed_tickers = {"WLTW"}
    anchor_html = b"""
    <table><thead><tr><th>Ticker symbol</th><th>CIK</th></tr></thead><tbody>
      <tr><td>DISCA</td><td>0001437107</td></tr>
      <tr><td>DISCK</td><td>0001437107</td></tr>
      <tr><td>JCI</td><td>0000053669</td></tr>
      <tr><td>TYC</td><td>0000833444</td></tr>
      <tr><td>WLTW</td><td>0001140536</td></tr>
      <tr><td>MISSING-CIK</td><td></td></tr>
      <tr><td>PENDING-CIK</td><td>TBD</td></tr>
    </tbody></table>
    """

    assert client._canonicalize_anchor_members(
        anchor_html,
        {"DISCA", "DISCK", "JCI", "TYC", "WLTW", "MISSING-CIK", "PENDING-CIK"},
    ) == {"DISCA", "DISCK", "JCI", "TYC", "WLTW", "MISSING-CIK", "PENDING-CIK"}


def test_parsed_revision_cache_reuses_immutable_revision(tmp_path: Path) -> None:
    parse_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal parse_calls
        assert request.url.params["action"] == "parse"
        parse_calls += 1
        return httpx.Response(
            200,
            json={
                "parse": {
                    "title": "List of S&P 500 companies",
                    "text": {"*": "<table><tr><th>Symbol</th></tr></table>"},
                }
            },
        )

    client = HttpWikimediaRevisionClient(
        transport=httpx.MockTransport(handler),
        cache_directory=tmp_path / "wikimedia-cache",
    )
    revision = WikimediaRevisionRef(
        123,
        datetime(2024, 3, 20, 11, 59, tzinfo=UTC),
        "List of S&P 500 companies",
    )

    assert client._parsed_page(revision) == client._parsed_page(revision)
    assert parse_calls == 1


def test_wikimedia_http_403_is_not_misreported_as_network_retry() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(403, request=request)

    client = HttpWikimediaRevisionClient(
        transport=httpx.MockTransport(handler), sleep=lambda _: None
    )
    with pytest.raises(ProviderError) as observed:
        client._get({"action": "query"})
    assert observed.value.category == "license"
    assert observed.value.status_code == 403
    assert observed.value.retryable is False
    assert len(requests) == 1
    assert "https://github.com/Weiyuan305/us-stock-quant" in requests[0].headers["user-agent"]


def test_wikimedia_tls_timeout_is_reported_as_network_without_http_status() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("TLS handshake timed out")

    client = HttpWikimediaRevisionClient(
        transport=httpx.MockTransport(handler), sleep=lambda _: None
    )
    with pytest.raises(ProviderError) as observed:
        client._get({"action": "query"})
    assert observed.value.category == "network"
    assert observed.value.status_code is None
    assert observed.value.retryable is True


def test_wikimedia_rate_limit_preserves_status_and_retry_after() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "2"}, request=request)

    client = HttpWikimediaRevisionClient(
        transport=httpx.MockTransport(handler), sleep=lambda _: None
    )
    with pytest.raises(ProviderError) as observed:
        client._get({"action": "query"})
    assert observed.value.category == "rate_limited"
    assert observed.value.status_code == 429
    assert observed.value.retry_after_seconds == 2
    assert len(requests) == 5
