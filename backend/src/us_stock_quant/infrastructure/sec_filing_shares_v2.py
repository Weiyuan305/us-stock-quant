"""Conservative share-count extraction from an SEC extracted XBRL instance.

This is intentionally not a general XBRL parser.  It accepts only the SEC's
extracted instance XML and the unambiguous common-share cover/statement facts.
Unsupported dimensions, rounding, or conflicting disclosures fail closed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree

import httpx

from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.sec_evidence_store import (
    _canonical,
    _cleanup,
    _fsync_directory,
    _read,
    _require_directory,
    _secure_directory,
    _write,
)

_XBRLI = "http://www.xbrl.org/2003/instance"
_XBRLDI = "http://xbrl.org/2006/xbrldi"
_SHARE_TAGS = frozenset({"EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding"})
_CLASS_AXES = frozenset({"StatementClassOfStockAxis", "ClassesOfShareCapitalAxis"})
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}\Z")
# Pre-inline-XBRL bank instances can exceed 16 MiB (BAC 2016 Q3 is 22.3 MB).
# Keep a bounded response/archive limit rather than silently dropping them.
_MAX_BYTES = 32 * 1024 * 1024


def _unique_instance_name(items: object) -> str:
    """Identify a single SEC XBRL instance across inline and legacy filings.

    Older SEC submissions use a ``name-date.xml`` instance with a matching
    taxonomy ``name-date.xsd`` rather than an ``_htm.xml`` extracted instance.
    Linkbase XML and FilingSummary are never candidates. Ambiguity fails closed.
    """

    if not isinstance(items, list):
        raise ValueError("SEC extracted XBRL instance is missing or ambiguous")
    names = [
        item["name"]
        for item in items
        if isinstance(item, dict)
        and type(item.get("name")) is str
        and re.fullmatch(r"[A-Za-z0-9_.-]+", item["name"])
    ]
    name_set = set(names)
    instances = [
        name
        for name in names
        if re.fullmatch(r"[A-Za-z0-9_.-]+_htm\.xml", name)
        or (re.fullmatch(r"[A-Za-z0-9_.-]+\.xml", name) and name[:-4] + ".xsd" in name_set)
    ]
    if len(instances) != 1:
        raise ValueError("SEC extracted XBRL instance is missing or ambiguous")
    return instances[0]


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


@dataclass(frozen=True, slots=True)
class FilingShareFact:
    period_end: date
    class_member: str | None
    shares: int
    tag: str
    context_id: str


@dataclass(frozen=True, slots=True)
class FilingSharesEvidence:
    cik: int
    accession: str
    accepted_at: datetime
    received_at: datetime
    source_url: str
    source_sha256: str
    facts: tuple[FilingShareFact, ...]


@dataclass(frozen=True, slots=True)
class ResolvedFilingShares:
    shares: int
    period_end: date
    available_at: datetime
    accession: str
    source_sha256: str


@dataclass(frozen=True, slots=True)
class RawFilingPage:
    kind: str
    url: str
    content: bytes
    sha256: str
    received_at: datetime


@dataclass(frozen=True, slots=True)
class CollectedFilingShares:
    evidence: FilingSharesEvidence
    report_date: date
    form: str
    pages: tuple[RawFilingPage, ...]

    @property
    def filing_date(self) -> date:
        """SEC's local filing date, as distinct from UTC acceptance date."""

        if len(self.pages) not in {3, 4}:
            raise ValueError("SEC original filing source lineage is invalid")
        main = SecFilingSharesProvider._json(self.pages[0]).get("filings")
        if not isinstance(main, dict):
            raise ValueError("SEC original filing source lineage is invalid")
        row = SecFilingSharesProvider._filing_row(main.get("recent"), self.evidence.accession)
        if row is None and len(self.pages) == 4:
            row = SecFilingSharesProvider._filing_row(
                SecFilingSharesProvider._json(self.pages[1]), self.evidence.accession
            )
        if row is None:
            raise ValueError("SEC original filing source lineage is invalid")
        return date.fromisoformat(row["filingDate"])


