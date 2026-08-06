from fastapi.testclient import TestClient


def test_not_found_uses_typed_error_envelope(client: TestClient) -> None:
    response = client.get("/api/v1/stocks/DOESNOTEXIST")

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "not_found",
            "message": "Stock DOESNOTEXIST was not found.",
            "details": {"ticker": "DOESNOTEXIST"},
            "retryable": False,
        }
    }


def test_validation_error_uses_same_contract(client: TestClient) -> None:
    response = client.post("/api/v1/portfolio/import", json={"name": "Broken", "positions": []})

    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "validation_error"
    assert body["retryable"] is False
    assert body["details"]["errors"]
