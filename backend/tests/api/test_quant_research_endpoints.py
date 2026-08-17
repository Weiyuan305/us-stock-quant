from fastapi.testclient import TestClient


def test_quant_research_create_defaults_to_live_without_demo_fallback(client: TestClient) -> None:
    response = client.post(
        "/api/v1/quant-research/runs",
        json={
            "question": "Diagnose the current strategy and test one complementary factor.",
            "max_rounds": 8,
            "include_trading_reports": False,
        },
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["state"] in {"queued", "running", "awaiting_approval", "failed"}
    detail = client.get(f"/api/v1/quant-research/runs/{payload['run_id']}")
    assert detail.status_code == 200
    assert detail.json()["mode"] == "live"
    if detail.json()["state"] == "failed":
        assert detail.json()["context"] is None
        assert detail.json()["error"]["code"] == "quant_research_failed"


def test_quant_research_rejects_invalid_round_budget(client: TestClient) -> None:
    for max_rounds in (2, 21):
        response = client.post(
            "/api/v1/quant-research/runs",
            json={
                "question": "Bounded question",
                "max_rounds": max_rounds,
                "include_trading_reports": False,
            },
        )
        assert response.status_code == 422