class SecFilingSharesProvider:
    """Retrieve one named SEC filing without guessing its availability date.

    The accession and CIK are inputs, not discovered from today's ticker map.
    Historical submission pages are followed only for the accession's year.
    Each raw HTTP response is returned for immutable archive publication.
    """

    def __init__(
        self,
        user_agent: str,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if type(user_agent) is not str or not user_agent.strip():
            raise ValueError("SEC contact User-Agent is required")
        self.user_agent = user_agent.strip()
        self.transport = transport
        self.clock = clock
        self.sleeper = sleeper

    def _get(self, client: httpx.Client, kind: str, url: str) -> RawFilingPage:
        for attempt in range(3):
            self.sleeper(0.12)
            try:
                with client.stream("GET", url) as response:
                    response.raise_for_status()
                    chunks: list[bytes] = []
                    length = 0
                    for chunk in response.iter_bytes():
                        length += len(chunk)
                        if length > _MAX_BYTES:
                            raise ValueError("SEC original filing response is too large")
                        chunks.append(chunk)
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                retryable = status in {429, 500, 502, 503, 504}
                if retryable and attempt < 2:
                    header = error.response.headers.get("Retry-After", "")
                    delay = min(int(header), 30) if header.isdecimal() else 2**attempt
                    self.sleeper(max(1.0, float(delay)))
                    continue
                raise ProviderError(
                    "SEC original filing request was rejected",
                    category="upstream_error",
                    retryable=retryable,
                    status_code=status,
                    provider="sec_edgar",
                    dataset="original_filing",
                ) from error
            except httpx.HTTPError as error:
                if attempt < 2:
                    self.sleeper(float(2**attempt))
                    continue
                raise ProviderError(
                    "SEC original filing network request failed",
                    category="network",
                    retryable=True,
                    provider="sec_edgar",
                    dataset="original_filing",
                ) from error
            content = b"".join(chunks)
            if not content:
                raise ValueError("SEC original filing response is empty")
            return RawFilingPage(
                kind, url, content, hashlib.sha256(content).hexdigest(), self.clock()
            )
        raise AssertionError("SEC original filing retry loop exhausted")

    @staticmethod
    def _json(page: RawFilingPage) -> Mapping[str, object]:
        try:
            value = json.loads(page.content)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("SEC original filing JSON is invalid") from error
        if not isinstance(value, dict):
            raise ValueError("SEC original filing JSON is invalid")
        return value

    @staticmethod
    def _filing_row(table: object, accession: str) -> dict[str, str] | None:
        if not isinstance(table, dict):
            raise ValueError("SEC submissions table is invalid")
        accessions = table.get("accessionNumber")
        if not isinstance(accessions, list):
            raise ValueError("SEC submissions table is invalid")
        try:
            index = accessions.index(accession)
        except ValueError:
            return None
        fields = ("accessionNumber", "acceptanceDateTime", "filingDate", "reportDate", "form")
        try:
            row = {field: table[field][index] for field in fields}
        except (KeyError, IndexError, TypeError) as error:
            raise ValueError("SEC submissions filing row is invalid") from error
        if any(type(value) is not str for value in row.values()):
            raise ValueError("SEC submissions filing row is invalid")
        return row

    def collect(
        self, *, cik: int, accession: str, filing_date: date | None = None
    ) -> CollectedFilingShares:
        if type(cik) is not int or cik <= 0 or not _ACCESSION.fullmatch(accession):
            raise ValueError("SEC filing identity is invalid")
        if filing_date is not None and type(filing_date) is not date:
            raise ValueError("SEC filing date is invalid")
        # Accession prefixes may identify a filing agent rather than the
        # issuer. Membership in this issuer's SEC submissions history, not a
        # prefix equality shortcut, establishes the CIK relationship.
        headers = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"}
        with httpx.Client(headers=headers, timeout=30, transport=self.transport) as client:
            main = self._get(
                client,
                "submissions",
                f"https://data.sec.gov/submissions/CIK{cik:010d}.json",
            )
            pages = [main]
            filings = self._json(main).get("filings")
            if not isinstance(filings, dict):
                raise ValueError("SEC submissions history is invalid")
            row = self._filing_row(filings.get("recent"), accession)
            if row is None:
                older = filings.get("files")
                if not isinstance(older, list):
                    raise ValueError("SEC historical submissions list is invalid")
                filing_year = 2000 + int(accession[11:13])
                candidates = [
                    item
                    for item in older
                    if isinstance(item, dict)
                    and type(item.get("name")) is str
                    and re.fullmatch(rf"CIK{cik:010d}-submissions-[0-9]{{3}}\.json", item["name"])
                    and type(item.get("filingFrom")) is str
                    and type(item.get("filingTo")) is str
                    and (
                        item["filingFrom"] <= filing_date.isoformat() <= item["filingTo"]
                        if filing_date is not None
                        else item["filingFrom"] <= f"{filing_year}-12-31"
                        and item["filingTo"] >= f"{filing_year}-01-01"
                    )
                ]
                if not candidates and filing_date is not None:
                    # SEC's page metadata can leave a one-day gap even when a
                    # row inside the adjacent page has the requested date.
                    # Never search an unbounded year: check at most two nearby
                    # pages, then verify the exact accession and filingDate.
                    lower = (filing_date - timedelta(days=1)).isoformat()
                    upper = (filing_date + timedelta(days=1)).isoformat()
                    candidates = [
                        item
                        for item in older
                        if isinstance(item, dict)
                        and type(item.get("name")) is str
                        and re.fullmatch(
                            rf"CIK{cik:010d}-submissions-[0-9]{{3}}\.json", item["name"]
                        )
                        and type(item.get("filingFrom")) is str
                        and type(item.get("filingTo")) is str
                        and item["filingFrom"] <= upper
                        and item["filingTo"] >= lower
                    ]
                if len(candidates) > 2:
                    raise ValueError("SEC historical filing page scope is ambiguous")
                for item in candidates:
                    page = self._get(
                        client,
                        "historical_submissions",
                        f"https://data.sec.gov/submissions/{item['name']}",
                    )
                    row = self._filing_row(self._json(page), accession)
                    if row is not None:
                        pages.append(page)
                        break
            if row is None:
                raise LookupError("SEC filing accession is not in issuer submission history")
            if filing_date is not None and row["filingDate"] != filing_date.isoformat():
                raise ValueError("SEC filing date disagrees with frozen source facts")
            if row["form"] not in {
                "10-K",
                "10-K/A",
                "10-Q",
                "10-Q/A",
                "20-F",
                "20-F/A",
                "40-F",
                "40-F/A",
            }:
                raise ValueError("SEC original filing is not a formal financial report")
            accepted = _aware(
                datetime.fromisoformat(row["acceptanceDateTime"].replace("Z", "+00:00")),
                "SEC acceptance",
            )
            report_date = date.fromisoformat(row["reportDate"])
            if report_date > accepted.date():
                raise ValueError("SEC report date follows filing acceptance")
            directory = (
                f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"
            )
            index = self._get(client, "filing_index", directory + "index.json")
            pages.append(index)
            listing = self._json(index).get("directory")
            items = listing.get("item") if isinstance(listing, dict) else None
            if not isinstance(items, list):
                raise ValueError("SEC filing directory is invalid")
            instance = _unique_instance_name(items)
            xml_page = self._get(client, "extracted_xbrl", directory + instance)
            pages.append(xml_page)
        evidence = parse_extracted_xbrl_shares(
            xml_page.content,
            cik=cik,
            accession=accession,
            accepted_at=accepted,
            received_at=xml_page.received_at,
            source_url=xml_page.url,
        )
        return CollectedFilingShares(evidence, report_date, row["form"], tuple(pages))


class SecFilingSharesArchive:
    """Content-addressed raw original-filing evidence, never a mutable cache."""

    def __init__(self, runtime_root: Path) -> None:
        self.runtime_root = _secure_directory(runtime_root)
        self.root = _secure_directory(self.runtime_root / "sec-filing-shares-v2")

    @staticmethod
    def _verify_source_lineage(collected: CollectedFilingShares) -> None:
        """Rebuild publication metadata from the archived SEC responses.

        A checksum over a caller-supplied manifest alone cannot establish when
        a filing was public, or whether the XML belongs to the issuer filing.
        """

        evidence = collected.evidence
        pages = collected.pages
        expected_kinds = ("submissions", "filing_index", "extracted_xbrl")
        historical_kinds = (
            "submissions",
            "historical_submissions",
            "filing_index",
            "extracted_xbrl",
        )
        if tuple(page.kind for page in pages) not in {expected_kinds, historical_kinds}:
            raise ValueError("SEC original filing source lineage is invalid")
        cik = evidence.cik
        accession = evidence.accession
        directory = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"
        if pages[0].url != f"https://data.sec.gov/submissions/CIK{cik:010d}.json":
            raise ValueError("SEC original filing source lineage is invalid")
        if pages[-2].url != directory + "index.json" or pages[-1].url != evidence.source_url:
            raise ValueError("SEC original filing source lineage is invalid")
        main = SecFilingSharesProvider._json(pages[0])
        filings = main.get("filings")
        if not isinstance(filings, dict):
            raise ValueError("SEC original filing source lineage is invalid")
        row = SecFilingSharesProvider._filing_row(filings.get("recent"), accession)
        if len(pages) == 4:
            older = filings.get("files")
            if not isinstance(older, list) or row is not None:
                raise ValueError("SEC original filing source lineage is invalid")
            allowed_names = {
                item["name"]
                for item in older
                if isinstance(item, dict)
                and type(item.get("name")) is str
                and re.fullmatch(rf"CIK{cik:010d}-submissions-[0-9]{{3}}\.json", item["name"])
            }
            if pages[1].url not in {
                f"https://data.sec.gov/submissions/{name}" for name in allowed_names
            }:
                raise ValueError("SEC original filing source lineage is invalid")
            row = SecFilingSharesProvider._filing_row(
                SecFilingSharesProvider._json(pages[1]), accession
            )
        if row is None:
            raise ValueError("SEC original filing source lineage is invalid")
        try:
            accepted = _aware(
                datetime.fromisoformat(row["acceptanceDateTime"].replace("Z", "+00:00")),
                "SEC acceptance",
            )
            report_date = date.fromisoformat(row["reportDate"])
        except ValueError as error:
            raise ValueError("SEC original filing source lineage is invalid") from error
        if (
            accepted != evidence.accepted_at
            or report_date != collected.report_date
            or row["form"] != collected.form
        ):
            raise ValueError("SEC original filing source lineage is invalid")
        listing = SecFilingSharesProvider._json(pages[-2]).get("directory")
        items = listing.get("item") if isinstance(listing, dict) else None
        if not isinstance(items, list):
            raise ValueError("SEC original filing source lineage is invalid")
        try:
            instance = _unique_instance_name(items)
        except ValueError as error:
            raise ValueError("SEC original filing source lineage is invalid") from error
        if evidence.source_url != directory + instance:
            raise ValueError("SEC original filing source lineage is invalid")

    @staticmethod
    def _manifest(collected: CollectedFilingShares) -> dict[str, object]:
        evidence = collected.evidence
        if (
            not isinstance(collected, CollectedFilingShares)
            or not collected.pages
            or collected.pages[-1].kind != "extracted_xbrl"
            or collected.pages[-1].url != evidence.source_url
            or collected.pages[-1].sha256 != evidence.source_sha256
        ):
            raise ValueError("SEC original filing archive input is invalid")
        pages = []
        for index, page in enumerate(collected.pages, start=1):
            if (
                not isinstance(page, RawFilingPage)
                or page.sha256 != hashlib.sha256(page.content).hexdigest()
                or not 0 < len(page.content) <= _MAX_BYTES
                or _aware(page.received_at, "page received_at") > evidence.received_at
            ):
                raise ValueError("SEC original filing archive page is invalid")
            pages.append(
                {
                    "sequence": index,
                    "kind": page.kind,
                    "url": page.url,
                    "sha256": page.sha256,
                    "bytes": len(page.content),
                    "received_at": page.received_at.isoformat(),
                }
            )
        SecFilingSharesArchive._verify_source_lineage(collected)
        return {
            "schema_version": 1,
            "cik": evidence.cik,
            "accession": evidence.accession,
            "form": collected.form,
            "report_date": collected.report_date.isoformat(),
            "accepted_at": evidence.accepted_at.isoformat(),
            "received_at": evidence.received_at.isoformat(),
            "source_url": evidence.source_url,
            "source_sha256": evidence.source_sha256,
            "facts": [
                {**asdict(fact), "period_end": fact.period_end.isoformat()}
                for fact in evidence.facts
            ],
            "pages": pages,
        }

    def publish(
        self,
        collected: CollectedFilingShares,
        *,
        allow_raw_storage: bool,
    ) -> Path:
        if allow_raw_storage is not True:
            raise PermissionError("SEC original filing raw-storage authority is required")
        manifest = self._manifest(collected)
        recomputed = parse_extracted_xbrl_shares(
            collected.pages[-1].content,
            cik=collected.evidence.cik,
            accession=collected.evidence.accession,
            accepted_at=collected.evidence.accepted_at,
            received_at=collected.evidence.received_at,
            source_url=collected.evidence.source_url,
        )
        if recomputed != collected.evidence:
            raise ValueError("SEC original filing archive projection disagrees")
        digest = hashlib.sha256(_canonical(manifest)).hexdigest()
        relative = Path("sec-filing-shares-v2") / digest
        destination = self.runtime_root / relative
        staging = self.root / f".{digest}.staging-{uuid4().hex}"
        os.mkdir(staging, 0o700)
        try:
            for sequence, page in enumerate(collected.pages, start=1):
                _write(staging / f"page-{sequence:04d}.bin", page.content)
            _write(staging / "manifest.json", _canonical(manifest))
            _fsync_directory(staging)
            if destination.exists() or destination.is_symlink():
                if self.verify(relative) != collected:
                    raise ValueError("SEC original filing archive identity conflict")
                return relative
            os.replace(staging, destination)
            _fsync_directory(self.root)
            return relative
        finally:
            if staging.exists():
                _cleanup(staging)

    def find(self, *, cik: int, accession: str) -> Path | None:
        """Reuse only a fully verified archive for the exact issuer filing.

        The SEC submissions index can evolve after a filing was first fetched,
        so an already archived filing is located by identity instead of by a
        predicted content hash.  Corrupt matching archives fail closed.
        """

        if type(cik) is not int or cik <= 0 or not _ACCESSION.fullmatch(accession):
            raise ValueError("SEC filing identity is invalid")
        matches: list[tuple[Path, CollectedFilingShares]] = []
        for folder in self.root.iterdir():
            if re.fullmatch(r"[0-9a-f]{64}", folder.name) is None:
                continue
            relative = Path("sec-filing-shares-v2") / folder.name
            try:
                manifest = json.loads(_read(folder / "manifest.json", _MAX_BYTES))
            except (OSError, ValueError, json.JSONDecodeError) as error:
                raise ValueError("SEC original filing archive integrity failed") from error
            if not isinstance(manifest, dict):
                raise ValueError("SEC original filing archive integrity failed")
            if manifest.get("cik") == cik and manifest.get("accession") == accession:
                matches.append((relative, self.verify(relative)))
        if not matches:
            return None
        reference = matches[0][1].evidence
        if any(
            item.evidence.accepted_at != reference.accepted_at
            or item.evidence.source_sha256 != reference.source_sha256
            or item.evidence.facts != reference.facts
            for _, item in matches[1:]
        ):
            raise ValueError("SEC original filing archive identity conflict")
        return min(matches, key=lambda item: item[1].evidence.received_at)[0]

    def verify(self, relative: Path) -> CollectedFilingShares:
        if (
            not isinstance(relative, Path)
            or len(relative.parts) != 2
            or relative.parts[0] != "sec-filing-shares-v2"
            or re.fullmatch(r"[0-9a-f]{64}", relative.parts[1]) is None
        ):
            raise ValueError("SEC original filing archive path is invalid")
        folder = self.runtime_root / relative
        try:
            _require_directory(folder)
            content = _read(folder / "manifest.json", _MAX_BYTES)
            manifest = json.loads(content)
            if (
                not isinstance(manifest, dict)
                or set(manifest)
                != {
                    "schema_version",
                    "cik",
                    "accession",
                    "form",
                    "report_date",
                    "accepted_at",
                    "received_at",
                    "source_url",
                    "source_sha256",
                    "facts",
                    "pages",
                }
                or manifest["schema_version"] != 1
                or hashlib.sha256(_canonical(manifest)).hexdigest() != relative.parts[1]
                or not isinstance(manifest["pages"], list)
                or not 0 < len(manifest["pages"]) <= 32
            ):
                raise ValueError("SEC original filing archive integrity failed")
            if {path.name for path in folder.iterdir()} != {
                "manifest.json",
                *(f"page-{index:04d}.bin" for index in range(1, len(manifest["pages"]) + 1)),
            }:
                raise ValueError("SEC original filing archive integrity failed")
            pages = []
            for index, page in enumerate(manifest["pages"], start=1):
                payload = _read(folder / f"page-{index:04d}.bin", _MAX_BYTES)
                if (
                    not isinstance(page, dict)
                    or page.get("sequence") != index
                    or page.get("bytes") != len(payload)
                    or page.get("sha256") != hashlib.sha256(payload).hexdigest()
                ):
                    raise ValueError("SEC original filing archive integrity failed")
                pages.append(
                    RawFilingPage(
                        page["kind"],
                        page["url"],
                        payload,
                        page["sha256"],
                        _aware(datetime.fromisoformat(page["received_at"]), "page received_at"),
                    )
                )
            evidence = parse_extracted_xbrl_shares(
                pages[-1].content,
                cik=manifest["cik"],
                accession=manifest["accession"],
                accepted_at=datetime.fromisoformat(manifest["accepted_at"]),
                received_at=datetime.fromisoformat(manifest["received_at"]),
                source_url=manifest["source_url"],
            )
            collected = CollectedFilingShares(
                evidence,
                date.fromisoformat(manifest["report_date"]),
                manifest["form"],
                tuple(pages),
            )
            if self._manifest(collected) != manifest:
                raise ValueError("SEC original filing archive projection disagrees")
            return collected
        except (
            OSError,
            TypeError,
            KeyError,
            IndexError,
            ValueError,
            json.JSONDecodeError,
        ) as error:
            raise ValueError("SEC original filing archive integrity failed") from error


def parse_extracted_xbrl_shares(
    content: bytes,
    *,
    cik: int,
    accession: str,
    accepted_at: datetime,
    received_at: datetime,
    source_url: str,
) -> FilingSharesEvidence:
    """Retain class dimensions and original-filing provenance, never impute shares."""

    if type(cik) is not int or cik <= 0 or not _ACCESSION.fullmatch(accession):
        raise ValueError("SEC filing identity is invalid")
    expected_prefix = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"
    if (
        type(source_url) is not str
        or not source_url.startswith(expected_prefix)
        or not source_url.endswith(".xml")
        or ".." in source_url
    ):
        raise ValueError("SEC filing source URL is invalid")
    accepted = _aware(accepted_at, "accepted_at")
    received = _aware(received_at, "received_at")
    if received < accepted:
        raise ValueError("SEC filing was received before acceptance")
    if type(content) is not bytes or not 0 < len(content) <= _MAX_BYTES:
        raise ValueError("SEC extracted XBRL instance size is invalid")
    if b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
        raise ValueError("SEC extracted XBRL DTD is not supported")
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as error:
        raise ValueError("SEC extracted XBRL instance is invalid XML") from error
    if root.tag != f"{{{_XBRLI}}}xbrl":
        raise ValueError("SEC extracted XBRL instance root is invalid")

    share_items = [
        item
        for item in root
        if _local(item.tag) in _SHARE_TAGS
        and (
            item.tag.startswith("{http://xbrl.sec.gov/dei/")
            or item.tag.startswith("{http://fasb.org/us-gaap/")
        )
    ]
    # DEI cover-page counts are exact and identify the legal stock class. GAAP
    # statement amounts commonly use rounded millions and unrelated equity
    # dimensions; they must not override a cover-page disclosure.
    dei_items = [
        item for item in share_items if _local(item.tag) == "EntityCommonStockSharesOutstanding"
    ]
    share_items = dei_items or share_items
    relevant_contexts = {item.get("contextRef") for item in share_items}
    contexts: dict[str, tuple[date, str | None]] = {}
    for context in root.findall(f"{{{_XBRLI}}}context"):
        context_id = context.get("id")
        if context_id not in relevant_contexts:
            continue
        identifier = context.find(f"{{{_XBRLI}}}entity/{{{_XBRLI}}}identifier")
        if not context_id or identifier is None or identifier.text is None:
            raise ValueError("SEC share context identity is invalid")
        if identifier.get("scheme") != "http://www.sec.gov/CIK" or int(identifier.text) != cik:
            raise ValueError("SEC share context CIK disagrees")
        instant = context.find(f"{{{_XBRLI}}}period/{{{_XBRLI}}}instant")
        if instant is None or instant.text is None:
            continue
        try:
            period_end = date.fromisoformat(instant.text)
        except ValueError as error:
            raise ValueError("SEC share period is invalid") from error
        if period_end > accepted.date():
            raise ValueError("SEC share period follows filing acceptance")
        members = context.findall(f".//{{{_XBRLDI}}}explicitMember")
        typed = context.findall(f".//{{{_XBRLDI}}}typedMember")
        scenario = context.find(f"{{{_XBRLI}}}scenario")
        if typed or scenario is not None or len(members) > 1:
            raise ValueError("SEC share context has unsupported dimension")
        member = None
        if members:
            axis = members[0].get("dimension", "")
            if _local(axis).split(":")[-1] not in _CLASS_AXES:
                raise ValueError("SEC share context has unsupported dimension")
            member = (members[0].text or "").strip()
            if not member or ":" not in member:
                raise ValueError("SEC share class member is invalid")
        if context_id in contexts:
            raise ValueError("duplicate SEC share context")
        contexts[context_id] = (period_end, member)

    share_units: set[str] = set()
    for unit in root.findall(f"{{{_XBRLI}}}unit"):
        unit_id = unit.get("id")
        measures = unit.findall(f"{{{_XBRLI}}}measure")
        if (
            unit_id
            and len(measures) == 1
            and (measures[0].text or "").strip()
            in {
                "xbrli:shares",
                "shares",
            }
        ):
            share_units.add(unit_id)

    selected: dict[tuple[date, str | None], FilingShareFact] = {}
    for item in share_items:
        context_id = item.get("contextRef", "")
        if context_id not in contexts:
            continue
        if item.get("unitRef") not in share_units:
            raise ValueError("SEC share unit is not shares")
        decimals = item.get("decimals")
        if decimals != "INF" and (decimals is None or not decimals.isdigit()):
            raise ValueError("SEC share count is rounded or imprecise")
        try:
            numeric = Decimal((item.text or "").strip().replace(",", ""))
        except InvalidOperation as error:
            raise ValueError("SEC share count is invalid") from error
        if not numeric.is_finite() or numeric <= 0 or numeric != numeric.to_integral_value():
            raise ValueError("SEC share count is invalid")
        period_end, member = contexts[context_id]
        fact = FilingShareFact(period_end, member, int(numeric), _local(item.tag), context_id)
        key = (period_end, member)
        previous = selected.get(key)
        if previous is not None and previous.shares != fact.shares:
            raise ValueError("SEC filing has conflicting share counts")
        selected[key] = previous or fact
    return FilingSharesEvidence(
        cik=cik,
        accession=accession,
        accepted_at=accepted,
        received_at=received,
        source_url=source_url,
        source_sha256=hashlib.sha256(content).hexdigest(),
        facts=tuple(
            sorted(selected.values(), key=lambda fact: (fact.period_end, fact.class_member or ""))
        ),
    )


def resolve_filing_share_count(
    evidence: FilingSharesEvidence,
    *,
    decision_at: datetime,
) -> ResolvedFilingShares | None:
    """Return a market-cap candidate only with an undimensioned total.

    A multi-class sum is not a valuation: different classes can have different
    prices, conversion rights or economic claims. Those filings remain auditable
    but deliberately unresolved until class rights and prices are proven. Even
    one isolated class member does not prove it is the issuer-wide total.
    """

    if _aware(decision_at, "decision_at") < evidence.accepted_at or not evidence.facts:
        return None
    period_end = max(fact.period_end for fact in evidence.facts)
    latest = [fact for fact in evidence.facts if fact.period_end == period_end]
    class_counts = {fact.class_member: fact.shares for fact in latest if fact.class_member}
    undimensioned = [fact.shares for fact in latest if fact.class_member is None]
    if len(class_counts) > 1 or not undimensioned:
        return None
    if class_counts and undimensioned[0] != next(iter(class_counts.values())):
        return None
    return ResolvedFilingShares(
        shares=undimensioned[0],
        period_end=period_end,
        available_at=evidence.accepted_at,
        accession=evidence.accession,
        source_sha256=evidence.source_sha256,
    )
