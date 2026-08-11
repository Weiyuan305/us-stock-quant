from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta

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

OPENFDA_ENDPOINTS = {
    "drug": "https://api.fda.gov/drug/enforcement.json",
    "device": "https://api.fda.gov/device/enforcement.json",
}
_SENSITIVE_VALUE = re.compile(r"key|secret|token|authorization|bearer(?:\s|$)", re.IGNORECASE)
_MAX_CURSOR_BYTES = 4096
_MAX_VENDOR_TEXT = 200
_OFFICIAL_RECALL_URL = "https://www.fda.gov/safety/recalls-market-withdrawals-safety-alerts"


class OpenFdaNewsProvider:
    name = "openfda"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]

    def __init__(
        self,
        *,
        client: NewsHttpClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client or NewsHttpClient(self.name)
        self._clock = clock

    def __repr__(self) -> str:
        return "OpenFdaNewsProvider(configured=True)"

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

    def _get_json(self, url: str, params: Mapping[str, object]) -> object:
        failure: tuple[str, bool, int | None, float | None] | None = None
        try:
            return self._client.get_json(url, params=params)
        except Exception as error:
            failure = self._safe_client_error(error)
        assert failure is not None
        category, retryable, status_code, retry_after = failure
        if category == "invalid_response" and status_code == 404:
            return {"results": []}
        raise ProviderError(
            "openFDA News request failed.",
            category=category,
            retryable=retryable,
            status_code=status_code,
            retry_after_seconds=retry_after,
        ) from None

    @staticmethod
    def _cursor(value: str | None) -> dict[str, str | None]:
        if value is None:
            return {"drug": None, "device": None}
        result: dict[str, str | None] = {}
        invalid = False
        try:
            if len(value.encode()) > _MAX_CURSOR_BYTES:
                raise ValueError
            padded = value + "=" * (-len(value) % 4)
            decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
            if len(decoded) > _MAX_CURSOR_BYTES:
                raise ValueError
            payload = json.loads(decoded)
            if not isinstance(payload, dict) or set(payload) != {"drug", "device"}:
                raise ValueError
            for dataset in ("drug", "device"):
                raw = payload[dataset]
                if raw is None:
                    result[dataset] = None
                elif isinstance(raw, str) and date.fromisoformat(raw).isoformat() == raw:
                    result[dataset] = raw
                else:
                    raise ValueError
            if OpenFdaNewsProvider._encode_cursor(result) != value:
                raise ValueError
        except Exception:
            invalid = True
        if invalid:
            raise ValueError("invalid openFDA news cursor") from None
        return result

    @staticmethod
    def _encode_cursor(state: Mapping[str, str | None]) -> str:
        encoded = json.dumps(
            {"drug": state["drug"], "device": state["device"]},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        cursor = base64.urlsafe_b64encode(encoded).decode().rstrip("=")
        if len(cursor.encode()) > _MAX_CURSOR_BYTES:
            raise ValueError("invalid openFDA news cursor")
        return cursor

    @staticmethod
    def _bounded_text(
        value: object, *, required: bool = False, maximum: int = _MAX_VENDOR_TEXT
    ) -> str | None:
        if isinstance(value, str) and (normalized := " ".join(value.split())):
            if len(normalized) <= maximum and _SENSITIVE_VALUE.search(normalized) is None:
                return normalized
        if required:
            raise ValueError("provider text is invalid")
        return None

    @classmethod
    def _provider_id(cls, value: object) -> str:
        normalized = cls._bounded_text(value, required=True)
        assert normalized is not None
        if "?" in normalized:
            raise ValueError("provider ID is invalid")
        return normalized

    @staticmethod
    def _report_date(value: object) -> datetime:
        parsed: datetime | None = None
        if isinstance(value, str) and value.strip():
            try:
                parsed = datetime.strptime(value.strip(), "%Y%m%d").replace(tzinfo=UTC)
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if parsed is None:
            raise ValueError("report date is invalid") from None
        return parsed

    @classmethod
    def _root_rows(cls, payload: object, *, cap: int) -> tuple[list[object], str | None]:
        rows: list[object] | None = None
        last_updated: str | None = None
        invalid = False
        try:
            if isinstance(payload, Mapping):
                results = payload.get("results")
                if isinstance(results, list):
                    rows = []
                    iterator = iter(results)
                    for _ in range(cap + 1):
                        try:
                            rows.append(next(iterator))
                        except StopIteration:
                            break
                    if len(rows) > cap:
                        invalid = True
                meta = payload.get("meta")
                if isinstance(meta, Mapping):
                    last_updated = cls._bounded_text(meta.get("last_updated"))
        except Exception:
            invalid = True
        if rows is None or invalid:
            raise ProviderError(
                "openFDA News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            ) from None
        return rows, last_updated

    def _item(
        self,
        raw: object,
        *,
        dataset: str,
        dataset_last_updated: str | None,
        fetched_at: datetime,
    ) -> ProviderNewsItem:
        if not isinstance(raw, Mapping):
            raise ValueError("enforcement row must be an object")
        recall_number = self._provider_id(raw.get("recall_number"))
        classification = self._bounded_text(raw.get("classification"), required=True)
        product_type = self._bounded_text(raw.get("product_type"), required=True)
        recalling_firm = self._bounded_text(raw.get("recalling_firm"), required=True)
        status = self._bounded_text(raw.get("status"), required=True)
        affected = self._bounded_text(raw.get("product_description"), required=True, maximum=600)
        assert classification and product_type and recalling_firm and status and affected
        reason = raw.get("reason_for_recall")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("recall reason is invalid")
        excerpt = (
            " ".join(reason.split())[:600] if isinstance(reason, str) and reason.strip() else None
        )
        metadata: dict[str, str] = {
            "dataset": dataset,
            "recalling_firm": recalling_firm,
            "classification": classification,
            "status": status,
            "affected_products": affected,
            "product_type": product_type,
        }
        if dataset_last_updated is not None:
            metadata["dataset_last_updated"] = dataset_last_updated
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=f"{dataset}:{recall_number}",
            source_name="U.S. Food and Drug Administration",
            url=_OFFICIAL_RECALL_URL,
            title=f"{classification} {product_type} recall — {recalling_firm}",
            excerpt=excerpt,
            published_at=self._report_date(raw.get("report_date")),
            fetched_at=fetched_at,
            symbols=(),
            is_official=True,
            metadata=metadata,
        )

    def _dataset(
        self,
        dataset: str,
        payload: object,
        *,
        fetched_at: datetime,
        seen_ids: set[str],
        result_limit: int,
    ) -> tuple[list[ProviderNewsItem], list[RejectedProviderItem]]:
        rows, last_updated = self._root_rows(payload, cap=result_limit)
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        for raw in rows:
            raw_id: str | None = None
            try:
                if isinstance(raw, Mapping):
                    raw_id = self._provider_id(raw.get("recall_number"))
                item = self._item(
                    raw,
                    dataset=dataset,
                    dataset_last_updated=last_updated,
                    fetched_at=fetched_at,
                )
            except Exception:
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
            assert item.provider_item_id is not None
            if item.provider_item_id in seen_ids:
                continue
            seen_ids.add(item.provider_item_id)
            items.append(item)
        return items, rejected

    @staticmethod
    def _params(request: NewsFetchRequest) -> dict[str, object]:
        return {
            "search": (
                f"report_date:[{request.since.astimezone(UTC):%Y%m%d} "
                f"TO {request.until.astimezone(UTC):%Y%m%d}]"
            ),
            "limit": min(request.limit, 100),
        }

    def _fetch_datasets(
        self,
        request: NewsFetchRequest,
        datasets: tuple[str, ...],
    ) -> NewsFetchPage:
        state = self._cursor(request.cursor)
        completed = request.until.astimezone(UTC).date().isoformat()
        fetched_at = self._clock().astimezone(UTC)
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        seen_ids: set[str] = set()
        calls = 0
        for dataset in datasets:
            if state[dataset] == completed:
                continue
            payload = self._get_json(OPENFDA_ENDPOINTS[dataset], self._params(request))
            calls += 1
            mapped, quarantined = self._dataset(
                dataset,
                payload,
                fetched_at=fetched_at,
                seen_ids=seen_ids,
                result_limit=min(request.limit, 100),
            )
            items.extend(mapped)
            rejected.extend(quarantined)
            state[dataset] = completed
        return NewsFetchPage(tuple(items), self._encode_cursor(state), calls, True, tuple(rejected))

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        return self._fetch_datasets(request, ("drug", "device"))

    def probe(self) -> NewsProviderProbe:
        now = self._clock().astimezone(UTC)
        request = NewsFetchRequest(
            since=now - timedelta(days=1),
            until=now,
            universe=(),
            cursor=None,
            limit=1,
            scope="all",
        )
        failure: ProviderError | None = None
        try:
            self._fetch_datasets(request, ("drug",))
        except ProviderError as error:
            failure = error
        if failure is None:
            return NewsProviderProbe(self.name, True, NewsProviderState.HEALTHY, self.capabilities)
        if failure.status_code in {401, 403} or failure.category == "authentication":
            state = NewsProviderState.UNAVAILABLE
            message = "openFDA News access is unavailable."
        elif (
            failure.status_code == 429
            or failure.retryable
            or (failure.status_code is not None and 500 <= failure.status_code <= 599)
        ):
            state = NewsProviderState.DEGRADED
            message = "openFDA News is temporarily unavailable."
        else:
            state = NewsProviderState.UNAVAILABLE
            message = "openFDA News returned an invalid response."
        return NewsProviderProbe(self.name, True, state, self.capabilities, message)
