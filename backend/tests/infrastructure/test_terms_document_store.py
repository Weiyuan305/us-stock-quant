import json
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import urlsplit

import httpx

from us_stock_quant.application.data_authority_onboarding import REQUIREMENTS
from us_stock_quant.infrastructure.terms_document_store import TermsDocumentStore

NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)


def test_terms_capture_is_atomic_restart_safe_and_never_returns_body(tmp_path) -> None:  # type: ignore[no-untyped-def]
    requirement = next(item for item in REQUIREMENTS if item.provider == "nasdaq_trader")
    body = b"official terms bytes"
    store = TermsDocumentStore(tmp_path, clock=lambda: NOW)

    capture = store.capture(requirement, transport=lambda url: body)
    reopened = TermsDocumentStore(tmp_path, clock=lambda: NOW)

    assert capture.document_checksum == sha256(body).hexdigest()
    assert reopened.latest(requirement.id) == capture
    assert not hasattr(capture, "body")
    assert body.decode() not in repr(capture)
    assert (tmp_path / "terms" / f"{capture.document_checksum}.bin").read_bytes() == body
    metadata = json.loads(next((tmp_path / "terms").glob("requirement-*.json")).read_text())
    assert urlsplit(metadata["terms_url"]).query == ""
    assert "api_key" not in json.dumps(metadata).lower()


def test_terms_capture_rejects_empty_or_oversized_documents(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = TermsDocumentStore(tmp_path, clock=lambda: NOW, max_bytes=8)
    requirement = REQUIREMENTS[0]

    for body in (b"", b"123456789"):
        try:
            store.capture(requirement, transport=lambda _url, value=body: value)
        except ValueError as error:
            assert "terms document" in str(error)
        else:
            raise AssertionError("invalid terms document was accepted")


def test_terms_capture_uses_the_configured_declared_user_agent(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    captured: dict[str, str] = {}

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        captured.update(kwargs["headers"])  # type: ignore[arg-type]
        return httpx.Response(200, content=b"official terms", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    store = TermsDocumentStore(
        tmp_path,
        clock=lambda: NOW,
        user_agent="Northstar contact@example.com",
    )

    store.capture(next(item for item in REQUIREMENTS if item.provider == "sec_edgar"))

    assert captured == {"User-Agent": "Northstar contact@example.com"}
