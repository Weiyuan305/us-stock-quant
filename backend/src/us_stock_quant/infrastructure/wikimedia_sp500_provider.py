from __future__ import annotations

import calendar
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from html.parser import HTMLParser
from typing import Literal, Protocol

import httpx
import pandas as pd

from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.universe_history import (
    UniverseMembershipChange,
    reconstruct_membership_history,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

_PROVIDER = "wikimedia_sp500"
_DATASET = "historical_membership"
_PAGE_TITLE = "List of S&P 500 companies"
_HISTORY_PAGE_TITLE = "Historical components of the S&P 500"
_LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
_ATTRIBUTION = (
    "Wikipedia contributors, List of S&P 500 companies and Historical components of the S&P 500"
)
_PARSER_VERSION = "wikimedia-sp500-v2"


def _aware(value: datetime, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _ticker(value: object) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip().upper().replace(".", "-")


def _point_in_time_error(message: str) -> ProviderError:
    return ProviderError(
        message,
        category="point_in_time_incomplete",
        retryable=False,
        provider=_PROVIDER,
        dataset=_DATASET,
    )


def _schema_error(message: str) -> ProviderError:
    return ProviderError(
        message,
        category="schema_changed",
        retryable=False,
        provider=_PROVIDER,
        dataset=_DATASET,
    )


@dataclass(frozen=True, slots=True)
class WikimediaRevision:
    revision_id: int
    revision_timestamp: datetime
    page_title: str
    content_sha256: str


@dataclass(frozen=True, slots=True)
class WikimediaRevisionRef:
    revision_id: int
    revision_timestamp: datetime
    page_title: str


@dataclass(frozen=True, slots=True)
class WikimediaParsedRevision:
    members: set[str]
    changes: tuple[tuple[date, str | None, str | None], ...]
    raw_content: bytes
    source_revisions: tuple[WikimediaRevision, ...]


@dataclass(frozen=True, slots=True)
class WikimediaMembershipEvidence:
    revision_id: int
    revision_timestamp: datetime
    page_title: str
    content_sha256: str
    normalized_members_sha256: str
    attribution: str
    license_url: str
    license: Literal["CC-BY-SA-4.0"]
    parser_version: str
    membership: Mapping[date, frozenset[str]]
    anchor_checksums: Mapping[date, str]
    raw_content: bytes
    source_revisions: tuple[WikimediaRevision, ...]
    checksum: str


class WikimediaRevisionClient(Protocol):
    def revision_before(self, observed_at: datetime) -> WikimediaRevisionRef: ...

    def parsed_revision(
        self,
        revision: WikimediaRevisionRef,
        observed_at: datetime,
    ) -> WikimediaParsedRevision: ...

    def anchor_revision_members(self, observed_at: datetime) -> set[str]: ...


@dataclass(frozen=True, slots=True)
class _HtmlCell:
    text: str
    colspan: int
    rowspan: int
    header: bool


class _HtmlTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[_HtmlCell]]] = []
        self._table_depth = 0
        self._table: list[list[_HtmlCell]] | None = None
        self._row: list[_HtmlCell] | None = None
        self._cell_tag: str | None = None
        self._cell_text: list[str] = []
        self._cell_colspan = 1
        self._cell_rowspan = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "table":
            self._table_depth += 1
            if self._table_depth == 1:
                self._table = []
            return
        if self._table_depth != 1:
            return
        if tag == "tr":
            self._row = []
        elif tag in {"th", "td"} and self._row is not None:
            self._cell_tag = tag
            self._cell_text = []
            try:
                self._cell_colspan = max(1, int(attributes.get("colspan") or 1))
                self._cell_rowspan = max(1, int(attributes.get("rowspan") or 1))
            except ValueError:
                self._cell_colspan = self._cell_rowspan = 1

    def handle_data(self, data: str) -> None:
        if self._cell_tag is not None:
            self._cell_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            if self._table_depth == 1 and self._table is not None:
                self.tables.append(self._table)
                self._table = None
            self._table_depth = max(0, self._table_depth - 1)
            return
        if self._table_depth != 1:
            return
        if tag in {"th", "td"} and self._cell_tag == tag and self._row is not None:
            text = " ".join("".join(self._cell_text).split())
            self._row.append(
                _HtmlCell(
                    text=text,
                    colspan=self._cell_colspan,
                    rowspan=self._cell_rowspan,
                    header=tag == "th",
                )
            )
            self._cell_tag = None
            self._cell_text = []
        elif tag == "tr" and self._row is not None and self._table is not None:
            if self._row:
                self._table.append(self._row)
            self._row = None


