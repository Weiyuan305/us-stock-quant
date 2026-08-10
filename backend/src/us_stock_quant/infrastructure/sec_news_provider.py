from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from urllib.parse import urlsplit, urlunsplit

from pydantic import SecretStr

from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderProbe,
    NewsProviderState,
    ProviderNewsItem,
    RejectedProviderItem,
)
from us_stock_quant.infrastructure.news_provider_base import (
    NEWS_PROVIDER_CAPABILITIES,
    NewsHttpClient,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

_ACCESSION = re.compile(r"(?<!\d)(\d{10})-?(\d{2})-?(\d{6})(?!\d)")
_CIK = re.compile(r"\((\d{1,10})\)")
_SAFE_DOCUMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SENSITIVE_ID = re.compile(r"key|secret|token|authorization", re.IGNORECASE)
_MATERIAL_FORMS = {"8-K", "10-Q", "10-K", "6-K", "S-4", "SC 13D"}
_REQUIRED_RECENT_COLUMNS = (
    "accessionNumber",
    "form",
    "filingDate",
    "primaryDocument",
)
_OPTIONAL_RECENT_COLUMNS = (
    "reportDate",
    "acceptanceDateTime",
    "act",
    "fileNumber",
    "filmNumber",
    "items",
    "size",
    "isXBRL",
    "isInlineXBRL",
    "primaryDocDescription",
)
_KNOWN_RECENT_COLUMNS = frozenset((*_REQUIRED_RECENT_COLUMNS, *_OPTIONAL_RECENT_COLUMNS))


class SecNewsProvider:
    name = "sec"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]
    atom_url = "https://www.sec.gov/cgi-bin/browse-edgar"
    submissions_url = "https://data.sec.gov/submissions/CIK{cik}.json"
    minimum_request_interval = 0.125

    def __init__(
        self,
        user_agent: str | SecretStr | None,
        *,
        client: NewsHttpClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleeper: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._user_agent = self._value(user_agent)
        self._configured = bool(self._user_agent)
        self._client = client or NewsHttpClient(self.name)
        self._clock = clock
        self._sleeper = sleeper
        self._monotonic = monotonic
        self._last_request_start: float | None = None

    @staticmethod
    def _value(value: str | SecretStr | None) -> str:
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        return raw.strip() if isinstance(raw, str) else ""

    def __repr__(self) -> str:
        return f"SecNewsProvider(configured={self._configured})"

    def _configuration_error(self) -> ProviderError:
        return ProviderError(
            "SEC News User-Agent is not configured.",
            category="authentication",
            retryable=False,
        )

    def _headers(self, accept: str) -> dict[str, str]:
        if not self._configured:
            raise self._configuration_error()
        return {"User-Agent": self._user_agent, "Accept": accept}

    def _pace(self) -> None:
        now = self._monotonic()
        if self._last_request_start is not None:
            remaining = self.minimum_request_interval - (now - self._last_request_start)
            if remaining > 0:
                self._sleeper(remaining)
        self._last_request_start = self._monotonic()

    @staticmethod
    def _safe_client_error(error: Exception) -> tuple[str, bool, int | None, float | None]:
        if isinstance(error, ProviderError):
            return (
                error.category,
                error.retryable,
                error.status_code,
                error.retry_after_seconds,
            )
        return ("unavailable", True, None, None)

    def _get_atom(self) -> str:
        failure: tuple[str, bool, int | None, float | None] | None = None
        self._pace()
        try:
            return self._client.get_text(
                self.atom_url,
                params={"action": "getcurrent", "output": "atom", "count": 100},
                headers=self._headers("application/atom+xml"),
            )
        except Exception as error:
            failure = self._safe_client_error(error)
        assert failure is not None
        category, retryable, status_code, retry_after = failure
        raise ProviderError(
            "SEC current filings request failed.",
            category=category,
            retryable=retryable,
            status_code=status_code,
            retry_after_seconds=retry_after,
        ) from None

    def _get_submission(self, cik: str) -> object:
        failure: tuple[str, bool, int | None, float | None] | None = None
        self._pace()
        try:
            return self._client.get_json(
                self.submissions_url.format(cik=cik),
                headers=self._headers("application/json"),
            )
        except Exception as error:
            failure = self._safe_client_error(error)
        assert failure is not None
        category, retryable, status_code, retry_after = failure
        raise ProviderError(
            "SEC submissions request failed.",
            category=category,
            retryable=retryable,
            status_code=status_code,
            retry_after_seconds=retry_after,
        ) from None

    @staticmethod
    def _timestamp(value: object) -> datetime:
        parsed: datetime | None = None
        if isinstance(value, str) and value.strip():
            try:
                candidate = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
                if candidate.tzinfo is not None and candidate.utcoffset() is not None:
                    parsed = candidate.astimezone(UTC)
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if parsed is None:
            raise ValueError("invalid provider timestamp") from None
        return parsed

    @staticmethod
    def _filing_timestamp(value: object) -> datetime:
        parsed: datetime | None = None
        if isinstance(value, str) and value.strip():
            try:
                parsed = datetime.combine(
                    date.fromisoformat(value.strip()), datetime.min.time(), UTC
                )
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if parsed is None:
            raise ValueError("invalid provider timestamp") from None
        return parsed

    @staticmethod
    def _report_date(value: object) -> str:
        parsed: date | None = None
        if isinstance(value, str) and value.strip():
            try:
                parsed = date.fromisoformat(value.strip())
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if parsed is None:
            raise ValueError("invalid provider timestamp") from None
        return parsed.isoformat()

    @staticmethod
    def _cursor(value: str | None, since: datetime) -> datetime:
        if value is None:
            return since
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            parsed = None
        if (
            parsed is None
            or parsed.tzinfo is None
            or parsed.utcoffset() is None
            or parsed.utcoffset().total_seconds() != 0
            or "T" not in value
        ):
            raise ValueError("invalid SEC news cursor")
        return max(since, parsed.astimezone(UTC))

    @staticmethod
    def _accession(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        match = _ACCESSION.search(value)
        if match is None:
            return None
        return "-".join(match.groups())

    @staticmethod
    def _safe_provider_id(value: object) -> str | None:
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value.strip()) > 200
            or "?" in value
            or _SENSITIVE_ID.search(value) is not None
        ):
            return None
        return value.strip()

    @staticmethod
    def _classification(form: str) -> str:
        return "material_candidate" if form in _MATERIAL_FORMS else "filing"

    @staticmethod
    def _form(value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("form is missing")
        return " ".join(value.strip().upper().split())

    @staticmethod
    def _sec_url(value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("filing URL is missing")
        parsed = urlsplit(value.strip())
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme.lower() != "https"
            or (host != "sec.gov" and not host.endswith(".sec.gov"))
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("filing URL is invalid")
        return urlunsplit(("https", parsed.netloc, parsed.path, "", ""))

    @staticmethod
    def _local_name(element: ET.Element) -> str:
        return element.tag.rsplit("}", 1)[-1]

    @classmethod
    def _child(cls, entry: ET.Element, name: str) -> ET.Element | None:
        return next((child for child in entry if cls._local_name(child) == name), None)

    @classmethod
    def _text(cls, entry: ET.Element, name: str) -> str | None:
        child = cls._child(entry, name)
        if child is None or child.text is None or not child.text.strip():
            return None
        return child.text.strip()

    @classmethod
    def _atom_entries(cls, payload: str) -> list[ET.Element]:
        root: ET.Element | None = None
        try:
            root = ET.fromstring(payload)
        except (ET.ParseError, RecursionError):
            pass
        if root is None or cls._local_name(root) != "feed":
            raise ProviderError(
                "SEC current filings returned an invalid response.",
                category="schema_changed",
                retryable=False,
            )
        return [child for child in root if cls._local_name(child) == "entry"]

    @staticmethod
    def _cik_symbols(
        request: NewsFetchRequest,
    ) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
        symbols: dict[str, list[str]] = {}
        ordered_ciks: list[str] = []
        for identity in sorted(request.universe, key=lambda item: item.ticker):
            if identity.cik is None:
                continue
            if identity.cik not in ordered_ciks:
                ordered_ciks.append(identity.cik)
            bucket = symbols.setdefault(identity.cik, [])
            if identity.ticker not in bucket:
                bucket.append(identity.ticker)
        return {cik: tuple(values) for cik, values in symbols.items()}, tuple(ordered_ciks)

    def _atom_item(
        self,
        entry: ET.Element,
        fetched_at: datetime,
        symbols_by_cik: Mapping[str, tuple[str, ...]],
    ) -> tuple[ProviderNewsItem, str | None]:
        provider_id = self._safe_provider_id(self._text(entry, "id"))
        if provider_id is None:
            raise ValueError("entry ID is missing")
        title = self._text(entry, "title")
        if title is None:
            raise ValueError("entry title is missing")
        category = self._child(entry, "category")
        form_value = category.attrib.get("term") if category is not None else None
        if not form_value and " - " in title:
            form_value = title.split(" - ", 1)[0]
        form = self._form(form_value)
        summary = self._text(entry, "summary") or ""
        links = [child for child in entry if self._local_name(child) == "link"]
        link = next(
            (
                child.attrib.get("href")
                for child in links
                if child.attrib.get("rel", "alternate") == "alternate"
            ),
            None,
        )
        url = self._sec_url(link)
        cik_match = _CIK.search(title)
        if cik_match is None:
            raise ValueError("CIK is missing")
        cik = cik_match.group(1).zfill(10)
        accession = self._accession(" ".join((provider_id, summary, url)))
        metadata: dict[str, str] = {
            "form_type": form,
            "cik": cik,
            "classification": self._classification(form),
        }
        if accession is not None:
            metadata["accession_number"] = accession
        return (
            ProviderNewsItem(
                provider=self.name,
                provider_item_id=provider_id,
                source_name="SEC",
                url=url,
                title=title,
                excerpt=None,
                published_at=self._timestamp(self._text(entry, "updated")),
                fetched_at=fetched_at,
                symbols=symbols_by_cik.get(cik, ()),
                is_official=True,
                metadata=metadata,
            ),
            accession,
        )

    def _parse_atom(
        self,
        payload: str,
        *,
        fetched_at: datetime,
        effective_since: datetime,
        until: datetime,
        symbols_by_cik: Mapping[str, tuple[str, ...]],
    ) -> tuple[list[ProviderNewsItem], list[RejectedProviderItem], set[str]]:
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        accessions: set[str] = set()
        provider_ids: set[str] = set()
        for entry in self._atom_entries(payload):
            raw_id = self._safe_provider_id(self._text(entry, "id"))
            try:
                item, accession = self._atom_item(entry, fetched_at, symbols_by_cik)
            except (TypeError, ValueError):
                safe_fields = {"provider_item_id": raw_id} if raw_id is not None else {}
                rejected.append(
                    RejectedProviderItem(
                        provider=self.name,
                        provider_item_id=raw_id,
                        reason="invalid_provider_item",
                        safe_fields=safe_fields,
                    )
                )
                continue
            if not effective_since <= item.published_at <= until:
                continue
            if item.provider_item_id in provider_ids:
                continue
            items.append(item)
            assert item.provider_item_id is not None
            provider_ids.add(item.provider_item_id)
            if accession is not None:
                accessions.add(accession)
        return items, rejected, accessions

    @staticmethod
    def _recent(payload: object) -> Mapping[str, object]:
        if not isinstance(payload, Mapping):
            raise ProviderError(
                "SEC submissions returned an invalid response.",
                category="schema_changed",
                retryable=False,
            )
        filings = payload.get("filings")
        if filings is None:
            return {}
        if not isinstance(filings, Mapping):
            raise ProviderError(
                "SEC submissions returned an invalid response.",
                category="schema_changed",
                retryable=False,
            )
        recent = filings.get("recent")
        if recent is None:
            return {}
        if not isinstance(recent, Mapping):
            raise ProviderError(
                "SEC submissions returned an invalid response.",
                category="schema_changed",
                retryable=False,
            )
        if not recent:
            return {}
        if any(not isinstance(recent.get(key), list) for key in _REQUIRED_RECENT_COLUMNS):
            raise ProviderError(
                "SEC submissions returned an invalid response.",
                category="schema_changed",
                retryable=False,
            )
        if any(
            key in recent and not isinstance(recent[key], list) for key in _OPTIONAL_RECENT_COLUMNS
        ):
            raise ProviderError(
                "SEC submissions returned an invalid response.",
                category="schema_changed",
                retryable=False,
            )
        return {key: recent[key] for key in _KNOWN_RECENT_COLUMNS if key in recent}

    @staticmethod
    def _row_value(recent: Mapping[str, object], key: str, index: int) -> object:
        values = recent.get(key)
        if not isinstance(values, list) or index >= len(values):
            return None
        return values[index]

    @staticmethod
    def _submission_row_count(recent: Mapping[str, object]) -> int:
        return max(
            (
                len(values)
                for key in _REQUIRED_RECENT_COLUMNS
                if isinstance((values := recent.get(key)), list)
            ),
            default=0,
        )

    @staticmethod
    def _submission_url(cik: str, accession: str, document: object) -> str:
        if not isinstance(document, str) or not document.strip():
            raise ValueError("primary document is missing")
        normalized = document.strip()
        if (
            PurePosixPath(normalized).name != normalized
            or _SAFE_DOCUMENT.fullmatch(normalized) is None
        ):
            raise ValueError("primary document is invalid")
        numeric_cik = str(int(cik))
        accession_path = accession.replace("-", "")
        return (
            f"https://www.sec.gov/Archives/edgar/data/{numeric_cik}/{accession_path}/{normalized}"
        )

    def _submission_item(
        self,
        recent: Mapping[str, object],
        index: int,
        *,
        cik: str,
        symbols: tuple[str, ...],
        fetched_at: datetime,
    ) -> ProviderNewsItem:
        accession = self._accession(self._row_value(recent, "accessionNumber", index))
        if accession is None:
            raise ValueError("accession is invalid")
        form = self._form(self._row_value(recent, "form", index))
        acceptance = self._row_value(recent, "acceptanceDateTime", index)
        try:
            published_at = self._timestamp(acceptance)
        except ValueError:
            published_at = self._filing_timestamp(self._row_value(recent, "filingDate", index))
        metadata: dict[str, str] = {
            "form_type": form,
            "cik": cik,
            "accession_number": accession,
            "classification": self._classification(form),
        }
        report_date = self._row_value(recent, "reportDate", index)
        if isinstance(report_date, str) and report_date.strip():
            metadata["report_date"] = self._report_date(report_date)
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=accession,
            source_name="SEC",
            url=self._submission_url(
                cik,
                accession,
                self._row_value(recent, "primaryDocument", index),
            ),
            title=f"{form} filing",
            excerpt=None,
            published_at=published_at,
            fetched_at=fetched_at,
            symbols=symbols,
            is_official=True,
            metadata=metadata,
        )

    def _parse_submission(
        self,
        payload: object,
        *,
        cik: str,
        symbols: tuple[str, ...],
        fetched_at: datetime,
        effective_since: datetime,
        until: datetime,
        seen_ids: set[str],
        seen_accessions: set[str],
    ) -> tuple[list[ProviderNewsItem], list[RejectedProviderItem]]:
        recent = self._recent(payload)
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        for index in range(self._submission_row_count(recent)):
            raw_accession = self._accession(self._row_value(recent, "accessionNumber", index))
            try:
                item = self._submission_item(
                    recent,
                    index,
                    cik=cik,
                    symbols=symbols,
                    fetched_at=fetched_at,
                )
            except (TypeError, ValueError):
                safe_fields = (
                    {"provider_item_id": raw_accession} if raw_accession is not None else {}
                )
                rejected.append(
                    RejectedProviderItem(
                        provider=self.name,
                        provider_item_id=raw_accession,
                        reason="invalid_provider_item",
                        safe_fields=safe_fields,
                    )
                )
                continue
            if not effective_since <= item.published_at <= until:
                continue
            if item.provider_item_id in seen_ids or raw_accession in seen_accessions:
                continue
            items.append(item)
            assert item.provider_item_id is not None
            seen_ids.add(item.provider_item_id)
            seen_accessions.add(item.provider_item_id)
        return items, rejected

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        if not self._configured:
            raise self._configuration_error()
        effective_since = self._cursor(request.cursor, request.since)
        fetched_at = self._clock().astimezone(UTC)
        symbols_by_cik, ordered_ciks = self._cik_symbols(request)
        atom_payload = self._get_atom()
        request_count = 1
        items, rejected, seen_accessions = self._parse_atom(
            atom_payload,
            fetched_at=fetched_at,
            effective_since=effective_since,
            until=request.until,
            symbols_by_cik=symbols_by_cik,
        )
        seen_ids = {item.provider_item_id for item in items if item.provider_item_id is not None}
        for cik in ordered_ciks:
            payload = self._get_submission(cik)
            request_count += 1
            mapped, quarantined = self._parse_submission(
                payload,
                cik=cik,
                symbols=symbols_by_cik[cik],
                fetched_at=fetched_at,
                effective_since=effective_since,
                until=request.until,
                seen_ids=seen_ids,
                seen_accessions=seen_accessions,
            )
            items.extend(mapped)
            rejected.extend(quarantined)
        return NewsFetchPage(
            items=tuple(items),
            next_cursor=request.until.isoformat(),
            request_count=request_count,
            exhausted=True,
            rejected=tuple(rejected),
            covered_symbols=tuple(symbol for cik in ordered_ciks for symbol in symbols_by_cik[cik]),
        )

    def probe(self) -> NewsProviderProbe:
        if not self._configured:
            return NewsProviderProbe(
                provider=self.name,
                configured=False,
                state=NewsProviderState.UNCONFIGURED,
                capabilities=self.capabilities,
            )
        failure: ProviderError | None = None
        try:
            self._atom_entries(self._get_atom())
        except ProviderError as error:
            failure = error
        if failure is None:
            return NewsProviderProbe(
                provider=self.name,
                configured=True,
                state=NewsProviderState.HEALTHY,
                capabilities=self.capabilities,
            )
        if (
            failure.status_code == 429
            or (failure.status_code is not None and 500 <= failure.status_code <= 599)
            or failure.retryable
        ):
            state = NewsProviderState.DEGRADED
            message = "SEC current filings are temporarily unavailable."
        else:
            state = NewsProviderState.UNAVAILABLE
            message = "SEC current filings are unavailable."
        return NewsProviderProbe(
            provider=self.name,
            configured=True,
            state=state,
            capabilities=self.capabilities,
            message=message,
        )
