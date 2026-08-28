from datetime import UTC, date, datetime

import httpx
import pytest

from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.wikimedia_sp500_provider import (
    HttpWikimediaRevisionClient,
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

    def revision_before(self, observed_at: datetime) -> tuple[int, datetime]:
        return self.revision_id, self.revision_timestamp

    def parsed_revision(
        self, revision_id: int
    ) -> tuple[set[str], tuple[tuple[date, str, str], ...], bytes]:
        return self.current_members, self.changes, b"revision-html"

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

    revision_id, revision_timestamp = client.revision_before(AS_OF)
    members, changes, raw = client.parsed_revision(revision_id)

    assert revision_id == 123
    assert revision_timestamp == datetime(2024, 3, 20, 11, 59, tzinfo=UTC)
    assert members == {"AAPL", "BRK-B"}
    assert changes == ((date(2024, 3, 18), "SMCI", "WHR"),)
    assert raw == html
