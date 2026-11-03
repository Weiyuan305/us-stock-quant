from __future__ import annotations

from datetime import UTC, datetime
from threading import Event
from types import MappingProxyType, SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from us_stock_quant.application.factor_discovery import (
    FactorDiscoveryContextUnavailableError,
)
from us_stock_quant.application.run_manager import RunManager


def _batch(state: str = "completed") -> SimpleNamespace:
    candidates = tuple(
        SimpleNamespace(
            id=f"candidate-{sequence}",
            sequence=sequence,
            name=f"公开因子 {sequence}",
            family=f"family-{sequence}",
            factor_version_id=f"factor-{sequence}",
            trial_attempt_id=f"trial-{sequence}",
            recipe_checksum=f"{sequence - 1:x}" * 64,
            state="qualified",
            development_evaluation_id=f"development-{sequence}",
            evaluation_id=f"evaluation-{sequence}",
            safe_failure_code=None,
            checksum=f"{sequence:x}" * 64,
        )
        for sequence in range(1, 11)
    )
    return SimpleNamespace(
        id="batch-1",
        template_id="northstar-public-evidence-ten-v1",
        template_checksum="e" * 64,
        context_snapshot_id="context-1",
        state=state,
        counts=MappingProxyType({"qualified": 10, "rejected": 0, "blocked": 0, "failed": 0}),
        candidates=candidates,
        blend=None,
        challenger_strategy_version_id=None,
        strategy_lifecycle_state=None,
        backtest_id=None,
        strategy_failure_code=None,
        checksum="f" * 64,
        created_at=datetime(2026, 9, 3, tzinfo=UTC),
    )


class _DiscoveryStub:
    def create(self, template_id: str, *, idempotency_key: str):  # type: ignore[no-untyped-def]
        assert template_id == "northstar-public-evidence-ten-v1"
        assert idempotency_key == "request-12345678"
        return _batch("registered")

    def run(self, batch_id: str):  # type: ignore[no-untyped-def]
        assert batch_id == "batch-1"
        return _batch()

    def get(self, batch_id: str):  # type: ignore[no-untyped-def]
        if batch_id == "missing":
            raise KeyError(batch_id)
        return _batch()

    def list(self, *, limit: int, cursor: str | None):  # type: ignore[no-untyped-def]
        assert limit == 20
        assert cursor is None
        return (_batch(),), None

    def resume(self, batch_id: str):  # type: ignore[no-untyped-def]
        raise ValueError("not retryable")


@pytest.fixture
def discovery_stub(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> _DiscoveryStub:
    stub = _DiscoveryStub()
    monkeypatch.setattr(client.app.state.container, "factor_discovery", stub, raising=False)

    def submit(_kind: str, operation, **_kwargs: object):  # type: ignore[no-untyped-def]
        assert operation() == "batch-1"
        return "generic-run-1"

    monkeypatch.setattr(
        client.app.state.container.runs,
        "submit",
        submit,
    )
    return stub


def test_factor_discovery_resume_deduplicates_active_work_by_batch(
    client: TestClient, discovery_stub: _DiscoveryStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    del discovery_stub
    calls = []

    def submit(kind: str, operation, **kwargs: object):  # type: ignore[no-untyped-def]
        calls.append((kind, kwargs))
        return "generic-run-1"

    monkeypatch.setattr(client.app.state.container.runs, "submit", submit)
    for _ in range(2):
        response = client.post("/api/v1/research/factor-discovery-batches/batch-1/resume")
        assert response.status_code == 202
    assert (
        calls
        == [("factor_discovery_resume", {"request": {"batch_id": "batch-1"}, "reuse_active": True})]
        * 2
    )


def test_repeated_resume_requests_execute_only_once(
    client: TestClient, discovery_stub: _DiscoveryStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    calls = []
    container = client.app.state.container
    manager = RunManager(container.database)

    def resume(batch_id: str) -> SimpleNamespace:
        calls.append(batch_id)
        entered.set()
        assert release.wait(5)
        return _batch()

    monkeypatch.setattr(discovery_stub, "resume", resume)
    monkeypatch.setattr(container, "runs", manager)
    try:
        path = "/api/v1/research/factor-discovery-batches/batch-1/resume"
        assert client.post(path).status_code == 202
        assert entered.wait(5)
        assert client.post(path).status_code == 202
        assert calls == ["batch-1"]
    finally:
        release.set()
        manager.shutdown()


def test_factor_discovery_batch_create_list_and_detail_are_strict(
    client: TestClient,
    discovery_stub: _DiscoveryStub,
) -> None:
    created = client.post(
        "/api/v1/research/factor-discovery-batches",
        json={
            "template_id": "northstar-public-evidence-ten-v1",
            "idempotency_key": "request-12345678",
        },
    )
    listed = client.get("/api/v1/research/factor-discovery-batches")
    detail = client.get("/api/v1/research/factor-discovery-batches/batch-1")
    missing = client.get("/api/v1/research/factor-discovery-batches/missing")

    assert created.status_code == 202
    assert created.json()["state"] == "completed"
    assert listed.status_code == 200
    assert listed.json()["items"][0]["counts"]["qualified"] == 10
    assert detail.json()["candidates"][0]["evaluation_id"] == "evaluation-1"
    assert missing.status_code == 404


def test_factor_discovery_rejects_unknown_template_and_nonretryable_resume(
    client: TestClient,
    discovery_stub: _DiscoveryStub,
) -> None:
    invalid = client.post(
        "/api/v1/research/factor-discovery-batches",
        json={"template_id": "custom", "idempotency_key": "request-12345678"},
    )
    resume = client.post("/api/v1/research/factor-discovery-batches/batch-1/resume")

    assert invalid.status_code == 422
    assert resume.status_code == 409
    assert resume.json()["error"]["code"] == "factor_discovery_not_retryable"


def test_factor_discovery_scheduler_failure_is_safe_and_retryable_at_the_api_boundary(
    client: TestClient,
    discovery_stub: _DiscoveryStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del discovery_stub

    def unavailable(*_args: object, **_kwargs: object) -> str:
        raise RuntimeError("/private/runtime/secret-provider-key")

    monkeypatch.setattr(client.app.state.container.runs, "submit", unavailable)
    response = client.post(
        "/api/v1/research/factor-discovery-batches",
        json={
            "template_id": "northstar-public-evidence-ten-v1",
            "idempotency_key": "request-12345678",
        },
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "factor_discovery_execution_unavailable"
    assert "private" not in response.text.lower()
    assert "secret" not in response.text.lower()


def test_factor_discovery_context_failure_is_reported_as_data_not_ready(
    client: TestClient,
    discovery_stub: _DiscoveryStub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del discovery_stub

    def unavailable(*_args: object, **_kwargs: object) -> object:
        raise FactorDiscoveryContextUnavailableError(
            "/private/runtime point-in-time membership coverage is incomplete"
        )

    monkeypatch.setattr(client.app.state.container.factor_discovery, "create", unavailable)
    response = client.post(
        "/api/v1/research/factor-discovery-batches",
        json={
            "template_id": "northstar-public-evidence-ten-v1",
            "idempotency_key": "request-12345678",
        },
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "factor_discovery_data_not_ready"
    assert response.json()["error"]["retryable"] is True
    assert "private" not in response.text.lower()
    assert "runtime" not in response.text.lower()
