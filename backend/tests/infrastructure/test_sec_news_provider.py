from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from traceback import format_exception
from typing import cast

import pytest

from us_stock_quant.domain.news import NewsFetchRequest, NewsProviderState, NewsUniverseIdentity
from us_stock_quant.infrastructure.news_provider_base import NEWS_PROVIDER_CAPABILITIES
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.sec_news_provider import SecNewsProvider

FIXTURES = Path(__file__).parents[1] / "fixtures" / "news"
NOW = datetime(2026, 8, 8, 12, tzinfo=UTC)
USER_AGENT = "Northstar contact-at-example.invalid"


def _atom() -> str:
    return (FIXTURES / "sec_atom.xml").read_text()


def _submission() -> object:
    return json.loads((FIXTURES / "sec_submission.json").read_text())


def _request(*, cursor: str | None = None) -> NewsFetchRequest:
    return NewsFetchRequest(
        since=datetime(2026, 8, 1, tzinfo=UTC),
        until=datetime(2026, 8, 8, tzinfo=UTC),
        universe=(
            NewsUniverseIdentity("MSFT", "Example Software", cik="1751008"),
            NewsUniverseIdentity("AAPL", "Example Devices", cik="320193"),
            NewsUniverseIdentity("AAPL", "Duplicate", cik="320193"),
            NewsUniverseIdentity("NO-CIK", "No CIK"),
        ),
        cursor=cursor,
        limit=100,
        scope="holdings",
    )


class _ManualTime:
    def __init__(self) -> None:
        self.value = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.value += seconds


class _SecClient:
    def __init__(self, atom: object, submissions: Mapping[str, object]) -> None:
        self.atom = atom
        self.submissions = submissions
        self.calls: list[tuple[str, str, Mapping[str, object], Mapping[str, str], float]] = []
        self.clock: _ManualTime | None = None
        self.closed = False

    def _record(
        self,
        kind: str,
        url: str,
        params: Mapping[str, object] | None,
        headers: Mapping[str, str] | None,
    ) -> None:
        started_at = self.clock.monotonic() if self.clock else 0.0
        self.calls.append((kind, url, dict(params or {}), dict(headers or {}), started_at))

    def get_text(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
        accepted_content_types: tuple[str, ...] = (),
    ) -> str:
        del accepted_content_types
        self._record("text", url, params, headers)
        if isinstance(self.atom, BaseException):
            raise self.atom
        assert isinstance(self.atom, str)
        return self.atom

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        self._record("json", url, params, headers)
        cik = url.removesuffix(".json").rsplit("CIK", 1)[-1]
        result = self.submissions[cik]
        if isinstance(result, BaseException):
            raise result
        return result

    def close(self) -> None:
        self.closed = True


def _provider(client: _SecClient, timer: _ManualTime | None = None) -> SecNewsProvider:
    timer = timer or _ManualTime()
    client.clock = timer
    return SecNewsProvider(
        USER_AGENT,
        client=client,
        clock=lambda: NOW,
        sleeper=timer.sleep,
        monotonic=timer.monotonic,
    )


