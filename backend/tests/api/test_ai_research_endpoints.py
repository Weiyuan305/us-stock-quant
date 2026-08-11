from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
from us_stock_quant.application.ai_research import AiResearchInterruptedError, AiResearchResultError
from us_stock_quant.infrastructure.orm import RunORM


class FakeAiResearchService:
    def __init__(self, *, ready: bool = True) -> None:
        self.ready = ready
        self.requests: list[dict[str, Any]] = []
        self.result_id = "ai-" + "1" * 32

    def status(self) -> dict[str, bool | str | None]:
        return {
            "source_installed": True,
            "environment_ready": self.ready,
            "upstream_version": "0.3.1",
            "upstream_commit": "a33fd4c0f134485a43553a2c23a63cb14adbd88f",
            "message": "ready" if self.ready else "environment missing",
            "provider": "openai_compatible" if self.ready else None,
            "quick_model": "quick/model" if self.ready else None,
            "deep_model": "deep/model" if self.ready else None,
            "error_code": None if self.ready else "ai_research_configuration_error",
        }

    def analyze(
        self,
        ticker: str,
        analysis_date: str,
        *,
        depth: int,
        analysts: tuple[str, ...],
    ) -> str:
        self.requests.append(
            {
                "ticker": ticker,
                "analysis_date": analysis_date,
                "depth": depth,
                "analysts": analysts,
            }
        )
        return self.result_id

    def result(self, result_id: str) -> dict[str, Any]:
        if result_id != self.result_id:
            raise AiResearchResultError("AI 投研结果不存在。")
        return {
            "result_id": result_id,
            "ticker": "NVDA",
            "analysis_date": "2026-08-06",
            "depth": 2,
            "analysts": ["market", "news"],
            "signal": "Overweight",
            "final_decision": "**Rating**: Overweight",
            "sections": {"market_report": "Market evidence"},
            "complete_report": "# Trading Analysis Report: NVDA",
        }


def make_client(tmp_path: Path, service: FakeAiResearchService) -> TestClient:
    app = create_app(
        runtime_path=tmp_path / "runtime",
        auto_seed=True,
        inline_runs=True,
        ai_research_service=service,
    )
    return TestClient(app)


def add_run(
    client: TestClient,
    *,
    run_id: str,
    kind: str = "ai_single_stock",
    state: str = "failed",
    result_id: str | None = None,
    created_at: datetime,
) -> None:
    container = client.app.state.container
    with container.database.session_factory.begin() as session:
        session.add(
            RunORM(
                id=run_id,
                kind=kind,
                state=state,
                progress=1.0 if state in {"succeeded", "failed"} else 0.1,
                result_id=result_id,
                error_json=(
                    {
                        "code": "run_failed",
                        "message": "The background operation failed.",
                        "details": {"api_key": "must-not-survive"},
                        "retryable": False,
                    }
                    if state == "failed"
                    else None
                ),
                created_at=created_at,
                updated_at=created_at,
            )
        )


def test_status_run_poll_and_result_form_one_truthful_flow(tmp_path: Path) -> None:
    service = FakeAiResearchService()
    with make_client(tmp_path, service) as client:
        status = client.get("/api/v1/ai-research/status")
        created = client.post(
            "/api/v1/ai-research/runs",
            json={
                "ticker": " nvda ",
                "analysis_date": "2026-08-06",
                "depth": 2,
                "analysts": ["market", "news"],
            },
        )
        run = client.get(f"/api/v1/runs/{created.json()['run_id']}")
        result = client.get(f"/api/v1/ai-research/results/{run.json()['result_id']}")

    assert status.status_code == 200
    assert status.json() == {
        "source_installed": True,
        "environment_ready": True,
        "upstream_version": "0.3.1",
        "upstream_commit": "a33fd4c0f134485a43553a2c23a63cb14adbd88f",
        "message": "ready",
        "provider": "openai_compatible",
        "quick_model": "quick/model",
        "deep_model": "deep/model",
        "error_code": None,
    }
    assert created.status_code == 202
    assert run.json()["state"] == "succeeded"
    assert result.status_code == 200
    assert result.json()["signal"] == "Overweight"
    assert service.requests == [
        {
            "ticker": "NVDA",
            "analysis_date": "2026-08-06",
            "depth": 2,
            "analysts": ("market", "news"),
        }
    ]


