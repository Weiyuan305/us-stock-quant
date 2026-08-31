from datetime import UTC, date, datetime

import httpx
import pytest

from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.wikimedia_sp500_provider import (
    HttpWikimediaRevisionClient,
    WikimediaParsedRevision,
    WikimediaRevision,
    WikimediaRevisionRef,
    WikimediaSp500Provider,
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


@pytest.fixture
def provider() -> WikimediaSp500Provider:
    return WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"AAPL", "MSFT", "SMCI"},
            changes=((date(2024, 3, 18), "SMCI", "WHR"),),
            anchor_members={START: {"AAPL", "MSFT", "WHR"}},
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
    assert set(evidence.anchor_checksums) == {START}


def test_selected_change_gap_fails_closed() -> None:
    provider_with_anchor_mismatch = WikimediaSp500Provider(
        revision_client=StubRevisionClient(
            current_members={"AAPL", "MSFT", "SMCI"},
            changes=((date(2024, 3, 18), "SMCI", "WHR"),),
            anchor_members={START: {"AAPL", "MSFT", "WHR", "MISSING"}},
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
