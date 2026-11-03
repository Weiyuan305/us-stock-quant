"""Loopback-only token input for the local web edition of Northstar."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, SecretStr

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/ffiec-pws", tags=["ffiec-pws"])


class TokenWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: SecretStr


def _require_local(request: Request) -> None:
    if request.url.hostname not in {"127.0.0.1", "localhost", "testserver"}:
        raise ApiError(403, "local_only", "This operation is available only on the local device.")
    origin = request.headers.get("Origin")
    own_origin = f"{request.url.scheme}://{request.url.netloc}"
    if origin and origin != own_origin and origin not in request.app.state.allowed_origins:
        raise ApiError(403, "local_only", "This operation is available only on the local device.")


@router.put("/token")
def save_token(
    request: Request,
    body: TokenWrite,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    _require_local(request)
    store = container.provider_configuration.ffiec_tokens
    if store is None:
        raise ApiError(503, "keychain_unavailable", "Local Keychain storage is unavailable.")
    raw = body.token.get_secret_value().strip()
    if len(raw) < 4 or len(raw.encode("utf-8")) > 16 * 1024 or any(c.isspace() for c in raw):
        raise ApiError(422, "validation_error", "The FFIEC token is invalid.")
    try:
        store.put(raw)
    except Exception:
        raise ApiError(
            503, "keychain_unavailable", "Local Keychain storage is unavailable."
        ) from None
    return {"present": True, "suffix": raw[-4:], "core_restarted": False}


@router.delete("/token")
def delete_token(
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    _require_local(request)
    store = container.provider_configuration.ffiec_tokens
    if store is None:
        raise ApiError(503, "keychain_unavailable", "Local Keychain storage is unavailable.")
    try:
        store.delete()
    except Exception:
        raise ApiError(
            503, "keychain_unavailable", "Local Keychain storage is unavailable."
        ) from None
    return {"present": False, "suffix": None, "core_restarted": False}