def test_recent_runs_restore_the_latest_ai_task_after_a_client_remount(tmp_path: Path) -> None:
    service = FakeAiResearchService()
    with make_client(tmp_path, service) as client:
        created = client.post(
            "/api/v1/ai-research/runs",
            json={
                "ticker": "AAPL",
                "analysis_date": "2026-08-06",
                "depth": 1,
                "analysts": ["market"],
            },
        )
        response = client.get("/api/v1/ai-research/runs?limit=1")

    assert response.status_code == 200
    payload = response.json()
    assert payload == {
        "items": [
            {
                "id": created.json()["run_id"],
                "kind": "ai_single_stock",
                "state": "succeeded",
                "progress": 1.0,
                "result_id": service.result_id,
                "error": None,
                "created_at": payload["items"][0]["created_at"],
                "updated_at": payload["items"][0]["updated_at"],
                "request": {
                    "ticker": "AAPL",
                    "analysis_date": "2026-08-06",
                    "depth": 1,
                    "analysts": ["market"],
                },
                "summary": {
                    "ticker": "NVDA",
                    "analysis_date": "2026-08-06",
                    "depth": 2,
                    "analysts": ["market", "news"],
                    "signal": "Overweight",
                },
            }
        ],
        "next_cursor": None,
    }
    assert not {
        "complete_report",
        "sections",
        "final_decision",
        "api_key",
        "raw_payload",
    } & set(json.dumps(payload).lower().split('"'))


