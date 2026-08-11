from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from us_stock_quant.api.schemas import NewsAiAnalysisRead, NewsRefreshRequest, NewsRunRead
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsRunStatus


def test_news_list_filters_and_returns_opaque_cursor(client: TestClient) -> None:
    response = client.get("/api/v1/news/events?scope=all&limit=2&mode=demo")

    assert response.status_code == 200
    body = response.json()
    assert body["snapshot"]["universe_source"] == "latest_screening"
    assert len(body["items"]) == 2
    assert body["next_cursor"] is None or isinstance(body["next_cursor"], str)


def test_news_read_endpoints_default_to_live_mode(client: TestClient) -> None:
    events = client.get("/api/v1/news/events?limit=1")
    status = client.get("/api/v1/news/status")
    runs = client.get("/api/v1/news/runs")

    assert events.status_code == 200
    assert events.json()["snapshot"]["mode"] == "live"
    assert status.status_code == 200
    assert status.json()["mode"] == "live"
    assert runs.status_code == 200
    assert all(item["mode"] == "live" for item in runs.json()["items"])


def test_news_refresh_request_defaults_to_live_mode() -> None:
    assert NewsRefreshRequest().mode is DataMode.LIVE


def test_news_detail_exposes_public_fields_without_raw_payload(client: TestClient) -> None:
    event_id = client.get("/api/v1/news/events?mode=demo&limit=1").json()["items"][0]["id"]
    response = client.get(f"/api/v1/news/events/{event_id}?mode=demo")

    assert response.status_code == 200
    body = response.json()
    assert body["sources"][0]["url"].startswith("https://")
    assert body["versions"][0]["version"] == 1
    serialized = json.dumps(body).lower()
    assert "raw_payload" not in serialized
    assert "idempotency" not in serialized
    assert "content_hash" not in serialized


def test_manual_refresh_reuses_run_accepted_contract(client: TestClient) -> None:
    response = client.post("/api/v1/news/refresh", json={"mode": "demo", "providers": ["demo"]})

    assert response.status_code == 202
    run = client.get(f"/api/v1/runs/{response.json()['run_id']}").json()
    assert run["kind"] == "news_refresh"
    assert run["state"] == "succeeded"


def test_partial_news_run_still_completes_generic_run(client: TestClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    container = client.app.state.container
    monkeypatch.setattr(
        container.news,
        "refresh",
        lambda **_kwargs: SimpleNamespace(
            run_id="partial-news-run",
            status=NewsRunStatus.PARTIAL,
        ),
    )

    response = client.post("/api/v1/news/refresh", json={"mode": "demo", "providers": ["demo"]})
    generic = client.get(f"/api/v1/runs/{response.json()['run_id']}").json()

    assert response.status_code == 202
    assert generic["state"] == "succeeded"
    assert generic["result_id"] == "partial-news-run"


def test_invalid_news_provider_uses_safe_error_envelope(client: TestClient) -> None:
    response = client.post(
        "/api/v1/news/refresh", json={"mode": "live", "providers": ["not-a-provider"]}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_news_provider"
    assert "not-a-provider" not in json.dumps(response.json())


def test_status_distinguishes_checked_and_pending_symbols(client: TestClient) -> None:
    body = client.get("/api/v1/news/status?mode=demo").json()

    coverage = body["coverage"]
    assert coverage["symbols_checked"] + coverage["symbols_pending"] == coverage["universe_count"]
    assert len(body["sources"]) == 9
    assert all(source["configured"] is not None for source in body["sources"])


def test_repeated_filters_and_invalid_cursor_contract(client: TestClient) -> None:
    response = client.get(
        "/api/v1/news/events?mode=demo&importance=critical&importance=high&event_type=sec_filing&event_type=earnings"
    )
    assert response.status_code == 200
    assert all(
        item["importance"] in {"critical", "high"}
        and item["event_type"] in {"sec_filing", "earnings"}
        for item in response.json()["items"]
    )

    invalid = client.get("/api/v1/news/events?mode=demo&cursor=not-opaque")
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "invalid_news_cursor"


def test_news_api_models_reject_unstructured_analysis_and_run_errors() -> None:
    with pytest.raises(ValidationError):
        NewsAiAnalysisRead.model_validate(
            {
                "id": "analysis-1",
                "event_id": "event-1",
                "event_version": 1,
                "prompt_version": "news-v1",
                "model": "offline-model",
                "state": "succeeded",
                "analysis": {"raw_payload": "provider response"},
                "safe_error": None,
                "created_at": "2026-08-10T10:00:00Z",
            }
        )

    with pytest.raises(ValidationError):
        NewsRunRead.model_validate(
            {
                "id": "run-1",
                "phase": "fixed",
                "mode": "demo",
                "slot": "manual",
                "scheduled_for": None,
                "started_at": "2026-08-10T10:00:00Z",
                "completed_at": "2026-08-10T10:01:00Z",
                "status": "failed",
                "universe_id": "universe-1",
                "requested_providers": ["demo"],
                "source_count": 0,
                "event_count": 0,
                "symbol_count": 0,
                "unmatched_count": 0,
                "report_id": None,
                "error_summary": {"message": "internal stack detail"},
            }
        )


def test_news_api_analysis_model_enforces_payload_and_safe_error_contract() -> None:
    base = {
        "id": "analysis-1",
        "event_id": "event-1",
        "event_version": 1,
        "prompt_version": "news-v1",
        "model": "offline-model",
        "created_at": "2026-08-10T10:00:00Z",
    }
    invalid_payload = {
        "summary_zh": " ",
        "confirmed_facts": [],
        "impact_direction": "uncertain",
        "horizon": "days",
        "catalysts": [],
        "risks": [],
        "uncertainties": [],
        "needs_human_review": [],
    }
    with pytest.raises(ValidationError):
        NewsAiAnalysisRead.model_validate(
            {**base, "state": "succeeded", "analysis": invalid_payload, "safe_error": None}
        )
    with pytest.raises(ValidationError):
        NewsAiAnalysisRead.model_validate(
            {
                **base,
                "state": "failed",
                "analysis": None,
                "safe_error": {"code": "ai_rate_limited", "retryable": False},
            }
        )