def test_sec_maps_atom_and_submissions_with_stable_paced_requests() -> None:
    timer = _ManualTime()
    client = _SecClient(
        _atom(),
        {"0000320193": _submission(), "0001751008": {"filings": {"recent": {}}}},
    )
    provider = _provider(client, timer)

    page = provider.fetch(_request())

    assert provider.name == "sec"
    assert provider.capabilities == NEWS_PROVIDER_CAPABILITIES["sec"]
    assert {item.provider_item_id for item in page.items} == {
        "0000320193-26-000081",
        "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009",
    }
    assert all(item.is_official for item in page.items)
    assert all(item.source_name == "SEC" for item in page.items)
    assert page.request_count == 3
    assert page.covered_symbols == ("AAPL", "MSFT")
    assert page.next_cursor == "2026-08-08T00:00:00+00:00"
    assert page.exhausted is True
    assert [call[1] for call in client.calls] == [
        "https://www.sec.gov/cgi-bin/browse-edgar",
        "https://data.sec.gov/submissions/CIK0000320193.json",
        "https://data.sec.gov/submissions/CIK0001751008.json",
    ]
    assert client.calls[0][2] == {
        "action": "getcurrent",
        "output": "atom",
        "count": 100,
    }
    assert [call[4] for call in client.calls] == pytest.approx([0.0, 0.125, 0.25])
    assert timer.sleeps == pytest.approx([0.125, 0.125])
    for _, _, _, headers, _ in client.calls:
        assert headers == {"User-Agent": USER_AGENT, "Accept": "application/atom+xml"} or (
            headers == {"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
    assert client.closed is False

    atom_item = page.items[0]
    assert atom_item.provider_item_id.startswith("urn:tag:sec.gov")
    assert atom_item.symbols == ("MSFT",)
    assert dict(atom_item.metadata) == {
        "form_type": "8-K",
        "cik": "0001751008",
        "accession_number": "0001751008-26-000009",
        "classification": "material_candidate",
    }
    submission_item = page.items[1]
    assert submission_item.provider_item_id == "0000320193-26-000081"
    assert submission_item.url == (
        "https://www.sec.gov/Archives/edgar/data/320193/000032019326000081/aapl-20260627.htm"
    )
    assert submission_item.symbols == ("AAPL",)
    assert dict(submission_item.metadata) == {
        "form_type": "10-Q",
        "cik": "0000320193",
        "accession_number": "0000320193-26-000081",
        "report_date": "2026-06-27",
        "classification": "material_candidate",
    }


def test_sec_filters_window_and_uses_valid_cursor_as_effective_since() -> None:
    atom = _atom().replace("2026-08-07T15:30:00-04:00", "2026-08-06T15:30:00-04:00")
    client = _SecClient(
        atom,
        {"0000320193": _submission(), "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request(cursor="2026-08-07T18:00:00Z"))

    assert [item.provider_item_id for item in page.items] == ["0000320193-26-000081"]


@pytest.mark.parametrize(
    "cursor",
    ["not-a-date", "2026-08-07", "2026-08-07T20:00:00", "2026-08-07T20:00:00+01:00"],
)
def test_sec_rejects_invalid_non_utc_cursor_before_requests(cursor: str) -> None:
    client = _SecClient(_atom(), {})

    with pytest.raises(ValueError, match="^invalid SEC news cursor$"):
        _provider(client).fetch(_request(cursor=cursor))

    assert client.calls == []


def test_sec_missing_user_agent_is_zero_call_and_safe() -> None:
    client = _SecClient(_atom(), {})
    provider = SecNewsProvider(None, client=client, clock=lambda: NOW)

    assert repr(provider) == "SecNewsProvider(configured=False)"
    probe = provider.probe()
    assert probe.configured is False
    assert probe.state is NewsProviderState.UNCONFIGURED
    assert probe.capabilities == NEWS_PROVIDER_CAPABILITIES["sec"]
    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())
    assert captured.value.category == "authentication"
    assert captured.value.retryable is False
    assert client.calls == []


@pytest.mark.parametrize("atom", ["<broken", "<html></html>"])
def test_sec_rejects_malformed_feed_schema(atom: str) -> None:
    client = _SecClient(atom, {})

    with pytest.raises(ProviderError) as captured:
        _provider(client).fetch(_request())

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert len(client.calls) == 1


def test_sec_quarantines_unsafe_atom_url_and_malformed_submission_row() -> None:
    atom = _atom().replace(
        "https://www.sec.gov/Archives/edgar/data/1751008/000175100826000009/example-20260807.htm",
        "https://foreign.example.test/not-sec.htm",
    )
    client = _SecClient(
        atom,
        {"0000320193": _submission(), "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request())

    assert [item.provider_item_id for item in page.items] == ["0000320193-26-000081"]
    assert {
        (entry.provider_item_id, tuple(dict(entry.safe_fields).items())) for entry in page.rejected
    } == {
        (
            "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009",
            (("provider_item_id", "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009"),),
        ),
        (None, ()),
    }
    assert "foreign.example" not in repr(page.rejected)
    assert "unsafe.htm" not in repr(page.rejected)


def test_sec_deduplicates_atom_and_submission_by_accession_atom_first() -> None:
    submission = _submission()
    assert isinstance(submission, dict)
    recent = submission["filings"]["recent"]
    for key, value in {
        "accessionNumber": "0001751008-26-000009",
        "filingDate": "2026-08-07",
        "reportDate": "2026-08-07",
        "acceptanceDateTime": "2026-08-07T20:00:00Z",
        "form": "8-K",
        "primaryDocument": "duplicate.htm",
    }.items():
        recent[key].insert(0, value)
    client = _SecClient(
        _atom(),
        {"0000320193": submission, "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request())

    assert sum("0001751008-26-000009" in (item.provider_item_id or "") for item in page.items) == 1
    assert page.items[0].provider_item_id.startswith("urn:tag:sec.gov")


def test_sec_empty_probe_is_healthy_and_makes_only_paced_atom_request() -> None:
    client = _SecClient(
        '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>', {}
    )
    provider = _provider(client)

    probe = provider.probe()

    assert probe.configured is True
    assert probe.state is NewsProviderState.HEALTHY
    assert probe.message is None
    assert len(client.calls) == 1
    assert client.calls[0][0] == "text"


@pytest.mark.parametrize(
    ("failure", "state", "message"),
    [
        (
            ProviderError("raw transient detail", category="unavailable", retryable=True),
            NewsProviderState.DEGRADED,
            "SEC current filings are temporarily unavailable.",
        ),
        (
            ProviderError("raw invalid detail", category="invalid_response", retryable=False),
            NewsProviderState.UNAVAILABLE,
            "SEC current filings are unavailable.",
        ),
    ],
)
def test_sec_probe_maps_fixed_safe_states(
    failure: ProviderError,
    state: NewsProviderState,
    message: str,
) -> None:
    probe = _provider(_SecClient(failure, {})).probe()

    assert probe.state is state
    assert probe.message == message


def test_sec_repr_errors_and_metadata_never_render_user_agent_or_raw_details() -> None:
    failure = ProviderError(
        "authorization: private response detail",
        category="unavailable",
        retryable=True,
    )
    provider = _provider(_SecClient(failure, {}))

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())

    rendered = "".join(
        (
            repr(provider),
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert repr(provider) == "SecNewsProvider(configured=True)"
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    for forbidden in (USER_AGENT, "private response detail"):
        assert forbidden not in rendered


def test_sec_quarantine_omits_sensitive_or_query_bearing_atom_ids() -> None:
    atom = (
        _atom()
        .replace(
            "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009",
            "https://www.sec.gov/item?token=private-value",
        )
        .replace(
            "https://www.sec.gov/Archives/edgar/data/1751008/000175100826000009/"
            "example-20260807.htm",
            "https://foreign.example.test/not-sec.htm",
        )
    )
    client = _SecClient(
        atom,
        {"0000320193": _submission(), "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request())

    atom_rejection = page.rejected[0]
    assert atom_rejection.provider_item_id is None
    assert dict(atom_rejection.safe_fields) == {}
    assert "private-value" not in repr(atom_rejection)


def test_sec_pacing_never_starts_more_than_eight_requests_in_a_rolling_second() -> None:
    timer = _ManualTime()
    identities = tuple(
        NewsUniverseIdentity(f"TICKER{index:02d}", f"Company {index}", cik=str(index + 1))
        for index in range(10)
    )
    request = NewsFetchRequest(
        since=datetime(2026, 8, 1, tzinfo=UTC),
        until=datetime(2026, 8, 8, tzinfo=UTC),
        universe=identities,
        cursor=None,
        limit=100,
        scope="top30",
    )
    submissions = {
        identity.cik: {"filings": {"recent": {}}}
        for identity in identities
        if identity.cik is not None
    }
    client = _SecClient(
        '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>',
        submissions,
    )

    _provider(client, timer).fetch(request)

    starts = [call[4] for call in client.calls]
    assert all(right - left >= 0.125 for left, right in pairwise(starts))
    assert max(sum(start <= other < start + 1.0 for other in starts) for start in starts) <= 8


def _append_submission_row(submission: dict[str, object], **row: object) -> None:
    filings = cast(dict[str, object], submission["filings"])
    recent = cast(dict[str, object], filings["recent"])
    for key, value in row.items():
        column = recent[key]
        assert isinstance(column, list)
        column.append(value)


def test_sec_extreme_atom_timestamp_is_quarantined_without_aborting_siblings() -> None:
    raw_timestamp = "0001-01-01T00:00:00+14:00"
    atom = _atom()
    entry = atom.split("<entry>", 1)[1].split("</entry>", 1)[0]
    bad_entry = entry.replace(
        "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009",
        "urn:tag:sec.gov,2008:accession-number=0001751008-26-000010",
    ).replace("2026-08-07T15:30:00-04:00", raw_timestamp)
    atom = atom.replace("</feed>", f"<entry>{bad_entry}</entry></feed>")
    client = _SecClient(
        atom,
        {"0000320193": _submission(), "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request())

    assert page.items[0].provider_item_id == (
        "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009"
    )
    assert any(
        item.provider_item_id == "urn:tag:sec.gov,2008:accession-number=0001751008-26-000010"
        for item in page.rejected
    )
    assert raw_timestamp not in repr(page)


def test_sec_extreme_submission_timestamp_falls_back_without_aborting_sibling() -> None:
    raw_timestamp = "0001-01-01T00:00:00+14:00"
    submission = _submission()
    assert isinstance(submission, dict)
    recent = submission["filings"]["recent"]
    recent["acceptanceDateTime"][0] = raw_timestamp
    recent["filingDate"][0] = "not-a-date"
    _append_submission_row(
        submission,
        accessionNumber="0000320193-26-000083",
        filingDate="2026-08-07",
        reportDate="2026-06-27",
        acceptanceDateTime="2026-08-07T19:00:00Z",
        form="8-K",
        primaryDocument="good-sibling.htm",
    )
    client = _SecClient(
        _atom(),
        {"0000320193": submission, "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request())

    assert "0000320193-26-000083" in {item.provider_item_id for item in page.items}
    assert "0000320193-26-000081" in {item.provider_item_id for item in page.rejected}
    assert raw_timestamp not in repr(page)


def test_sec_timestamp_failure_is_fixed_and_chain_free() -> None:
    raw_timestamp = "0001-01-01T00:00:00+14:00"

    with pytest.raises(ValueError, match="^invalid provider timestamp$") as captured:
        SecNewsProvider._timestamp(raw_timestamp)

    rendered = "".join(
        (
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert raw_timestamp not in rendered


def test_sec_report_date_failure_is_fixed_and_chain_free() -> None:
    raw_date = "not-a-provider-date-value"

    with pytest.raises(ValueError, match="^invalid provider timestamp$") as captured:
        SecNewsProvider._report_date(raw_date)

    rendered = "".join(
        (
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert raw_date not in rendered


def test_sec_deduplicates_duplicate_atom_provider_ids_in_input_order() -> None:
    atom = _atom()
    entry = atom.split("<entry>", 1)[1].split("</entry>", 1)[0]
    atom = atom.replace("</feed>", f"<entry>{entry}</entry></feed>")
    client = _SecClient(
        atom,
        {"0000320193": _submission(), "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request())

    atom_id = "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009"
    assert [item.provider_item_id for item in page.items].count(atom_id) == 1
    assert page.items[0].provider_item_id == atom_id


def test_sec_submission_deduplication_starts_from_final_atom_provider_ids() -> None:
    atom = _atom().replace(
        "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009",
        "0000320193-26-000081",
    )
    client = _SecClient(
        atom,
        {"0000320193": _submission(), "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request())

    assert [item.provider_item_id for item in page.items].count("0000320193-26-000081") == 1
    assert page.items[0].provider_item_id == "0000320193-26-000081"


@pytest.mark.parametrize("column", ["accessionNumber", "form", "filingDate", "primaryDocument"])
def test_sec_rejects_non_list_required_recent_columns_as_schema_change(column: str) -> None:
    submission = _submission()
    assert isinstance(submission, dict)
    submission["filings"]["recent"][column] = "not-a-list"
    client = _SecClient(
        _atom(),
        {"0000320193": submission, "0001751008": {"filings": {"recent": {}}}},
    )

    with pytest.raises(ProviderError) as captured:
        _provider(client).fetch(_request())

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None


@pytest.mark.parametrize("column", ["acceptanceDateTime", "reportDate"])
def test_sec_rejects_non_list_known_optional_recent_columns_as_schema_change(
    column: str,
) -> None:
    submission = _submission()
    assert isinstance(submission, dict)
    submission["filings"]["recent"][column] = "not-a-list"
    client = _SecClient(
        _atom(),
        {"0000320193": submission, "0001751008": {"filings": {"recent": {}}}},
    )

    with pytest.raises(ProviderError) as captured:
        _provider(client).fetch(_request())

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None


def test_sec_ignores_unknown_recent_arrays_when_required_columns_are_empty() -> None:
    submission = {
        "filings": {
            "recent": {
                "accessionNumber": [],
                "form": [],
                "filingDate": [],
                "primaryDocument": [],
                "vendorFutureRows": ["must-not-create-a-row"],
            }
        }
    }
    client = _SecClient(
        _atom(),
        {"0000320193": submission, "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request())

    assert page.rejected == ()
    assert [item.provider_item_id for item in page.items] == [
        "urn:tag:sec.gov,2008:accession-number=0001751008-26-000009"
    ]


def test_sec_unequal_required_recent_lengths_quarantine_missing_rows() -> None:
    submission = {
        "filings": {
            "recent": {
                "accessionNumber": ["0000320193-26-000081", "0000320193-26-000084"],
                "form": ["10-Q"],
                "filingDate": ["2026-08-07", "2026-08-07"],
                "primaryDocument": ["first.htm", "missing-form.htm"],
            }
        }
    }
    client = _SecClient(
        _atom(),
        {"0000320193": submission, "0001751008": {"filings": {"recent": {}}}},
    )

    page = _provider(client).fetch(_request())

    assert "0000320193-26-000081" in {item.provider_item_id for item in page.items}
    assert "0000320193-26-000084" in {item.provider_item_id for item in page.rejected}


@pytest.mark.parametrize(
    "recent",
    [
        {},
        {
            "accessionNumber": [],
            "form": [],
            "filingDate": [],
            "primaryDocument": [],
        },
    ],
)
def test_sec_accepts_absent_or_explicit_empty_recent_payload(recent: object) -> None:
    client = _SecClient(
        _atom(),
        {
            "0000320193": {"filings": {"recent": recent}},
            "0001751008": {"filings": {"recent": {}}},
        },
    )

    page = _provider(client).fetch(_request())

    assert page.request_count == 3
    assert page.rejected == ()


@pytest.mark.parametrize("status_code", [429, 500, 599])
def test_sec_probe_treats_rate_limit_and_5xx_as_degraded_when_nonretryable(
    status_code: int,
) -> None:
    failure = ProviderError(
        "fixed failure",
        category="invalid_response",
        retryable=False,
        status_code=status_code,
    )

    probe = _provider(_SecClient(failure, {})).probe()

    assert probe.state is NewsProviderState.DEGRADED
    assert probe.message == "SEC current filings are temporarily unavailable."