def test_recent_runs_use_stable_keyset_pages_and_exclude_other_kinds(tmp_path: Path) -> None:
    service = FakeAiResearchService()
    base = datetime(2026, 8, 11, 3, 0, tzinfo=UTC)
    expected: list[tuple[datetime, str]] = []
    with make_client(tmp_path, service) as client:
        for index in range(22):
            created_at = base - timedelta(minutes=index // 2)
            run_id = f"run-history-{index:02d}"
            expected.append((created_at, run_id))
            add_run(client, run_id=run_id, created_at=created_at)
        add_run(client, run_id="run-backtest", kind="backtest", created_at=base + timedelta(days=1))

        first_response = client.get("/api/v1/ai-research/runs?limit=20")
        first = first_response.json()
        second_response = client.get(
            "/api/v1/ai-research/runs",
            params={"limit": 20, "cursor": first["next_cursor"]},
        )
        second = second_response.json()

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    expected_ids = [run_id for _, run_id in sorted(expected, reverse=True)]
    actual_ids = [item["id"] for item in first["items"] + second["items"]]
    assert len(first["items"]) == 20
    assert actual_ids == expected_ids
    assert len(set(actual_ids)) == 22
    assert all(item["kind"] == "ai_single_stock" for item in first["items"] + second["items"])
    assert second["next_cursor"] is None
    assert all(item["summary"] is None for item in first["items"] + second["items"])
    assert "api_key" not in json.dumps(first)


def test_failed_ai_history_keeps_safe_request_identity_and_interruption_reason(
    tmp_path: Path,
) -> None:
    class InterruptedService(FakeAiResearchService):
        def analyze(
            self,
            ticker: str,
            analysis_date: str,
            *,
            depth: int,
            analysts: tuple[str, ...],
        ) -> str:
            raise AiResearchInterruptedError(
                "AI 投研任务因本机服务停止或进程中断而终止，请重新运行。",
                details={"category": "interrupted", "returncode": -2},
            )

    with make_client(tmp_path, InterruptedService()) as client:
        created = client.post(
            "/api/v1/ai-research/runs",
            json={
                "ticker": "AMZN",
                "analysis_date": "2026-08-11",
                "depth": 2,
                "analysts": ["market", "news"],
            },
        )
        response = client.get("/api/v1/ai-research/runs?limit=1")

    assert created.status_code == 202
    item = response.json()["items"][0]
    assert item["state"] == "failed"
    assert item["request"] == {
        "ticker": "AMZN",
        "analysis_date": "2026-08-11",
        "depth": 2,
        "analysts": ["market", "news"],
    }
    assert item["summary"] is None
    assert item["error"] == {
        "code": "ai_research_interrupted",
        "message": "AI 投研任务因本机服务停止或进程中断而终止，请重新运行。",
        "details": {},
        "retryable": True,
    }


def test_recent_runs_reclassify_legacy_negative_returncode_as_interrupted(
    tmp_path: Path,
) -> None:
    with make_client(tmp_path, FakeAiResearchService()) as client:
        add_run(
            client,
            run_id="run-legacy-interrupted",
            created_at=datetime(2026, 8, 11, tzinfo=UTC),
        )
        container = client.app.state.container
        with container.database.session_factory.begin() as session:
            run = session.get(RunORM, "run-legacy-interrupted")
            assert run is not None
            run.error_json = {
                "code": "ai_research_failed",
                "message": "TradingAgents 执行失败，但未返回可安全识别的原因。",
                "details": {"category": "execution", "returncode": -2},
                "retryable": False,
            }

        response = client.get("/api/v1/ai-research/runs?limit=1")

    assert response.json()["items"][0]["error"] == {
        "code": "ai_research_interrupted",
        "message": "AI 投研任务因本机服务停止或进程中断而终止，请重新运行。",
        "details": {},
        "retryable": True,
    }


def test_recent_runs_reject_invalid_cursor_without_echoing_it(tmp_path: Path) -> None:
    unsafe_cursor = "secret-token-not-a-cursor"
    with make_client(tmp_path, FakeAiResearchService()) as client:
        response = client.get(
            "/api/v1/ai-research/runs",
            params={"cursor": unsafe_cursor},
        )

    assert response.status_code == 422
    assert response.json()["error"] == {
        "code": "invalid_ai_research_cursor",
        "message": "AI research history cursor is invalid.",
        "details": {},
        "retryable": False,
    }
    assert unsafe_cursor not in response.text


def test_recent_runs_keep_succeeded_task_when_report_summary_is_invalid(tmp_path: Path) -> None:
    class MalformedSummaryService(FakeAiResearchService):
        def result(self, result_id: str) -> dict[str, Any]:
            payload = super().result(result_id)
            return {**payload, "depth": True, "analysts": ["market", "market"]}

    service = MalformedSummaryService()
    with make_client(tmp_path, service) as client:
        add_run(
            client,
            run_id="run-malformed-summary",
            state="succeeded",
            result_id=service.result_id,
            created_at=datetime(2026, 8, 11, tzinfo=UTC),
        )
        response = client.get("/api/v1/ai-research/runs")

    assert response.status_code == 200
    assert response.json()["items"][0]["summary"] is None


def test_recent_runs_validate_limit_bounds(tmp_path: Path) -> None:
    with make_client(tmp_path, FakeAiResearchService()) as client:
        responses = [
            client.get("/api/v1/ai-research/runs?limit=0"),
            client.get("/api/v1/ai-research/runs?limit=51"),
        ]

    assert all(response.status_code == 422 for response in responses)


def test_run_rejects_a_missing_environment_before_queuing(tmp_path: Path) -> None:
    with make_client(tmp_path, FakeAiResearchService(ready=False)) as client:
        response = client.post(
            "/api/v1/ai-research/runs",
            json={
                "ticker": "AAPL",
                "analysis_date": "2026-08-06",
                "depth": 1,
                "analysts": ["market"],
            },
        )

    assert response.status_code == 409
    assert response.json()["error"] == {
        "code": "ai_research_unavailable",
        "message": "environment missing",
        "details": {},
        "retryable": False,
    }


def test_run_validates_ticker_date_depth_and_analysts(tmp_path: Path) -> None:
    invalid_payloads = [
        {"ticker": "AAPL;rm", "analysis_date": "2026-08-06", "depth": 1, "analysts": ["market"]},
        {"ticker": "AAPL", "analysis_date": "2099-01-01", "depth": 1, "analysts": ["market"]},
        {"ticker": "AAPL", "analysis_date": "2026-08-06", "depth": 4, "analysts": ["market"]},
        {"ticker": "AAPL", "analysis_date": "2026-08-06", "depth": 1, "analysts": ["unknown"]},
        {"ticker": "AAPL", "analysis_date": "2026-08-06", "depth": 1, "analysts": []},
    ]
    with make_client(tmp_path, FakeAiResearchService()) as client:
        responses = [
            client.post("/api/v1/ai-research/runs", json=payload) for payload in invalid_payloads
        ]

    assert all(response.status_code == 422 for response in responses)
    assert all(response.json()["error"]["code"] == "validation_error" for response in responses)


def test_unknown_result_uses_a_stable_not_found_envelope(tmp_path: Path) -> None:
    with make_client(tmp_path, FakeAiResearchService()) as client:
        response = client.get("/api/v1/ai-research/results/ai-" + "2" * 32)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