def _expand_table(rows: list[list[_HtmlCell]]) -> tuple[list[list[str]], int]:
    occupied: dict[tuple[int, int], str] = {}
    header_rows = 0
    for row_index, row in enumerate(rows):
        if row and all(cell.header for cell in row):
            header_rows += 1
        column_index = 0
        for cell in row:
            while (row_index, column_index) in occupied:
                column_index += 1
            for row_offset in range(cell.rowspan):
                for column_offset in range(cell.colspan):
                    occupied[(row_index + row_offset, column_index + column_offset)] = cell.text
            column_index += cell.colspan
    if not occupied:
        return [], 0
    row_count = max(row for row, _column in occupied) + 1
    column_count = max(column for _row, column in occupied) + 1
    matrix = [
        [occupied.get((row, column), "") for column in range(column_count)]
        for row in range(row_count)
    ]
    return matrix, header_rows


class HttpWikimediaRevisionClient:
    API_URL = "https://en.wikipedia.org/w/api.php"

    def __init__(self, *, transport: httpx.BaseTransport | None = None) -> None:
        self.transport = transport

    def _get(self, parameters: Mapping[str, object]) -> Mapping[str, object]:
        try:
            with httpx.Client(
                timeout=30,
                follow_redirects=True,
                transport=self.transport,
                headers={"User-Agent": "NorthstarResearch/1.0 (personal research)"},
            ) as client:
                response = client.get(self.API_URL, params=parameters)
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise ProviderError(
                "Wikimedia revision request failed",
                category="provider_unavailable",
                retryable=True,
                provider=_PROVIDER,
                dataset=_DATASET,
            ) from error
        if not isinstance(payload, dict):
            raise _schema_error("Wikimedia revision response schema changed")
        return payload

    def _revision_before(
        self,
        page_title: str,
        observed_at: datetime,
    ) -> WikimediaRevisionRef:
        observed_at = _aware(observed_at, "Wikimedia revision time")
        payload = self._get(
            {
                "action": "query",
                "format": "json",
                "prop": "revisions",
                "titles": page_title,
                "rvprop": "ids|timestamp",
                "rvstart": observed_at.isoformat(),
                "rvdir": "older",
                "rvlimit": 1,
            }
        )
        try:
            pages = payload["query"]["pages"]  # type: ignore[index]
            page = next(iter(pages.values()))  # type: ignore[union-attr]
            returned_title = str(page["title"])
            revision = page["revisions"][0]
            revision_id = int(revision["revid"])
            timestamp = datetime.fromisoformat(
                str(revision["timestamp"]).replace("Z", "+00:00")
            ).astimezone(UTC)
        except (KeyError, IndexError, StopIteration, TypeError, ValueError, AttributeError):
            raise _schema_error("Wikimedia revision response schema changed") from None
        if revision_id <= 0 or timestamp > observed_at or returned_title != page_title:
            raise _point_in_time_error("Wikimedia returned a revision after the analysis time")
        return WikimediaRevisionRef(revision_id, timestamp, page_title)

    def revision_before(self, observed_at: datetime) -> WikimediaRevisionRef:
        return self._revision_before(_PAGE_TITLE, observed_at)

    @classmethod
    def _parse_table_parts(
        cls,
        raw: bytes,
    ) -> tuple[set[str] | None, tuple[tuple[date, str | None, str | None], ...] | None]:
        try:
            parser = _HtmlTableParser()
            parser.feed(raw.decode("utf-8"))
            tables = parser.tables
        except (UnicodeDecodeError, ValueError):
            raise _schema_error("Wikimedia S&P 500 tables are unreadable") from None

        members: set[str] | None = None
        changes: list[tuple[date, str | None, str | None]] | None = None
        for table in tables:
            matrix, header_rows = _expand_table(table)
            if not matrix or not header_rows:
                continue
            labels = [
                " ".join(
                    dict.fromkeys(
                        matrix[row][column].strip().lower()
                        for row in range(header_rows)
                        if matrix[row][column].strip()
                    )
                )
                for column in range(len(matrix[0]))
            ]
            symbol_index = next(
                (index for index, label in enumerate(labels) if label == "symbol"),
                None,
            )
            if symbol_index is not None and members is None:
                values = [
                    _ticker(row[symbol_index])
                    for row in matrix[header_rows:]
                    if symbol_index < len(row)
                ]
                if (
                    not values
                    or any(not value for value in values)
                    or len(set(values)) != len(values)
                ):
                    raise _schema_error("Wikimedia component table is invalid")
                members = set(values)

            date_index = next(
                (
                    index
                    for index, label in enumerate(labels)
                    if label in {"date", "effective date"}
                ),
                None,
            )
            added_index = next(
                (
                    index
                    for index, label in enumerate(labels)
                    if "added" in label and "ticker" in label
                ),
                None,
            )
            removed_index = next(
                (
                    index
                    for index, label in enumerate(labels)
                    if "removed" in label and "ticker" in label
                ),
                None,
            )
            if (
                date_index is not None
                and added_index is not None
                and removed_index is not None
                and changes is None
            ):
                parsed: list[tuple[date, str, str]] = []
                for row in matrix[header_rows:]:
                    try:
                        effective_date = pd.Timestamp(row[date_index]).date()
                    except (TypeError, ValueError):
                        raise _schema_error("Wikimedia change date is invalid") from None
                    added = _ticker(row[added_index]) or None
                    removed = _ticker(row[removed_index]) or None
                    if added is None and removed is None:
                        raise _point_in_time_error(
                            "Wikimedia change history has an incomplete transition"
                        )
                    if added is not None and added == removed:
                        continue
                    parsed.append((effective_date, added, removed))
                changes = parsed
        return members, None if changes is None else tuple(changes)

    @classmethod
    def _parse_tables(
        cls,
        raw: bytes,
    ) -> tuple[set[str], tuple[tuple[date, str | None, str | None], ...]]:
        members, changes = cls._parse_table_parts(raw)
        if members is None or changes is None or not changes:
            raise _schema_error("Wikimedia S&P 500 tables are missing")
        return members, changes

    def _parsed_page(self, revision: WikimediaRevisionRef) -> bytes:
        if (
            not isinstance(revision, WikimediaRevisionRef)
            or revision.revision_id <= 0
            or revision.revision_timestamp.tzinfo is None
        ):
            raise ValueError("Wikimedia revision is invalid")
        payload = self._get(
            {
                "action": "parse",
                "format": "json",
                "oldid": revision.revision_id,
                "prop": "text",
            }
        )
        try:
            parsed = payload["parse"]
            title = str(parsed["title"])
            text_value = parsed["text"]
            html = text_value["*"] if isinstance(text_value, dict) else text_value
            raw = str(html).encode("utf-8")
        except (KeyError, TypeError):
            raise _schema_error("Wikimedia parsed revision schema changed") from None
        if title != revision.page_title or not raw:
            raise _schema_error("Wikimedia parsed revision identity is invalid")
        return raw

    def parsed_revision(
        self,
        revision: WikimediaRevisionRef,
        observed_at: datetime,
    ) -> WikimediaParsedRevision:
        observed = _aware(observed_at, "Wikimedia analysis time")
        if revision.page_title != _PAGE_TITLE or revision.revision_timestamp > observed:
            raise _point_in_time_error("Wikimedia component revision is invalid")
        primary_raw = self._parsed_page(revision)
        members, changes = self._parse_table_parts(primary_raw)
        if members is None:
            raise _schema_error("Wikimedia component table is missing")

        raw_sources = [(revision, primary_raw)]
        if changes is None:
            history_revision = self._revision_before(_HISTORY_PAGE_TITLE, observed)
            history_raw = self._parsed_page(history_revision)
            _history_members, changes = self._parse_table_parts(history_raw)
            if changes is None or not changes:
                raise _schema_error("Wikimedia historical component table is missing")
            raw_sources.append((history_revision, history_raw))
        elif not changes:
            raise _schema_error("Wikimedia historical component table is empty")

        sources = tuple(
            WikimediaRevision(
                revision_id=item.revision_id,
                revision_timestamp=item.revision_timestamp,
                page_title=item.page_title,
                content_sha256=hashlib.sha256(raw).hexdigest(),
            )
            for item, raw in raw_sources
        )
        manifest = json.dumps(
            [
                {
                    "revision_id": item.revision_id,
                    "revision_timestamp": item.revision_timestamp.isoformat(),
                    "page_title": item.page_title,
                    "content_sha256": item.content_sha256,
                }
                for item in sources
            ],
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        raw_content = (
            b"NORTHSTAR-WIKIMEDIA-V2\n"
            + manifest
            + b"\n"
            + b"\n".join(raw for _item, raw in raw_sources)
        )
        return WikimediaParsedRevision(members, changes, raw_content, sources)

    def anchor_revision_members(self, observed_at: datetime) -> set[str]:
        revision = self.revision_before(observed_at)
        if revision.revision_timestamp > _aware(observed_at, "Wikimedia anchor time"):
            raise _point_in_time_error("Wikimedia anchor revision is from the future")
        members, _changes = self._parse_table_parts(self._parsed_page(revision))
        if members is None:
            raise _schema_error("Wikimedia anchor component table is missing")
        return members


class WikimediaSp500Provider:
    def __init__(
        self,
        *,
        revision_client: WikimediaRevisionClient | None = None,
    ) -> None:
        self.revision_client = revision_client or HttpWikimediaRevisionClient()

    @staticmethod
    def _anchor_dates(start: date, end: date) -> tuple[date, ...]:
        anchors = {start}
        year, month = start.year, start.month
        while (year, month) <= (end.year, end.month):
            month_end = date(year, month, calendar.monthrange(year, month)[1])
            if start <= month_end <= end:
                anchors.add(month_end)
            if month == 12:
                year, month = year + 1, 1
            else:
                month += 1
        return tuple(sorted(anchors))

    @staticmethod
    def _members_at(history: Mapping[date, frozenset[str]], observed_on: date) -> frozenset[str]:
        candidates = [effective for effective in history if effective <= observed_on]
        if not candidates:
            raise _point_in_time_error("Wikimedia membership has no anchor baseline")
        return history[max(candidates)]

    def historical(
        self,
        start: date,
        end: date,
        as_of: datetime,
    ) -> WikimediaMembershipEvidence:
        as_of = _aware(as_of, "Wikimedia analysis time")
        if type(start) is not date or type(end) is not date or start > end:
            raise ValueError("Wikimedia membership window is invalid")
        if end > as_of.date():
            raise _point_in_time_error("Wikimedia membership window exceeds the analysis time")

        revision = self.revision_client.revision_before(as_of)
        revision_timestamp = _aware(
            revision.revision_timestamp,
            "Wikimedia revision timestamp",
        )
        if revision.page_title != _PAGE_TITLE or revision_timestamp > as_of:
            raise _point_in_time_error("Wikimedia revision exceeds the analysis time")
        parsed = self.revision_client.parsed_revision(revision, as_of)
        current_members = parsed.members
        raw_changes = parsed.changes
        raw_content = parsed.raw_content
        if (
            not parsed.source_revisions
            or parsed.source_revisions[0].revision_id != revision.revision_id
            or any(item.revision_timestamp > as_of for item in parsed.source_revisions)
        ):
            raise _point_in_time_error("Wikimedia source revisions are invalid")
        try:
            changes = tuple(
                UniverseMembershipChange(effective, added, removed)
                for effective, added, removed in raw_changes
            )
            membership = reconstruct_membership_history(
                current_members=current_members,
                changes=changes,
                start=start,
                end=end,
                revision_date=as_of.date(),
            )
        except (TypeError, ValueError):
            raise _point_in_time_error(
                "Wikimedia membership change history is discontinuous"
            ) from None

        anchor_checksums: dict[date, str] = {}
        for anchor in self._anchor_dates(start, end):
            anchor_time = min(datetime.combine(anchor, time.max, UTC), as_of)
            observed = {
                _ticker(ticker)
                for ticker in self.revision_client.anchor_revision_members(anchor_time)
            }
            expected = set(self._members_at(membership, anchor))
            if not observed or observed != expected:
                raise _point_in_time_error(
                    f"Wikimedia membership anchor mismatch on {anchor.isoformat()}"
                )
            anchor_checksums[anchor] = canonical_checksum(sorted(observed))

        content_sha256 = hashlib.sha256(raw_content).hexdigest()
        normalized_members_sha256 = canonical_checksum(
            [
                {"effective_date": effective, "members": sorted(members)}
                for effective, members in sorted(membership.items())
            ]
        )
        checksum = canonical_checksum(
            {
                "revision_id": revision.revision_id,
                "revision_timestamp": revision_timestamp,
                "page_title": _PAGE_TITLE,
                "source_revisions": [
                    {
                        "revision_id": item.revision_id,
                        "revision_timestamp": item.revision_timestamp,
                        "page_title": item.page_title,
                        "content_sha256": item.content_sha256,
                    }
                    for item in parsed.source_revisions
                ],
                "content_sha256": content_sha256,
                "normalized_members_sha256": normalized_members_sha256,
                "attribution": _ATTRIBUTION,
                "license_url": _LICENSE_URL,
                "license": "CC-BY-SA-4.0",
                "parser_version": _PARSER_VERSION,
                "anchor_checksums": [
                    {"date": anchor, "checksum": value}
                    for anchor, value in sorted(anchor_checksums.items())
                ],
            }
        )
        return WikimediaMembershipEvidence(
            revision_id=revision.revision_id,
            revision_timestamp=revision_timestamp,
            page_title=_PAGE_TITLE,
            content_sha256=content_sha256,
            normalized_members_sha256=normalized_members_sha256,
            attribution=_ATTRIBUTION,
            license_url=_LICENSE_URL,
            license="CC-BY-SA-4.0",
            parser_version=_PARSER_VERSION,
            membership=membership,
            anchor_checksums=anchor_checksums,
            raw_content=raw_content,
            source_revisions=parsed.source_revisions,
            checksum=checksum,
        )
