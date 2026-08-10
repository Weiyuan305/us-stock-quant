from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from us_stock_quant.application import news_ai
from us_stock_quant.application.news_ai import (
    AIEnrichmentService,
    DisabledNewsAnalyzer,
    NewsAIError,
    OpenAICompatibleNewsAnalyzer,
)
from us_stock_quant.domain.news import (
    NewsAnalysis,
    NewsEventType,
    NewsEventVersion,
    NewsImportance,
    ResolvedSymbol,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.news_repositories import (
    AiAnalysisRecord,
    EventSymbolRecord,
    EventVersionRecord,
    NewsRepository,
    SourceItemRecord,
)
from us_stock_quant.infrastructure.orm import NewsAiAnalysisORM

NOW = datetime(2026, 8, 10, 16, 30, tzinfo=UTC)
API_KEY = "test-only-private-key"
MODEL = "research-model-v1"
BASE_URL = "https://llm.example/v1"


def _valid_payload() -> dict[str, Any]:
    return {
        "summary_zh": "公司提交了重要监管文件，影响仍需结合后续披露判断。",
        "confirmed_facts": ["公司提交了 8-K。"],
        "impact_direction": "mixed",
        "horizon": "days",
        "catalysts": ["后续正式披露"],
        "risks": ["信息仍不完整"],
        "uncertainties": ["市场反应存在不确定性"],
        "needs_human_review": ["核对原始监管文件"],
    }


def _completion(payload: object | None = None, *, content: str | None = None) -> dict[str, Any]:
    if content is None:
        content = json.dumps(_valid_payload() if payload is None else payload, ensure_ascii=False)
    return {"choices": [{"message": {"content": content}}]}


@pytest.fixture
def repository(tmp_path: Path) -> NewsRepository:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    return NewsRepository(database)


@pytest.fixture
def eligible_event(repository: NewsRepository) -> EventVersionRecord:
    source = SourceItemRecord(
        id="source-ai-1",
        provider="sec",
        provider_item_id="filing-1",
        idempotency_key="sec:filing-1",
        source_name="SEC",
        canonical_url="https://www.sec.gov/example",
        title="Apple files an 8-K",
        excerpt="The company filed a current report.",
        published_at=NOW,
        event_at=None,
        fetched_at=NOW,
        content_hash="content-ai-1",
        is_official=True,
        metadata={"category": "filing"},
    )
    event = EventVersionRecord(
        id="event-ai-1",
        cluster_id="cluster-ai-1",
        version=1,
        title="Apple files an 8-K",
        summary="The company filed a current report.",
        event_type=NewsEventType.SEC_FILING,
        importance=NewsImportance.HIGH,
        importance_score=82,
        importance_reasons=(),
        official=True,
        conflicting_sources=False,
        low_confidence=False,
        published_at=NOW,
        event_at=NOW - timedelta(minutes=5),
        first_seen_at=NOW,
        last_seen_at=NOW,
        created_at=NOW,
        source_ids=(source.id,),
        symbols=(EventSymbolRecord("AAPL", 1.0, "cik", True, True),),
    )
    repository.add_source_item(source)
    assert repository.add_event_version(event) is True
    return event


class _Analyzer:
    def __init__(self, result: NewsAnalysis | BaseException, *, model: str = MODEL) -> None:
        self.model = model
        self.result = result
        self.calls: list[NewsEventVersion] = []

    def analyze(self, event: NewsEventVersion) -> NewsAnalysis:
        self.calls.append(event)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class _DomainOnlyAnalyzer:
    model = MODEL

    def __init__(self) -> None:
        self.received: NewsEventVersion | None = None

    def analyze(self, event: NewsEventVersion) -> NewsAnalysis:
        assert type(event) is NewsEventVersion
        self.received = event
        return _analysis()


def _analysis() -> NewsAnalysis:
    payload = _valid_payload()
    return NewsAnalysis(
        summary_zh=payload["summary_zh"],
        confirmed_facts=tuple(payload["confirmed_facts"]),
        impact_direction=payload["impact_direction"],
        horizon=payload["horizon"],
        catalysts=tuple(payload["catalysts"]),
        risks=tuple(payload["risks"]),
        uncertainties=tuple(payload["uncertainties"]),
        needs_human_review=tuple(payload["needs_human_review"]),
    )


def _http_analyzer(handler) -> tuple[OpenAICompatibleNewsAnalyzer, httpx.Client]:  # type: ignore[no-untyped-def]
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    analyzer = OpenAICompatibleNewsAnalyzer(
        BASE_URL,
        SecretStr(API_KEY),
        MODEL,
        client=client,
    )
    return analyzer, client


def test_disabled_ai_leaves_event_available(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    analyzer = DisabledNewsAnalyzer()
    service = AIEnrichmentService(analyzer, repository, clock=lambda: NOW)

    assert service.enrich(eligible_event) is None
    assert analyzer.model == "disabled"
    assert repository.get_event(eligible_event.id) is not None


def test_noneligible_event_does_not_call_or_write(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    analyzer = _Analyzer(_analysis())
    ordinary = replace(
        eligible_event,
        importance=NewsImportance.NORMAL,
        symbols=(EventSymbolRecord("AAPL", 1.0, "provider_symbol", False, False),),
    )

    assert AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(ordinary) is None
    assert analyzer.calls == []
    assert repository.get_ai_analysis(ordinary.id, ordinary.version, "news-v1", MODEL) is None


def test_ai_persists_only_valid_structured_chinese_analysis(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    service = AIEnrichmentService(_Analyzer(_analysis()), repository, clock=lambda: NOW)

    record = service.enrich(eligible_event)

    assert record is not None
    assert record.state == "succeeded"
    assert record.analysis == _valid_payload()
    assert record.analysis["impact_direction"] == "mixed"
    assert record.analysis["horizon"] == "days"
    assert record.analysis["confirmed_facts"] == ["公司提交了 8-K。"]
    assert record.prompt_version == "news-v1"
    assert record.safe_error is None
    assert repository.get_event(eligible_event.id) is not None


def test_service_accepts_domain_event_version(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    domain_event = NewsEventVersion(
        id=eligible_event.id,
        cluster_id=eligible_event.cluster_id,
        version=eligible_event.version,
        title=eligible_event.title,
        summary=eligible_event.summary,
        event_type=eligible_event.event_type,
        importance=eligible_event.importance,
        importance_score=eligible_event.importance_score,
        importance_contributions=(),
        official=eligible_event.official,
        conflicting_sources=eligible_event.conflicting_sources,
        low_confidence=eligible_event.low_confidence,
        published_at=eligible_event.published_at,
        first_seen_at=eligible_event.first_seen_at,
        last_seen_at=eligible_event.last_seen_at,
        source_ids=eligible_event.source_ids,
        symbols=(ResolvedSymbol("AAPL", 1.0, "cik"),),
        event_at=eligible_event.event_at,
    )

    record = AIEnrichmentService(_Analyzer(_analysis()), repository, clock=lambda: NOW).enrich(
        domain_event
    )

    assert record is not None
    assert record.event_id == domain_event.id
    assert record.event_version == domain_event.version


def test_persisted_event_is_converted_to_privacy_safe_domain_event_before_analysis(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    analyzer = _DomainOnlyAnalyzer()

    record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)

    assert record is not None and record.state == "succeeded"
    received = analyzer.received
    assert received is not None
    assert received.importance_contributions == eligible_event.importance_reasons
    assert received.symbols == (ResolvedSymbol("AAPL", 1.0, "cik"),)
    assert not hasattr(received.symbols[0], "is_holding")
    assert not hasattr(received.symbols[0], "is_top30")


def test_domain_conversion_value_error_propagates_before_analyzer_boundary(
    repository: NewsRepository,
    eligible_event: EventVersionRecord,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    analyzer = _Analyzer(_analysis())

    def invalid_domain_event(_: object) -> NewsEventVersion:
        raise ValueError("invalid persisted domain value")

    monkeypatch.setattr(news_ai, "_domain_event", invalid_domain_event)

    with pytest.raises(ValueError, match="invalid persisted domain value"):
        AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)

    assert analyzer.calls == []
    assert repository.get_ai_analysis(eligible_event.id, 1, "news-v1", MODEL) is None
    stored = repository.get_event(eligible_event.id)
    assert stored is not None and stored.event == eligible_event


def test_request_is_exact_bounded_and_omits_private_selection_context(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=_completion())

    analyzer, client = _http_analyzer(handler)
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert record is not None and record.state == "succeeded"
    request: httpx.Request = captured["request"]
    body = captured["body"]
    assert request.method == "POST"
    assert str(request.url) == f"{BASE_URL}/chat/completions"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    assert request.headers["content-type"].startswith("application/json")
    assert set(body) == {"model", "messages", "temperature", "response_format"}
    assert body["model"] == MODEL
    assert body["temperature"] == 0.1
    assert body["response_format"] == {"type": "json_object"}
    assert [message["role"] for message in body["messages"]] == ["system", "user"]
    system_message = body["messages"][0]["content"]
    assert "简体中文" in system_message
    assert "仅使用" in system_message
    assert "确认事实" in system_message
    assert "推断" in system_message
    assert "思维链" in system_message
    assert "买入" in system_message and "卖出" in system_message
    for field_name in _valid_payload():
        assert field_name in system_message
    for enum_value in (
        "positive",
        "negative",
        "mixed",
        "uncertain",
        "intraday",
        "days",
        "weeks",
        "long_term",
    ):
        assert enum_value in system_message
    assert "800" in system_message
    assert "12" in system_message
    assert "10" in system_message
    user_facts = json.loads(body["messages"][1]["content"])
    assert user_facts == {
        "title": eligible_event.title,
        "summary": eligible_event.summary,
        "event_type": eligible_event.event_type.value,
        "importance": eligible_event.importance.value,
        "importance_score": eligible_event.importance_score,
        "official": eligible_event.official,
        "conflicting_sources": eligible_event.conflicting_sources,
        "low_confidence": eligible_event.low_confidence,
        "published_at": eligible_event.published_at.isoformat(),
        "event_at": eligible_event.event_at.isoformat(),
        "tickers": ["AAPL"],
    }
    rendered = json.dumps(body, ensure_ascii=False).lower()
    for forbidden in (
        "shares",
        "cost_basis",
        "target_weight",
        "rank",
        "is_holding",
        "is_top30",
        "match_basis",
        "importance_reasons",
        "selection_reason",
        "api_key",
        "request_headers",
    ):
        assert forbidden not in rendered
    assert all(value == 45.0 for value in request.extensions["timeout"].values())


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, {"code": "ai_auth_failed", "retryable": False}),
        (403, {"code": "ai_auth_failed", "retryable": False}),
        (429, {"code": "ai_rate_limited", "retryable": True}),
        (500, {"code": "ai_unavailable", "retryable": True}),
        (503, {"code": "ai_unavailable", "retryable": True}),
        (400, {"code": "ai_request_failed", "retryable": False}),
    ],
)
def test_http_failures_append_only_fixed_safe_error(
    repository: NewsRepository,
    eligible_event: EventVersionRecord,
    status: int,
    expected: dict[str, Any],
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=f"private response {API_KEY}")

    analyzer, client = _http_analyzer(handler)
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert record is not None
    assert record.state == "failed"
    assert record.analysis == {}
    assert record.safe_error == expected
    assert API_KEY not in repr(record)
    assert repository.get_event(eligible_event.id) is not None


def test_transport_failure_is_retryable_and_event_survives(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"private transport {API_KEY}", request=request)

    analyzer, client = _http_analyzer(handler)
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert record is not None
    assert record.safe_error == {"code": "ai_unavailable", "retryable": True}
    assert API_KEY not in repr(record)
    assert repository.get_event(eligible_event.id) is not None


def test_timeout_failure_is_retryable(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("private timeout", request=request)

    analyzer, client = _http_analyzer(handler)
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert record is not None
    assert record.safe_error == {"code": "ai_unavailable", "retryable": True}


def test_malformed_content_encoding_is_an_invalid_response_without_raw_error(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    analyzer, client = _http_analyzer(
        lambda _: httpx.Response(
            200,
            headers={"content-encoding": "gzip"},
            content=f"not-gzip-{API_KEY}".encode(),
        )
    )
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert record is not None
    assert record.state == "failed"
    assert record.safe_error == {"code": "invalid_ai_response", "retryable": False}
    assert API_KEY not in repr(record)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": []}}]}),
        httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(_valid_payload())}},
                    {"message": {"content": json.dumps(_valid_payload())}},
                ]
            },
        ),
        httpx.Response(200, json=_completion(content="[]")),
        httpx.Response(
            200,
            json=_completion(content='{"summary_zh":"一","summary_zh":"二"}'),
        ),
        httpx.Response(200, json=_completion({**_valid_payload(), "extra": "forbidden"})),
        httpx.Response(200, json=_completion({**_valid_payload(), "summary_zh": "   "})),
        httpx.Response(200, json=_completion({**_valid_payload(), "confirmed_facts": "事实"})),
        httpx.Response(200, json=_completion({**_valid_payload(), "confirmed_facts": [1]})),
        httpx.Response(200, json=_completion({**_valid_payload(), "confirmed_facts": [""]})),
        httpx.Response(200, json=_completion({**_valid_payload(), "impact_direction": "up"})),
        httpx.Response(200, json=_completion({**_valid_payload(), "horizon": "year"})),
        httpx.Response(
            200,
            json=_completion({**_valid_payload(), "catalysts": [str(i) for i in range(11)]}),
        ),
        httpx.Response(200, json=_completion({**_valid_payload(), "summary_zh": "字" * 801})),
    ],
)
def test_invalid_response_shape_schema_or_domain_is_safely_recorded(
    repository: NewsRepository,
    eligible_event: EventVersionRecord,
    response: httpx.Response,
) -> None:
    analyzer, client = _http_analyzer(lambda _: response)
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert record is not None
    assert record.state == "failed"
    assert record.analysis == {}
    assert record.safe_error == {"code": "invalid_ai_response", "retryable": False}
    assert repository.get_event(eligible_event.id) is not None


