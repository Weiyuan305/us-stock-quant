from fastapi.testclient import TestClient


def test_desktop_tasks_report_counts_not_invented_percentages(client: TestClient) -> None:
    response = client.get("/api/v1/desktop/tasks")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "total",
        "completed",
        "failed",
        "rate_limited",
        "current_symbol",
        "next_retry_at",
        "active_operation",
        "paused",
        "blockers",
    }
    assert "progress" not in body
    assert body["completed"] <= body["total"]


def test_task_pause_persists_and_manual_refresh_respects_it(client: TestClient) -> None:
    paused = client.put("/api/v1/desktop/tasks/pause", json={"paused": True})
    refreshed = client.post("/api/v1/desktop/tasks/refresh")
    resumed = client.put("/api/v1/desktop/tasks/pause", json={"paused": False})

    assert paused.status_code == 200
    assert paused.json()["paused"] is True
    assert refreshed.status_code == 200
    assert refreshed.json()["paused"] is True
    assert resumed.status_code == 200
    assert resumed.json()["paused"] is False
