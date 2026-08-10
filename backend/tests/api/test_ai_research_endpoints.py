from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
from us_stock_quant.application.ai_research import AiResearchResultError


class FakeAiResearchService:
    def __init__(self, *, ready: bool = True) -> None:
        self.ready = ready
        self.requests: list[dict[str, Any]] = []
        self.result_id = "ai-" + "1" * 32

    def status(self) -> dict[str, bool | str]:
        return {
            "source_installed": True,
            "environment_ready": self.ready,
            "upstream_version": "0.3.1",
            "upstream_commit": "a33fd4c0f134485a43553a2c23a63cb14adbd88f",
            "message": "ready" if self.ready else "environment missing",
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
    assert status.json()["environment_ready"] is True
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
    assert response.json() == {
        "items": [
            {
                "id": created.json()["run_id"],
                "kind": "ai_single_stock",
                "state": "succeeded",
                "progress": 1.0,
                "result_id": service.result_id,
                "error": None,
            }
        ]
    }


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