def test_response_over_one_mib_is_rejected_before_json_parsing(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    oversized = b"{" + b" " * (1024 * 1024) + b"}"
    analyzer, client = _http_analyzer(lambda _: httpx.Response(200, content=oversized))
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert record is not None
    assert record.safe_error == {"code": "invalid_ai_response", "retryable": False}


def test_oversized_stream_stops_reading_after_one_mib_boundary(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    class OversizedStream(httpx.SyncByteStream):
        def __init__(self) -> None:
            self.yielded = 0

        def __iter__(self):  # type: ignore[no-untyped-def]
            for _ in range(512):
                self.yielded += 1
                yield b"x" * 4096

    stream = OversizedStream()
    analyzer, client = _http_analyzer(lambda _: httpx.Response(200, stream=stream))
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert record is not None
    assert record.safe_error == {"code": "invalid_ai_response", "retryable": False}
    assert stream.yielded == 257


def test_redirect_is_not_followed_and_is_a_safe_request_failure(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) > 1:
            raise AssertionError("redirect was followed")
        return httpx.Response(302, headers={"location": "https://other.example/private"})

    analyzer, client = _http_analyzer(handler)
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert calls == [f"{BASE_URL}/chat/completions"]
    assert record is not None
    assert record.safe_error == {"code": "ai_request_failed", "retryable": False}


def test_unexpected_analyzer_exception_uses_generic_safe_failure(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    analyzer = _Analyzer(RuntimeError(f"private failure {API_KEY}"))

    record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)

    assert record is not None
    assert record.safe_error == {"code": "ai_analysis_failed", "retryable": False}
    assert API_KEY not in repr(record)


@pytest.mark.parametrize(
    ("code", "retryable"),
    [
        ("invalid_ai_response", False),
        ("ai_auth_failed", False),
        ("ai_rate_limited", True),
        ("ai_unavailable", True),
        ("ai_request_failed", False),
    ],
)
def test_news_ai_error_accepts_only_fixed_safe_pairs(code: str, retryable: bool) -> None:
    error = NewsAIError(code, retryable=retryable)

    assert error.code == code
    assert error.retryable is retryable
    assert str(error) == "AI analysis failed"


@pytest.mark.parametrize(
    ("code", "retryable"),
    [
        (f"api_key={API_KEY}", False),
        ("ai_analysis_failed", False),
        ("ai_unavailable", False),
        ("ai_auth_failed", True),
        ("invalid_ai_response", 0),
        ("ai_rate_limited", 1),
        ("ai_unavailable", "true"),
        ("ai_request_failed", None),
    ],
)
def test_news_ai_error_rejects_unsafe_code_pair_or_non_bool_without_disclosure(
    code: str, retryable: object
) -> None:
    with pytest.raises(ValueError) as captured:
        NewsAIError(code, retryable=retryable)  # type: ignore[arg-type]

    rendered = f"{captured.value!s}{captured.value!r}"
    assert str(captured.value) == "news AI error configuration is invalid"
    assert code not in rendered
    assert API_KEY not in rendered
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None


class _UnsafeNewsAIErrorAnalyzer:
    model = MODEL

    def analyze(self, event: NewsEventVersion) -> NewsAnalysis:
        del event
        raise NewsAIError(f"api_key={API_KEY}", retryable=False)


def test_invalid_news_ai_error_propagates_without_record_or_secret_in_database(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    with pytest.raises(ValueError) as captured:
        AIEnrichmentService(_UnsafeNewsAIErrorAnalyzer(), repository, clock=lambda: NOW).enrich(
            eligible_event
        )

    rendered = f"{captured.value!s}{captured.value!r}"
    assert str(captured.value) == "news AI error configuration is invalid"
    assert API_KEY not in rendered
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert repository.get_ai_analysis(eligible_event.id, 1, "news-v1", MODEL) is None
    stored = repository.get_event(eligible_event.id)
    assert stored is not None and stored.event == eligible_event
    assert API_KEY not in repr(stored)
    with repository.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(NewsAiAnalysisORM)) == 0


@pytest.mark.parametrize(
    "error",
    [
        NotImplementedError("analyzer is not implemented"),
        NameError("missing analyzer name"),
        UnboundLocalError("unbound analyzer local"),
        ArithmeticError("analyzer arithmetic failure"),
        ZeroDivisionError("analyzer divided by zero"),
        AssertionError("port assertion"),
        TypeError("bad analyzer signature"),
        AttributeError("missing analyzer field"),
        KeyError("missing analyzer key"),
        IndexError("missing analyzer item"),
        ValueError("invalid analyzer value"),
    ],
)
def test_obvious_analyzer_programming_errors_propagate_without_failed_record(
    repository: NewsRepository,
    eligible_event: EventVersionRecord,
    error: BaseException,
) -> None:
    analyzer = _Analyzer(error)

    with pytest.raises(type(error)):
        AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)

    assert repository.get_ai_analysis(eligible_event.id, 1, "news-v1", MODEL) is None
    stored = repository.get_event(eligible_event.id)
    assert stored is not None and stored.event == eligible_event


def test_invalid_completion_body_is_never_persisted(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    analyzer, client = _http_analyzer(
        lambda _: httpx.Response(200, content=f"not-json-{API_KEY}".encode())
    )
    try:
        record = AIEnrichmentService(analyzer, repository, clock=lambda: NOW).enrich(eligible_event)
    finally:
        client.close()

    assert record is not None
    assert record.safe_error == {"code": "invalid_ai_response", "retryable": False}
    assert API_KEY not in repr(record)


def test_tuple_idempotency_returns_existing_success_without_second_call(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    analyzer = _Analyzer(_analysis())
    service = AIEnrichmentService(analyzer, repository, clock=lambda: NOW)

    first = service.enrich(eligible_event)
    second = service.enrich(eligible_event)

    assert second == first
    assert len(analyzer.calls) == 1


def test_persisted_failed_record_is_idempotent_without_retry(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    failing = _Analyzer(RuntimeError("failed once"))
    first = AIEnrichmentService(failing, repository, clock=lambda: NOW).enrich(eligible_event)
    succeeding = _Analyzer(_analysis())

    second = AIEnrichmentService(succeeding, repository, clock=lambda: NOW).enrich(eligible_event)

    assert first is not None and first.state == "failed"
    assert second == first
    assert succeeding.calls == []


def test_new_event_version_and_model_use_distinct_idempotency_tuples(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    first = AIEnrichmentService(_Analyzer(_analysis(), model="model-a"), repository).enrich(
        eligible_event
    )
    second = AIEnrichmentService(_Analyzer(_analysis(), model="model-b"), repository).enrich(
        eligible_event
    )
    newer = replace(
        eligible_event,
        id="event-ai-2",
        version=2,
        last_seen_at=NOW + timedelta(minutes=1),
        created_at=NOW + timedelta(minutes=1),
    )
    assert repository.add_event_version(newer) is True
    third = AIEnrichmentService(_Analyzer(_analysis(), model="model-a"), repository).enrich(newer)

    assert first is not None and second is not None and third is not None
    assert len({first.id, second.id, third.id}) == 3


def test_deterministic_id_and_injected_aware_time(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    record = AIEnrichmentService(_Analyzer(_analysis()), repository, clock=lambda: NOW).enrich(
        eligible_event
    )

    assert record is not None
    assert record.id == "news-ai-8ebb972c5e6ae0a0d40dd229"
    assert record.created_at == NOW
    assert record.created_at.utcoffset() == timedelta(0)


class _CollectingRepository:
    def __init__(self) -> None:
        self.records: list[AiAnalysisRecord] = []

    def get_ai_analysis(self, *key: object) -> None:
        del key
        return None

    def add_ai_analysis(self, record: AiAnalysisRecord) -> bool:
        self.records.append(record)
        return True


def test_deterministic_id_uses_unambiguous_tuple_serialization(
    eligible_event: EventVersionRecord,
) -> None:
    repository = _CollectingRepository()
    first_event = replace(eligible_event, id="a")
    second_event = replace(eligible_event, id="a\n1\nnews-v1\nx")

    first = AIEnrichmentService(
        _Analyzer(_analysis(), model="x\n1\nnews-v1\nb"),
        repository,
        clock=lambda: NOW,
    ).enrich(first_event)
    second = AIEnrichmentService(
        _Analyzer(_analysis(), model="b"),
        repository,
        clock=lambda: NOW,
    ).enrich(second_event)

    assert first is not None and second is not None
    assert first.id != second.id


def test_naive_clock_is_rejected_without_persisting(
    repository: NewsRepository, eligible_event: EventVersionRecord
) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        AIEnrichmentService(
            _Analyzer(_analysis()),
            repository,
            clock=lambda: datetime(2026, 8, 10, 16, 30),
        ).enrich(eligible_event)
    assert repository.get_ai_analysis(eligible_event.id, 1, "news-v1", MODEL) is None


class _RaceRepository:
    def __init__(self, winner: AiAnalysisRecord) -> None:
        self.winner = winner
        self.lookups = 0

    def get_ai_analysis(self, *key: object) -> AiAnalysisRecord | None:
        del key
        self.lookups += 1
        return None if self.lookups == 1 else self.winner

    def add_ai_analysis(self, record: AiAnalysisRecord) -> bool:
        del record
        return False


def test_insert_race_returns_tuple_winner() -> None:
    event = EventVersionRecord(
        id="event-race",
        cluster_id="cluster-race",
        version=1,
        title="Race",
        summary=None,
        event_type=NewsEventType.OTHER,
        importance=NewsImportance.HIGH,
        importance_score=80,
        importance_reasons=(),
        official=False,
        conflicting_sources=False,
        low_confidence=False,
        published_at=NOW,
        event_at=None,
        first_seen_at=NOW,
        last_seen_at=NOW,
        created_at=NOW,
        source_ids=("source-race",),
        symbols=(),
    )
    winner = AiAnalysisRecord(
        id="news-ai-race-winner",
        event_id=event.id,
        event_version=event.version,
        prompt_version="news-v1",
        model=MODEL,
        state="succeeded",
        analysis=_valid_payload(),
        safe_error=None,
        created_at=NOW,
    )
    repository = _RaceRepository(winner)

    result = AIEnrichmentService(_Analyzer(_analysis()), repository, clock=lambda: NOW).enrich(
        event
    )

    assert result is winner
    assert repository.lookups == 2


class _BrokenRepository:
    def __init__(self, *, fail_on: str) -> None:
        self.fail_on = fail_on

    def get_ai_analysis(self, *key: object) -> None:
        del key
        if self.fail_on == "get":
            raise RuntimeError("repository get failed")
        return None

    def add_ai_analysis(self, record: AiAnalysisRecord) -> bool:
        del record
        raise RuntimeError("repository insert failed")


@pytest.mark.parametrize("fail_on", ["get", "add"])
def test_repository_failures_propagate(fail_on: str) -> None:
    event = EventVersionRecord(
        id="event-broken-repo",
        cluster_id="cluster-broken-repo",
        version=1,
        title="Repository failure",
        summary=None,
        event_type=NewsEventType.OTHER,
        importance=NewsImportance.HIGH,
        importance_score=80,
        importance_reasons=(),
        official=False,
        conflicting_sources=False,
        low_confidence=False,
        published_at=NOW,
        event_at=None,
        first_seen_at=NOW,
        last_seen_at=NOW,
        created_at=NOW,
        source_ids=("source",),
        symbols=(),
    )

    failure = fail_on if fail_on == "get" else "insert"
    with pytest.raises(RuntimeError, match=f"repository {failure}"):
        AIEnrichmentService(
            _Analyzer(_analysis()), _BrokenRepository(fail_on=fail_on), clock=lambda: NOW
        ).enrich(event)


@pytest.mark.parametrize(
    "base_url",
    [
        "",
        "relative/v1",
        "ftp://llm.example/v1",
        "https:///missing-host",
        "https://user:password@llm.example/v1",
        "https://llm.example/v1?token=private",
        "https://llm.example/v1#fragment",
        "https://llm.example/v1?",
        "https://llm.example/v1#",
        "https://llm.example/" + "a" * 2049,
    ],
)
def test_constructor_rejects_unsafe_or_unbounded_base_url(base_url: str) -> None:
    with pytest.raises(ValueError, match="AI base URL"):
        OpenAICompatibleNewsAnalyzer(base_url, SecretStr(API_KEY), MODEL)


@pytest.mark.parametrize("model", ["", "   ", "x" * 161])
def test_constructor_rejects_blank_or_unbounded_model(model: str) -> None:
    with pytest.raises(ValueError, match="AI model"):
        OpenAICompatibleNewsAnalyzer(BASE_URL, SecretStr(API_KEY), model)


@pytest.mark.parametrize("api_key", [None, SecretStr(""), SecretStr("   "), API_KEY])
def test_constructor_requires_nonblank_secret_string(api_key: object) -> None:
    with pytest.raises(ValueError, match="AI API key") as captured:
        OpenAICompatibleNewsAnalyzer(BASE_URL, api_key, MODEL)  # type: ignore[arg-type]
    assert API_KEY not in str(captured.value)
    assert API_KEY not in repr(captured.value)


def test_repr_and_public_state_do_not_disclose_api_key_or_unsafe_url() -> None:
    analyzer, client = _http_analyzer(lambda _: httpx.Response(200, json=_completion()))
    try:
        rendered = repr(analyzer)
        assert analyzer.model == MODEL
        assert API_KEY not in rendered
        assert "authorization" not in rendered.lower()
        assert all(API_KEY not in repr(value) for value in vars(analyzer).values())
    finally:
        analyzer.close()
    assert client.is_closed is False
    client.close()


def test_repr_does_not_disclose_key_even_if_safe_config_values_repeat_it() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
    analyzer = OpenAICompatibleNewsAnalyzer(
        f"https://llm.example/{API_KEY}",
        SecretStr(API_KEY),
        API_KEY,
        client=client,
    )
    try:
        assert API_KEY not in repr(analyzer)
    finally:
        client.close()


def test_rejected_url_never_appears_in_validation_exception() -> None:
    unsafe = f"https://user:{API_KEY}@llm.example/v1?token={API_KEY}"
    with pytest.raises(ValueError) as captured:
        OpenAICompatibleNewsAnalyzer(unsafe, SecretStr(API_KEY), MODEL)
    rendered = f"{captured.value!s}{captured.value!r}"
    assert API_KEY not in rendered
    assert unsafe not in rendered
