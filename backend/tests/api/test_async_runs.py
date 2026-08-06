from fastapi.testclient import TestClient


def test_long_write_returns_pollable_idempotent_run(client: TestClient) -> None:
    first = client.post("/api/v1/screenings", json={"mode": "demo"})
    second = client.post("/api/v1/screenings", json={"mode": "demo"})

    assert first.status_code == second.status_code == 202
    first_run = client.get(f"/api/v1/runs/{first.json()['run_id']}").json()
    second_run = client.get(f"/api/v1/runs/{second.json()['run_id']}").json()
    assert first_run["state"] == second_run["state"] == "succeeded"
    assert first_run["result_id"] == second_run["result_id"]
