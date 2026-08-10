from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

from us_stock_quant.application.news_ingestion import should_analyze
from us_stock_quant.application.news_ports import NewsAnalyzer
from us_stock_quant.domain.news import NewsAnalysis, NewsEventVersion, ResolvedSymbol
from us_stock_quant.infrastructure.news_repositories import (
    AiAnalysisRecord,
    EventVersionRecord,
    NewsRepository,
)

PROMPT_VERSION = "news-v1"
MAX_AI_RESPONSE_BYTES = 1024 * 1024
MAX_BASE_URL_LENGTH = 2048
MAX_MODEL_LENGTH = 160
_PAYLOAD_KEYS = frozenset(
    {
        "summary_zh",
        "confirmed_facts",
        "impact_direction",
        "horizon",
        "catalysts",
        "risks",
        "uncertainties",
        "needs_human_review",
    }
)
_LIST_FIELDS = frozenset(
    {
        "confirmed_facts",
        "catalysts",
        "risks",
        "uncertainties",
        "needs_human_review",
    }
)
_NEWS_AI_ERROR_PAIRS = frozenset(
    {
        ("invalid_ai_response", False),
        ("ai_auth_failed", False),
        ("ai_rate_limited", True),
        ("ai_unavailable", True),
        ("ai_request_failed", False),
    }
)
_SYSTEM_MESSAGE = """你是新闻事件结构化分析器。必须遵守以下规则：
1. 仅使用用户消息中提供的事件事实，不得补充外部信息。
2. 仅使用简体中文回答，并严格输出请求的 JSON 对象。
3. confirmed_facts 只写确认事实；其他字段中的推断必须与确认事实清楚分开。
4. 不得输出思维链、隐藏推理过程或未经提供材料支持的结论。
5. 不得给出下单、买入、卖出或持仓建议。
6. 输出对象必须且只能包含以下八个字段：
   - summary_zh：非空字符串，最多 800 个字符。
   - confirmed_facts：非空字符串数组，最多 12 项。
   - impact_direction：只能是 positive、negative、mixed、uncertain 之一。
   - horizon：只能是 intraday、days、weeks、long_term 之一。
   - catalysts：非空字符串数组，最多 10 项。
   - risks：非空字符串数组，最多 10 项。
   - uncertainties：非空字符串数组，最多 10 项。
   - needs_human_review：非空字符串数组，最多 10 项。
"""


class NewsAnalysisPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary_zh: str = Field(min_length=1, max_length=800)
    confirmed_facts: list[str] = Field(max_length=12)
    impact_direction: Literal["positive", "negative", "mixed", "uncertain"]
    horizon: Literal["intraday", "days", "weeks", "long_term"]
    catalysts: list[str] = Field(max_length=10)
    risks: list[str] = Field(max_length=10)
    uncertainties: list[str] = Field(max_length=10)
    needs_human_review: list[str] = Field(max_length=10)

    @field_validator(
        "summary_zh",
        "confirmed_facts",
        "catalysts",
        "risks",
        "uncertainties",
        "needs_human_review",
    )
    @classmethod
    def strings_must_be_nonblank(cls, value: str | list[str]) -> str | list[str]:
        candidates = [value] if isinstance(value, str) else value
        if any(not candidate.strip() for candidate in candidates):
            raise ValueError("analysis strings must be nonblank")
        return value


class NewsAIError(Exception):
    def __init__(self, code: str, *, retryable: bool) -> None:
        if (
            type(code) is not str
            or type(retryable) is not bool
            or (code, retryable) not in _NEWS_AI_ERROR_PAIRS
        ):
            raise ValueError("news AI error configuration is invalid") from None
        super().__init__("AI analysis failed")
        self.code = code
        self.retryable = retryable


class DisabledNewsAnalyzer:
    model = "disabled"

    def analyze(self, event: NewsEventVersion) -> NewsAnalysis:
        del event
        raise RuntimeError("disabled news analyzer must not be called")

    def __repr__(self) -> str:
        return "DisabledNewsAnalyzer()"


