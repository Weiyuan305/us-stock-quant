from fastapi.testclient import TestClient


def test_onboarding_state_is_server_derived(client: TestClient) -> None:
    response = client.get("/api/v1/desktop/onboarding")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["current_step"] in {"profile", "providers", "terms", "bootstrap", "complete"}
    assert set(body) == {
        "current_step",
        "profile_ready",
        "providers_ready",
        "terms_ready",
        "bootstrap_ready",
        "blockers",
    }


def test_onboarding_cannot_complete_without_verified_prerequisites(client: TestClient) -> None:
    service = client.app.state.container.desktop_onboarding
    original_read = service.read
    service.read = lambda: {  # type: ignore[method-assign]
        "current_step": "providers",
        "profile_ready": True,
        "providers_ready": False,
        "terms_ready": False,
        "bootstrap_ready": False,
        "blockers": [
            {
                "code": "provider_unhealthy",
                "provider_id": "alpaca",
                "requirement_id": None,
                "recovery_action": "test_provider",
            }
        ],
    }
    try:
        response = client.put(
            "/api/v1/desktop/onboarding",
            json={"requested_step": "complete"},
        )
    finally:
        service.read = original_read  # type: ignore[method-assign]

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "onboarding_incomplete"
    assert "alpaca" not in response.text.lower()


def test_onboarding_rejects_renderer_completion_flags(client: TestClient) -> None:
    response = client.put(
        "/api/v1/desktop/onboarding",
        json={"requested_step": "profile", "completed": True},
    )

    assert response.status_code == 422
