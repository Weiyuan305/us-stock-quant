from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import tempfile
import time as wall_time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal, Protocol

import httpx
import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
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
_PARSER_VERSION = "wikimedia-sp500-v3"
_ANCHOR_SOURCE_LAG_DAYS = 10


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
class WikimediaMemberExposure:
    sector: str
    cik: int | None

    def __post_init__(self) -> None:
        normalized = self.sector.strip()
        if not normalized or (self.cik is not None and self.cik <= 0):
            raise ValueError("Wikimedia member exposure is invalid")
        object.__setattr__(self, "sector", normalized)


@dataclass(frozen=True, slots=True)
class WikimediaParsedRevision:
    members: set[str]
    changes: tuple[tuple[date, str | None, str | None], ...]
    raw_content: bytes
    source_revisions: tuple[WikimediaRevision, ...]


@dataclass(frozen=True, slots=True)
class _ComponentLineage:
    cik: str = ""
    security_name: str = ""
    added_on: date | None = None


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
    exposures: Mapping[date, Mapping[str, WikimediaMemberExposure]]
    checksum: str


class WikimediaRevisionClient(Protocol):
    def revision_before(self, observed_at: datetime) -> WikimediaRevisionRef: ...

    def parsed_revision(
        self,
        revision: WikimediaRevisionRef,
        observed_at: datetime,
    ) -> WikimediaParsedRevision: ...

    def anchor_revision_members(self, observed_at: datetime) -> set[str]: ...

    def anchor_revision_members_many(
        self,
        observed_at: Sequence[datetime],
    ) -> Mapping[datetime, set[str]]: ...

    def anchor_revision_exposures_many(
        self,
        observed_at: Sequence[datetime],
    ) -> Mapping[datetime, Mapping[str, WikimediaMemberExposure]]: ...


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

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = wall_time.sleep,
        minimum_request_interval: float | None = None,
        cache_directory: Path | None = None,
    ) -> None:
        self.transport = transport
        self._sleep = sleep
        self._minimum_request_interval = (
            0.0
            if transport is not None
            else 0.5
            if minimum_request_interval is None
            else max(0.0, minimum_request_interval)
        )
        self._last_request_at: float | None = None
        self._canonical_tickers_by_cik: dict[str, set[str]] = {}
        self._recorded_removed_tickers: set[str] = set()
        self._membership_changes: tuple[tuple[date, str | None, str | None], ...] | None = None
        self._supplemental_membership_changes: tuple[tuple[date, str | None, str | None], ...] = ()
        self._anchor_inferred_aliases: dict[str, str] = {}
        self._cache_directory = cache_directory.resolve() if cache_directory is not None else None
        if self._cache_directory is not None:
            if self._cache_directory == Path(self._cache_directory.anchor):
                raise ValueError("Wikimedia cache directory is unsafe")
            self._cache_directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _pace_request(self) -> None:
        now = wall_time.monotonic()
        if self._last_request_at is not None:
            remaining = self._minimum_request_interval - (now - self._last_request_at)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request_at = wall_time.monotonic()

    def _write_cache_bytes(self, path: Path, payload: bytes) -> None:
        if self._cache_directory is None or path.parent != self._cache_directory:
            raise ValueError("Wikimedia cache path is invalid")
        descriptor, temporary_name = tempfile.mkstemp(
            dir=self._cache_directory,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary_name, 0o600)
            Path(temporary_name).replace(path)
        finally:
            temporary = Path(temporary_name)
            if temporary.exists():
                temporary.unlink()

    def _cached_anchor_revision(self, observed_at: datetime) -> WikimediaRevisionRef:
        observed = _aware(observed_at, "Wikimedia anchor time")
        cache_path: Path | None = None
        if self._cache_directory is not None:
            title_hash = hashlib.sha256(_PAGE_TITLE.encode("utf-8")).hexdigest()[:16]
            observed_key = observed.strftime("%Y%m%dT%H%M%S%f")
            cache_path = self._cache_directory / f"anchor-{title_hash}-{observed_key}.json"
            if cache_path.exists():
                if cache_path.is_symlink() or not cache_path.is_file():
                    raise _schema_error("Wikimedia anchor cache is invalid")
                try:
                    payload = json.loads(cache_path.read_text(encoding="utf-8"))
                    revision = WikimediaRevisionRef(
                        int(payload["revision_id"]),
                        datetime.fromisoformat(str(payload["revision_timestamp"])).astimezone(UTC),
                        str(payload["page_title"]),
                    )
                except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                    raise _schema_error("Wikimedia anchor cache is invalid") from None
                if revision.page_title != _PAGE_TITLE or revision.revision_timestamp > observed:
                    raise _point_in_time_error("Wikimedia cached anchor revision is invalid")
                return revision

        revision = self._revision_before(_PAGE_TITLE, observed)
        if cache_path is not None:
            payload = json.dumps(
                {
                    "revision_id": revision.revision_id,
                    "revision_timestamp": revision.revision_timestamp.isoformat(),
                    "page_title": revision.page_title,
                },
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
            self._write_cache_bytes(cache_path, payload)
        return revision

    def _get(self, parameters: Mapping[str, object]) -> Mapping[str, object]:
        last_error: Exception | None = None
        payload: object | None = None
        for attempt in range(5):
            self._pace_request()
            try:
                with httpx.Client(
                    timeout=30,
                    follow_redirects=True,
                    transport=self.transport,
                    headers={
                        "User-Agent": (
                            "NorthstarResearch/1.0 (https://github.com/Weiyuan305/us-stock-quant)"
                        )
                    },
                ) as client:
                    response = client.get(self.API_URL, params=parameters)
                    if response.status_code in {429, 502, 503, 504} and attempt < 4:
                        retry_after = response.headers.get("Retry-After", "")
                        try:
                            delay = float(retry_after)
                        except ValueError:
                            delay = float(2**attempt)
                        self._sleep(min(30.0, max(1.0, delay)))
                        continue
                    response.raise_for_status()
                    payload = response.json()
                    break
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                raw_retry_after = error.response.headers.get("Retry-After", "")
                try:
                    retry_after = max(0.0, float(raw_retry_after))
                except ValueError:
                    retry_after = None
                raise ProviderError(
                    "Wikimedia revision request returned an HTTP error",
                    category=(
                        "rate_limited"
                        if status == 429
                        else "license"
                        if status == 403
                        else "provider_unavailable"
                    ),
                    retryable=status == 429 or status >= 500,
                    status_code=status,
                    retry_after_seconds=retry_after,
                    provider=_PROVIDER,
                    dataset=_DATASET,
                ) from error
            except httpx.HTTPError as error:
                last_error = error
                if attempt < 4:
                    self._sleep(float(2**attempt))
                    continue
                break
            except ValueError as error:
                last_error = error
                break
        if payload is None:
            raise ProviderError(
                "Wikimedia revision request failed",
                category="network" if isinstance(last_error, httpx.HTTPError) else "schema_changed",
                retryable=isinstance(last_error, httpx.HTTPError),
                provider=_PROVIDER,
                dataset=_DATASET,
            ) from last_error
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
                (
                    index
                    for index, label in enumerate(labels)
                    if label in {"symbol", "ticker symbol"}
                ),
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

    @staticmethod
    def _security_name(value: str) -> str:
        ignored = {
            "class",
            "co",
            "company",
            "corp",
            "corporation",
            "group",
            "holding",
            "holdings",
            "inc",
            "ltd",
            "limited",
            "plc",
        }
        tokens = [
            token for token in re.findall(r"[a-z0-9]+", value.casefold()) if token not in ignored
        ]
        return " ".join(tokens)

    @staticmethod
    def _security_names_match(left: str, right: str) -> bool:
        left_tokens = set(left.split())
        right_tokens = set(right.split())
        return bool(left_tokens and right_tokens) and (
            left_tokens <= right_tokens or right_tokens <= left_tokens
        )

    @classmethod
    def _component_addition_aliases(cls, raw: bytes) -> dict[tuple[date, str], str]:
        parser = _HtmlTableParser()
        parser.feed(raw.decode("utf-8"))
        aliases: dict[tuple[date, str], str] = {}
        for table in parser.tables:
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
            try:
                symbol_index = labels.index("symbol")
                security_index = labels.index("security")
                added_index = labels.index("date added")
            except ValueError:
                continue
            for row in matrix[header_rows:]:
                try:
                    added_on = pd.Timestamp(row[added_index]).date()
                except (TypeError, ValueError):
                    raise _schema_error("Wikimedia component date added is invalid") from None
                key = (added_on, cls._security_name(row[security_index]))
                ticker = _ticker(row[symbol_index])
                if not key[1] or not ticker or (key in aliases and aliases[key] != ticker):
                    raise _schema_error("Wikimedia component identity is ambiguous")
                aliases[key] = ticker
        return aliases

    @classmethod
    def _component_identities(cls, raw: bytes) -> dict[str, str] | None:
        parser = _HtmlTableParser()
        parser.feed(raw.decode("utf-8"))
        for table in parser.tables:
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
                (
                    index
                    for index, label in enumerate(labels)
                    if label in {"symbol", "ticker symbol"}
                ),
                None,
            )
            cik_index = next(
                (index for index, label in enumerate(labels) if label == "cik"),
                None,
            )
            if symbol_index is None or cik_index is None:
                continue
            identities: dict[str, str] = {}
            for row in matrix[header_rows:]:
                ticker = _ticker(row[symbol_index])
                cik_raw = row[cik_index].strip()
                if not cik_raw or cik_raw.upper() in {"TBD", "N/A", "-", "—"}:
                    continue
                try:
                    cik = str(int(cik_raw))
                except ValueError:
                    raise _schema_error("Wikimedia component CIK is invalid") from None
                if not ticker or ticker in identities:
                    raise _schema_error("Wikimedia component identity is ambiguous")
                identities[ticker] = cik
            if not identities:
                raise _schema_error("Wikimedia component identity table is empty")
            return identities
        return None

    @classmethod
    def _component_exposures(cls, raw: bytes) -> dict[str, WikimediaMemberExposure]:
        try:
            parser = _HtmlTableParser()
            parser.feed(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise _schema_error("Wikimedia component exposures are unreadable") from None
        identities = cls._component_identities(raw) or {}
        for table in parser.tables:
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
                (
                    index
                    for index, label in enumerate(labels)
                    if label in {"symbol", "ticker symbol"}
                ),
                None,
            )
            sector_index = next(
                (index for index, label in enumerate(labels) if label == "gics sector"),
                None,
            )
            if symbol_index is None or sector_index is None:
                continue
            exposures: dict[str, WikimediaMemberExposure] = {}
            for row in matrix[header_rows:]:
                ticker = _ticker(row[symbol_index])
                sector = row[sector_index].strip()
                if not ticker or ticker in exposures:
                    raise _schema_error("Wikimedia component exposures are ambiguous")
                if not sector:
                    continue
                cik_raw = identities.get(ticker)
                exposures[ticker] = WikimediaMemberExposure(
                    sector=sector,
                    cik=None if cik_raw is None else int(cik_raw),
                )
            if exposures:
                return exposures
        return {}

    @classmethod
    def _component_lineages(cls, raw: bytes) -> dict[str, _ComponentLineage]:
        identities = cls._component_identities(raw) or {}
        parser = _HtmlTableParser()
        parser.feed(raw.decode("utf-8"))
        for table in parser.tables:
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
                (
                    index
                    for index, label in enumerate(labels)
                    if label in {"symbol", "ticker symbol"}
                ),
                None,
            )
            if symbol_index is None:
                continue
            security_index = next(
                (index for index, label in enumerate(labels) if label == "security"),
                None,
            )
            added_index = next(
                (
                    index
                    for index, label in enumerate(labels)
                    if "date" in label and "added" in label
                ),
                None,
            )
            lineages: dict[str, _ComponentLineage] = {}
            for row in matrix[header_rows:]:
                ticker = _ticker(row[symbol_index])
                if not ticker or ticker in lineages:
                    raise _schema_error("Wikimedia component lineage is ambiguous")
                security_name = (
                    "" if security_index is None else cls._security_name(row[security_index])
                )
                added_on = None
                if added_index is not None:
                    added_raw = row[added_index].strip()
                    if added_raw and added_raw.upper() not in {"TBD", "N/A", "-", "—"}:
                        try:
                            added_on = pd.Timestamp(added_raw).date()
                        except (TypeError, ValueError):
                            added_on = None
                lineages[ticker] = _ComponentLineage(
                    cik=identities.get(ticker, ""),
                    security_name=security_name,
                    added_on=added_on,
                )
            if lineages:
                return lineages
        return {}

    def _canonicalize_anchor_members(self, raw: bytes, members: set[str]) -> set[str]:
        identities = self._component_identities(raw)
        if identities is None or not self._canonical_tickers_by_cik:
            return members
        historical_tickers_by_cik: dict[str, set[str]] = {}
        for ticker, cik in identities.items():
            historical_tickers_by_cik.setdefault(cik, set()).add(ticker)
        canonical: set[str] = set()
        for ticker in members:
            cik = identities.get(ticker, "")
            candidates = self._canonical_tickers_by_cik.get(cik, set())
            target = next(iter(candidates)) if len(candidates) == 1 else None
            if (
                ticker in candidates
                or target is None
                or ticker in self._recorded_removed_tickers
                or len(historical_tickers_by_cik.get(cik, set())) != 1
                or target in members
            ):
                canonical.add(ticker)
            else:
                canonical.add(target)
        if len(canonical) != len(members):
            raise _point_in_time_error("Wikimedia component identities collapse ambiguously")
        return canonical

    def _infer_anchor_aliases(
        self,
        observations: Sequence[tuple[datetime, set[str], Mapping[str, _ComponentLineage]]],
    ) -> dict[str, str]:
        if self._membership_changes is None:
            return {}
        transitions: list[tuple[datetime, str, str]] = []
        supplemental_changes: list[tuple[date, str | None, str | None]] = []
        ordered = tuple(sorted(observations, key=lambda item: item[0]))
        for previous, current in zip(ordered, ordered[1:], strict=False):
            previous_time, previous_members, previous_identities = previous
            current_time, current_members, current_identities = current
            recorded = tuple(
                change
                for change in self._membership_changes
                if previous_time.date() <= change[0] <= current_time.date()
            )
            recorded_added = {
                added for _effective, added, _removed in recorded if added is not None
            }
            recorded_removed = {
                removed for _effective, _added, removed in recorded if removed is not None
            }
            unexplained_added = set(current_members - previous_members - recorded_added)
            unexplained_removed = set(previous_members - current_members - recorded_removed)

            def supports_lineage(
                removed: str,
                added: str,
                previous_lineages: Mapping[str, _ComponentLineage] = previous_identities,
                current_lineages: Mapping[str, _ComponentLineage] = current_identities,
            ) -> bool:
                previous_lineage = previous_lineages.get(removed, _ComponentLineage())
                current_lineage = current_lineages.get(added, _ComponentLineage())
                return bool(
                    (previous_lineage.cik and previous_lineage.cik == current_lineage.cik)
                    or (
                        previous_lineage.security_name
                        and current_lineage.security_name
                        and self._security_names_match(
                            previous_lineage.security_name,
                            current_lineage.security_name,
                        )
                    )
                    or (
                        previous_lineage.added_on is not None
                        and previous_lineage.added_on == current_lineage.added_on
                    )
                )

            for removed in tuple(sorted(unexplained_removed)):
                candidates = {
                    added for added in unexplained_added if supports_lineage(removed, added)
                }
                sources = {
                    candidate
                    for candidate in unexplained_removed
                    if len(
                        {added for added in unexplained_added if supports_lineage(candidate, added)}
                    )
                    == 1
                }
                if len(candidates) == 1 and removed in sources:
                    added = next(iter(candidates))
                    reverse_sources = {
                        candidate
                        for candidate in unexplained_removed
                        if supports_lineage(candidate, added)
                    }
                    if reverse_sources != {removed}:
                        continue
                    transitions.append((current_time, removed, added))
                    unexplained_removed.remove(removed)
                    unexplained_added.remove(added)

            if len(unexplained_removed) == len(unexplained_added) == 1:
                removed = next(iter(unexplained_removed))
                added = next(iter(unexplained_added))
                effective = current_identities.get(added, _ComponentLineage()).added_on
                if (
                    effective is not None
                    and previous_time.date() < effective
                    and effective <= current_time.date() + timedelta(days=1)
                    and not any(
                        recorded_added == added
                        and recorded_removed == removed
                        and abs((recorded_effective - effective).days) <= _ANCHOR_SOURCE_LAG_DAYS
                        for recorded_effective, recorded_added, recorded_removed in (
                            self._membership_changes
                        )
                    )
                ):
                    supplemental_changes.append((effective, added, removed))

        parents: dict[str, str] = {}

        def find(ticker: str) -> str:
            parents.setdefault(ticker, ticker)
            while parents[ticker] != ticker:
                parents[ticker] = parents[parents[ticker]]
                ticker = parents[ticker]
            return ticker

        def union(left: str, right: str) -> None:
            left_root = find(left)
            right_root = find(right)
            if left_root != right_root:
                parents[right_root] = left_root

        for _observed_at, removed, added in transitions:
            union(removed, added)

        groups: dict[str, set[str]] = {}
        for ticker in parents:
            groups.setdefault(find(ticker), set()).add(ticker)
        final_members = ordered[-1][1] if ordered else set()
        aliases: dict[str, str] = {}
        for group in groups.values():
            current = group.intersection(final_members)
            if len(current) > 1:
                raise _point_in_time_error("Wikimedia ticker lineage is ambiguous")
            if current:
                target = next(iter(current))
            else:
                target = next(
                    added
                    for _observed_at, _removed, added in reversed(transitions)
                    if added in group
                )
            aliases.update({ticker: target for ticker in group if ticker != target})
        self._supplemental_membership_changes = tuple(
            sorted(set(supplemental_changes), key=lambda item: item[0])
        )
        return aliases

    def supplemental_membership_changes(
        self,
    ) -> tuple[tuple[date, str | None, str | None], ...]:
        return self._supplemental_membership_changes

    @staticmethod
    def _canonicalize_inferred_aliases(
        members: set[str],
        aliases: Mapping[str, str],
    ) -> set[str]:
        canonical: set[str] = set()
        for member in members:
            target = member
            visited: set[str] = set()
            while target in aliases:
                if target in visited:
                    raise _point_in_time_error("Wikimedia ticker alias cycle is invalid")
                visited.add(target)
                target = aliases[target]
            canonical.add(target)
        if len(canonical) != len(members):
            raise _point_in_time_error("Wikimedia ticker aliases collapse ambiguously")
        return canonical

    @classmethod
    def _normalize_current_aliases(
        cls,
        changes: tuple[tuple[date, str | None, str | None], ...],
        raw: bytes,
        members: set[str],
        aliases: Mapping[tuple[date, str], str],
    ) -> tuple[tuple[date, str | None, str | None], ...]:
        parser = _HtmlTableParser()
        parser.feed(raw.decode("utf-8"))
        recorded_removals = {
            removed: tuple(
                effective for effective, _added, candidate in changes if candidate == removed
            )
            for _effective, _added, removed in changes
            if removed is not None
        }

        def has_later_recorded_removal(ticker: str, effective: date) -> bool:
            return any(
                removal_date > effective for removal_date in recorded_removals.get(ticker, ())
            )

        added_names: dict[tuple[date, str], str] = {}
        for table in parser.tables:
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
            date_index = next(
                (
                    index
                    for index, label in enumerate(labels)
                    if label in {"date", "effective date"}
                ),
                None,
            )
            ticker_index = next(
                (
                    index
                    for index, label in enumerate(labels)
                    if "added" in label and "ticker" in label
                ),
                None,
            )
            security_index = next(
                (
                    index
                    for index, label in enumerate(labels)
                    if "added" in label and "security" in label
                ),
                None,
            )
            if date_index is None or ticker_index is None or security_index is None:
                continue
            for row in matrix[header_rows:]:
                ticker = _ticker(row[ticker_index])
                if not ticker:
                    continue
                try:
                    effective = pd.Timestamp(row[date_index]).date()
                except (TypeError, ValueError):
                    raise _schema_error("Wikimedia change date is invalid") from None
                added_names[(effective, ticker)] = cls._security_name(row[security_index])
        normalized: list[tuple[date, str | None, str | None]] = []
        for effective, added, removed in changes:
            if (
                added is not None
                and added not in members
                and not has_later_recorded_removal(added, effective)
            ):
                name = added_names.get((effective, added))
                current = None if name is None else aliases.get((effective, name))
                if current is None and name is not None:
                    candidates = {
                        ticker
                        for (added_on, candidate_name), ticker in aliases.items()
                        if added_on == effective and cls._security_names_match(name, candidate_name)
                    }
                    if len(candidates) == 1:
                        current = next(iter(candidates))
                if current in members:
                    added = current
            normalized.append((effective, added, removed))
        return tuple(normalized)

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
        cache_path: Path | None = None
        if self._cache_directory is not None:
            title_hash = hashlib.sha256(revision.page_title.encode("utf-8")).hexdigest()[:16]
            cache_path = self._cache_directory / f"{title_hash}-{revision.revision_id}.html"
            if cache_path.exists():
                if cache_path.is_symlink() or not cache_path.is_file():
                    raise _schema_error("Wikimedia revision cache is invalid")
                raw = cache_path.read_bytes()
                if not raw or len(raw) > 20_000_000:
                    raise _schema_error("Wikimedia revision cache is invalid")
                return raw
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
        if cache_path is not None:
            self._write_cache_bytes(cache_path, raw)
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
        identities = self._component_identities(primary_raw)
        if identities is not None:
            canonical_tickers_by_cik: dict[str, set[str]] = {}
            for ticker, cik in identities.items():
                canonical_tickers_by_cik.setdefault(cik, set()).add(ticker)
            self._canonical_tickers_by_cik = canonical_tickers_by_cik
        aliases = self._component_addition_aliases(primary_raw)

        raw_sources = [(revision, primary_raw)]
        changes_raw = primary_raw
        if changes is None:
            history_revision = self._revision_before(_HISTORY_PAGE_TITLE, observed)
            history_raw = self._parsed_page(history_revision)
            _history_members, changes = self._parse_table_parts(history_raw)
            if changes is None or not changes:
                raise _schema_error("Wikimedia historical component table is missing")
            raw_sources.append((history_revision, history_raw))
            changes_raw = history_raw
        elif not changes:
            raise _schema_error("Wikimedia historical component table is empty")
        changes = self._normalize_current_aliases(changes, changes_raw, members, aliases)
        self._membership_changes = changes
        self._recorded_removed_tickers = {
            removed for _effective, _added, removed in changes if removed is not None
        }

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
            b"NORTHSTAR-WIKIMEDIA-V3\n"
            + manifest
            + b"\n"
            + b"\n".join(raw for _item, raw in raw_sources)
        )
        return WikimediaParsedRevision(members, changes, raw_content, sources)

    def anchor_revision_members(self, observed_at: datetime) -> set[str]:
        revision = self.revision_before(observed_at)
        if revision.revision_timestamp > _aware(observed_at, "Wikimedia anchor time"):
            raise _point_in_time_error("Wikimedia anchor revision is from the future")
        raw = self._parsed_page(revision)
        members, _changes = self._parse_table_parts(raw)
        if members is None:
            raise _schema_error("Wikimedia anchor component table is missing")
        return self._canonicalize_anchor_members(raw, members)

    def anchor_revision_members_many(
        self,
        observed_at: Sequence[datetime],
    ) -> Mapping[datetime, set[str]]:
        anchors = tuple(sorted({_aware(value, "Wikimedia anchor time") for value in observed_at}))
        if not anchors:
            return {}
        if len(anchors) == 1:
            return {anchors[0]: self.anchor_revision_members(anchors[0])}

        selected = {anchor: self._cached_anchor_revision(anchor) for anchor in anchors}

        raw_by_revision: dict[int, bytes] = {}
        raw_members_by_revision: dict[int, set[str]] = {}
        lineages_by_revision: dict[int, dict[str, _ComponentLineage]] = {}
        unique_revisions = tuple(
            sorted(
                dict.fromkeys(selected.values()),
                key=lambda item: item.revision_timestamp,
            )
        )
        current_ciks = set(self._canonical_tickers_by_cik)
        for revision in unique_revisions:
            raw = self._parsed_page(revision)
            members, _changes = self._parse_table_parts(raw)
            if members is None:
                raise _schema_error("Wikimedia anchor component table is missing")
            identities = self._component_identities(raw)
            raw_by_revision[revision.revision_id] = raw
            raw_members_by_revision[revision.revision_id] = members
            lineages_by_revision[revision.revision_id] = self._component_lineages(raw)
            if identities is not None:
                historical_by_cik: dict[str, set[str]] = {}
                for ticker, cik in identities.items():
                    historical_by_cik.setdefault(cik, set()).add(ticker)
                for cik, tickers in historical_by_cik.items():
                    if cik not in current_ciks:
                        self._canonical_tickers_by_cik[cik] = tickers

        inferred_aliases = self._infer_anchor_aliases(
            tuple(
                (
                    anchor,
                    raw_members_by_revision[revision.revision_id],
                    lineages_by_revision[revision.revision_id],
                )
                for anchor, revision in selected.items()
            )
        )
        self._anchor_inferred_aliases = inferred_aliases
        members_by_revision: dict[int, set[str]] = {}
        for revision in unique_revisions:
            raw = raw_by_revision[revision.revision_id]
            members = raw_members_by_revision[revision.revision_id]
            members_by_revision[revision.revision_id] = self._canonicalize_inferred_aliases(
                self._canonicalize_anchor_members(raw, members),
                inferred_aliases,
            )
        return {
            anchor: members_by_revision[revision.revision_id]
            for anchor, revision in selected.items()
        }

    @staticmethod
    def _follow_alias(ticker: str, aliases: Mapping[str, str]) -> str:
        target = ticker
        visited: set[str] = set()
        while target in aliases:
            if target in visited:
                raise _point_in_time_error("Wikimedia ticker alias cycle is invalid")
            visited.add(target)
            target = aliases[target]
        return target

    def anchor_revision_exposures_many(
        self,
        observed_at: Sequence[datetime],
    ) -> Mapping[datetime, Mapping[str, WikimediaMemberExposure]]:
        anchors = tuple(sorted({_aware(value, "Wikimedia anchor time") for value in observed_at}))
        selected = {anchor: self._cached_anchor_revision(anchor) for anchor in anchors}
        result: dict[datetime, Mapping[str, WikimediaMemberExposure]] = {}
        for anchor, revision in selected.items():
            raw = self._parsed_page(revision)
            members, _changes = self._parse_table_parts(raw)
            if members is None:
                raise _schema_error("Wikimedia anchor component table is missing")
            exposures = self._component_exposures(raw)
            if not exposures:
                result[anchor] = {}
                continue
            canonical_members = self._canonicalize_inferred_aliases(
                self._canonicalize_anchor_members(raw, members),
                self._anchor_inferred_aliases,
            )
            identities = self._component_identities(raw) or {}
            canonical: dict[str, WikimediaMemberExposure] = {}
            for ticker, exposure in exposures.items():
                target = ticker
                if target not in canonical_members:
                    cik = identities.get(ticker, "")
                    candidates = self._canonical_tickers_by_cik.get(cik, set())
                    if len(candidates) == 1:
                        target = next(iter(candidates))
                target = self._follow_alias(target, self._anchor_inferred_aliases)
                if target not in canonical_members or target in canonical:
                    raise _point_in_time_error(
                        "Wikimedia component exposures do not match membership"
                    )
                canonical[target] = exposure
            if not set(canonical).issubset(canonical_members):
                raise _point_in_time_error("Wikimedia component exposures do not match membership")
            result[anchor] = canonical
        return result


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
    def _anchor_observed_at(anchor: date, as_of: datetime) -> datetime:
        calendar = TradingCalendar()
        anchor_session = calendar.session_on_or_after(anchor)
        if anchor_session > anchor:
            anchor_session = calendar.previous_session(anchor_session)
        return min(calendar.session_close(anchor_session), as_of)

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
        base_anchors = set(self._anchor_dates(start, end))
        raw_change_anchors = {
            effective
            for effective, _added, _removed in raw_changes
            if type(effective) is date and start <= effective <= end
        }
        anchors = tuple(sorted(base_anchors.union(raw_change_anchors)))
        anchor_times = {anchor: self._anchor_observed_at(anchor, as_of) for anchor in anchors}
        batch_reader = getattr(self.revision_client, "anchor_revision_members_many", None)
        if callable(batch_reader):
            observed_by_time = batch_reader(tuple(anchor_times.values()))
        else:
            observed_by_time = {
                anchor_time: self.revision_client.anchor_revision_members(anchor_time)
                for anchor_time in anchor_times.values()
            }
        supplemental_reader = getattr(
            self.revision_client,
            "supplemental_membership_changes",
            None,
        )
        supplemental_changes = tuple(supplemental_reader()) if callable(supplemental_reader) else ()
        try:
            normalized_raw_changes = tuple(
                sorted(
                    set(raw_changes + supplemental_changes),
                    key=lambda item: item[0],
                )
            )
            changes = tuple(
                UniverseMembershipChange(effective, added, removed)
                for effective, added, removed in normalized_raw_changes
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

        final_anchors = tuple(
            sorted(
                base_anchors.union(
                    effective
                    for effective, _added, _removed in normalized_raw_changes
                    if start <= effective <= end
                )
            )
        )
        if final_anchors != anchors:
            anchors = final_anchors
            anchor_times = {anchor: self._anchor_observed_at(anchor, as_of) for anchor in anchors}
            if callable(batch_reader):
                observed_by_time = batch_reader(tuple(anchor_times.values()))
            else:
                observed_by_time = {
                    anchor_time: self.revision_client.anchor_revision_members(anchor_time)
                    for anchor_time in anchor_times.values()
                }

        exposure_reader = getattr(
            self.revision_client,
            "anchor_revision_exposures_many",
            None,
        )
        exposure_by_time = (
            exposure_reader(tuple(anchor_times.values())) if callable(exposure_reader) else {}
        )
        observed_by_anchor = {
            anchor: {_ticker(ticker) for ticker in observed_by_time[anchor_time]}
            for anchor, anchor_time in anchor_times.items()
            if anchor_time in observed_by_time
        }

        anchor_checksums: dict[date, str] = {}
        exposures: dict[date, Mapping[str, WikimediaMemberExposure]] = {}
        for anchor_index, anchor in enumerate(anchors):
            anchor_time = anchor_times[anchor]
            raw_observed = observed_by_time.get(anchor_time)
            if raw_observed is None:
                raise _point_in_time_error(
                    f"Wikimedia membership anchor is missing on {anchor.isoformat()}"
                )
            observed = observed_by_anchor[anchor]
            expected = set(self._members_at(membership, anchor))
            preview = set(expected)
            tomorrow_added: set[str] = set()
            tomorrow_removed: set[str] = set()
            for effective, added, removed in normalized_raw_changes:
                if effective != anchor + timedelta(days=1):
                    continue
                if added is not None:
                    tomorrow_added.add(added)
                if removed is not None:
                    tomorrow_removed.add(removed)
                if (removed is not None and removed not in preview) or (
                    added is not None and added in preview
                ):
                    preview = set()
                    break
                if removed is not None:
                    preview.remove(removed)
                if added is not None:
                    preview.add(added)
            lagged_states = {
                frozenset(self._members_at(membership, candidate))
                for offset in range(1, _ANCHOR_SOURCE_LAG_DAYS + 1)
                if (candidate := anchor - timedelta(days=offset)) >= start
            }
            staged_preview = bool(tomorrow_added or tomorrow_removed) and (
                observed.difference(expected) <= tomorrow_added
                and expected.difference(observed) <= tomorrow_removed
            )
            recent_changes = tuple(
                (effective, added, removed)
                for effective, added, removed in normalized_raw_changes
                if anchor - timedelta(days=_ANCHOR_SOURCE_LAG_DAYS) < effective <= anchor
            )
            recent_added = {
                added for _effective, added, _removed in recent_changes if added is not None
            }
            recent_removed = {
                removed for _effective, _added, removed in recent_changes if removed is not None
            }
            staged_window = bool(recent_changes or tomorrow_added or tomorrow_removed) and (
                observed.difference(expected) <= recent_removed.union(tomorrow_added)
                and expected.difference(observed) <= recent_added.union(tomorrow_removed)
            )
            allowed_observed_only = recent_removed.union(tomorrow_added)
            allowed_expected_only = recent_added.union(tomorrow_removed)
            residual_observed_only = observed.difference(expected, allowed_observed_only)
            residual_expected_only = expected.difference(observed, allowed_expected_only)
            isolated_revision_omission = False
            if (
                not residual_observed_only
                and len(residual_expected_only) == 1
                and 0 < anchor_index < len(anchors) - 1
            ):
                previous_observed = observed_by_anchor.get(anchors[anchor_index - 1], set())
                next_observed = observed_by_anchor.get(anchors[anchor_index + 1], set())
                isolated_revision_omission = residual_expected_only <= (
                    previous_observed.intersection(next_observed)
                )
            if not observed or (
                observed != expected
                and observed != preview
                and not staged_preview
                and not staged_window
                and not isolated_revision_omission
                and frozenset(observed) not in lagged_states
            ):
                raise _point_in_time_error(
                    f"Wikimedia membership anchor mismatch on {anchor.isoformat()}"
                )
            anchor_checksums[anchor] = canonical_checksum(sorted(observed))
            raw_exposures = exposure_by_time.get(anchor_time)
            if raw_exposures is not None:
                normalized_exposures = {
                    _ticker(ticker): exposure for ticker, exposure in raw_exposures.items()
                }
                if not set(normalized_exposures).issubset(observed) or any(
                    not isinstance(exposure, WikimediaMemberExposure)
                    for exposure in normalized_exposures.values()
                ):
                    raise _point_in_time_error(
                        f"Wikimedia exposure anchor mismatch on {anchor.isoformat()}"
                    )
                exposures[anchor] = dict(sorted(normalized_exposures.items()))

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
                "exposures": [
                    {
                        "date": anchor,
                        "members": [
                            {
                                "ticker": ticker,
                                "sector": exposure.sector,
                                "cik": exposure.cik,
                            }
                            for ticker, exposure in sorted(values.items())
                        ],
                    }
                    for anchor, values in sorted(exposures.items())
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
            exposures=exposures,
            checksum=checksum,
        )