class OpenAICompatibleNewsAnalyzer:
    def __init__(
        self,
        base_url: str,
        api_key: SecretStr,
        model: str,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self._base_url = self._validate_base_url(base_url)
        self._api_key = self._validate_api_key(api_key)
        self.model = self._validate_model(model)
        self._client = client or httpx.Client(follow_redirects=False)
        self._owns_client = client is None

    @staticmethod
    def _validate_base_url(value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("AI base URL is invalid")
        normalized = value.strip().rstrip("/")
        if (
            not normalized
            or len(normalized) > MAX_BASE_URL_LENGTH
            or "?" in normalized
            or "#" in normalized
        ):
            raise ValueError("AI base URL is invalid")
        try:
            parsed = urlsplit(normalized)
            _ = parsed.port
            http_url = httpx.URL(normalized)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("AI base URL is invalid") from None
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or not http_url.host
        ):
            raise ValueError("AI base URL is invalid")
        return normalized

    @staticmethod
    def _validate_api_key(value: object) -> SecretStr:
        if not isinstance(value, SecretStr) or not value.get_secret_value().strip():
            raise ValueError("AI API key must be a nonblank SecretStr")
        return value

    @staticmethod
    def _validate_model(value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("AI model is invalid")
        normalized = value.strip()
        if not normalized or len(normalized) > MAX_MODEL_LENGTH:
            raise ValueError("AI model is invalid")
        return normalized

    def __repr__(self) -> str:
        return "OpenAICompatibleNewsAnalyzer(configured=True)"

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> OpenAICompatibleNewsAnalyzer:
        return self

    def __exit__(self, *args: object) -> None:
        del args
        self.close()

    def analyze(self, event: NewsEventVersion) -> NewsAnalysis:
        request_json = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": _SYSTEM_MESSAGE},
                {
                    "role": "user",
                    "content": json.dumps(
                        self._event_facts(event),
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                    ),
                },
            ],
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
        }
        try:
            with self._client.stream(
                "POST",
                f"{self._base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._api_key.get_secret_value()}",
                    "Content-Type": "application/json",
                },
                json=request_json,
                timeout=45.0,
                follow_redirects=False,
            ) as response:
                self._raise_for_status(response.status_code)
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > MAX_AI_RESPONSE_BYTES:
                        raise NewsAIError("invalid_ai_response", retryable=False)
                    raw.extend(chunk)
        except httpx.DecodingError:
            raise NewsAIError("invalid_ai_response", retryable=False) from None
        except httpx.RequestError:
            raise NewsAIError("ai_unavailable", retryable=True) from None

        payload = self._parse_response(bytes(raw))
        return NewsAnalysis(
            summary_zh=payload.summary_zh,
            confirmed_facts=tuple(payload.confirmed_facts),
            impact_direction=payload.impact_direction,
            horizon=payload.horizon,
            catalysts=tuple(payload.catalysts),
            risks=tuple(payload.risks),
            uncertainties=tuple(payload.uncertainties),
            needs_human_review=tuple(payload.needs_human_review),
        )

    @staticmethod
    def _event_facts(event: NewsEventVersion) -> dict[str, Any]:
        return {
            "title": event.title,
            "summary": event.summary,
            "event_type": event.event_type.value,
            "importance": event.importance.value,
            "importance_score": event.importance_score,
            "official": event.official,
            "conflicting_sources": event.conflicting_sources,
            "low_confidence": event.low_confidence,
            "published_at": event.published_at.isoformat(),
            "event_at": event.event_at.isoformat() if event.event_at is not None else None,
            "tickers": [symbol.ticker for symbol in event.symbols],
        }

    @staticmethod
    def _raise_for_status(status_code: int) -> None:
        if 200 <= status_code < 300:
            return
        if status_code in {401, 403}:
            raise NewsAIError("ai_auth_failed", retryable=False)
        if status_code == 429:
            raise NewsAIError("ai_rate_limited", retryable=True)
        if status_code >= 500:
            raise NewsAIError("ai_unavailable", retryable=True)
        raise NewsAIError("ai_request_failed", retryable=False)

    @staticmethod
    def _parse_response(raw: bytes) -> NewsAnalysisPayload:
        if len(raw) > MAX_AI_RESPONSE_BYTES:
            raise NewsAIError("invalid_ai_response", retryable=False)
        try:
            response = _strict_json_object(raw)
            choices = response.get("choices")
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError
            choice = choices[0]
            if not isinstance(choice, dict):
                raise ValueError
            message = choice.get("message")
            if not isinstance(message, dict):
                raise ValueError
            content = message.get("content")
            if not isinstance(content, str):
                raise ValueError
            analysis = _strict_json_object(content)
            _validate_payload_container_types(analysis)
            return NewsAnalysisPayload.model_validate(analysis)
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError, ValueError, TypeError):
            raise NewsAIError("invalid_ai_response", retryable=False) from None


class AIEnrichmentService:
    def __init__(
        self,
        analyzer: NewsAnalyzer,
        repository: NewsRepository,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._analyzer = analyzer
        self._repository = repository
        self._clock = clock or (lambda: datetime.now(UTC))

    def enrich(self, event: EventVersionRecord | NewsEventVersion) -> AiAnalysisRecord | None:
        if not should_analyze(event) or isinstance(self._analyzer, DisabledNewsAnalyzer):
            return None
        model = _validated_service_model(self._analyzer.model)
        key = (event.id, event.version, PROMPT_VERSION, model)
        existing = self._repository.get_ai_analysis(*key)
        if existing is not None:
            return existing

        analysis_event = _domain_event(event)
        try:
            analysis = self._analyzer.analyze(analysis_event)
        except NewsAIError as error:
            record = self._record(
                event,
                model=model,
                state="failed",
                analysis={},
                safe_error={"code": error.code, "retryable": error.retryable},
            )
        except NotImplementedError:
            raise
        except RuntimeError as error:
            if type(error) is not RuntimeError:
                raise
            record = self._record(
                event,
                model=model,
                state="failed",
                analysis={},
                safe_error={"code": "ai_analysis_failed", "retryable": False},
            )
        else:
            record = self._record(
                event,
                model=model,
                state="succeeded",
                analysis=_analysis_dict(analysis),
                safe_error=None,
            )

        if self._repository.add_ai_analysis(record):
            return record
        winner = self._repository.get_ai_analysis(*key)
        if winner is None:
            raise RuntimeError("AI analysis insert conflict has no tuple winner")
        return winner

    def _record(
        self,
        event: EventVersionRecord | NewsEventVersion,
        *,
        model: str,
        state: str,
        analysis: dict[str, Any],
        safe_error: dict[str, Any] | None,
    ) -> AiAnalysisRecord:
        created_at = self._clock()
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise ValueError("AI analysis timestamp must be timezone-aware")
        created_at = created_at.astimezone(UTC)
        unique_key = json.dumps(
            (event.id, event.version, PROMPT_VERSION, model),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        identifier = sha256(unique_key.encode()).hexdigest()[:24]
        return AiAnalysisRecord(
            id=f"news-ai-{identifier}",
            event_id=event.id,
            event_version=event.version,
            prompt_version=PROMPT_VERSION,
            model=model,
            state=state,
            analysis=analysis,
            safe_error=safe_error,
            created_at=created_at,
        )


def _strict_json_object(raw: bytes | str) -> dict[str, Any]:
    def pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        del value
        raise ValueError("non-finite JSON value")

    parsed = json.loads(raw, object_pairs_hook=pairs_hook, parse_constant=reject_constant)
    if not isinstance(parsed, dict):
        raise ValueError("JSON value must be an object")
    return parsed


def _validate_payload_container_types(payload: dict[str, Any]) -> None:
    if set(payload) != _PAYLOAD_KEYS:
        raise ValueError("analysis payload fields are invalid")
    scalar_fields = {"summary_zh", "impact_direction", "horizon"}
    if any(type(payload[field]) is not str for field in scalar_fields):
        raise ValueError("analysis scalar fields are invalid")
    for field in _LIST_FIELDS:
        value = payload[field]
        if type(value) is not list or any(type(item) is not str for item in value):
            raise ValueError("analysis list fields are invalid")


def _validated_service_model(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("AI model is invalid")
    normalized = value.strip()
    if not normalized or len(normalized) > MAX_MODEL_LENGTH:
        raise ValueError("AI model is invalid")
    return normalized


def _domain_event(event: EventVersionRecord | NewsEventVersion) -> NewsEventVersion:
    if isinstance(event, NewsEventVersion):
        return event
    return NewsEventVersion(
        id=event.id,
        cluster_id=event.cluster_id,
        version=event.version,
        title=event.title,
        summary=event.summary,
        event_type=event.event_type,
        importance=event.importance,
        importance_score=event.importance_score,
        importance_contributions=event.importance_reasons,
        official=event.official,
        conflicting_sources=event.conflicting_sources,
        low_confidence=event.low_confidence,
        published_at=event.published_at,
        first_seen_at=event.first_seen_at,
        last_seen_at=event.last_seen_at,
        source_ids=event.source_ids,
        symbols=tuple(
            ResolvedSymbol(symbol.ticker, symbol.confidence, symbol.match_basis)
            for symbol in event.symbols
        ),
        event_at=event.event_at,
    )


def _analysis_dict(analysis: NewsAnalysis) -> dict[str, Any]:
    return {
        "summary_zh": analysis.summary_zh,
        "confirmed_facts": list(analysis.confirmed_facts),
        "impact_direction": analysis.impact_direction,
        "horizon": analysis.horizon,
        "catalysts": list(analysis.catalysts),
        "risks": list(analysis.risks),
        "uncertainties": list(analysis.uncertainties),
        "needs_human_review": list(analysis.needs_human_review),
    }
