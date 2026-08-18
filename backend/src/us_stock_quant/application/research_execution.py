from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ResearchExecutionAuthority:
    run_id: str
    owner_id: str
    fence: int


_CURRENT_AUTHORITY: ContextVar[ResearchExecutionAuthority | None] = ContextVar(
    "northstar_research_execution_authority",
    default=None,
)


def bind_execution_authority(authority: ResearchExecutionAuthority) -> Token:
    return _CURRENT_AUTHORITY.set(authority)


def reset_execution_authority(token: Token) -> None:
    _CURRENT_AUTHORITY.reset(token)


def current_execution_authority(run_id: str) -> ResearchExecutionAuthority | None:
    authority = _CURRENT_AUTHORITY.get()
    return authority if authority is not None and authority.run_id == run_id else None


def assert_execution_authority(
    run: object,
    *,
    owner_id: str | None = None,
    fence: int | None = None,
) -> None:
    run_id = getattr(run, "id", None)
    current = current_execution_authority(run_id) if isinstance(run_id, str) else None
    expected_owner = owner_id if owner_id is not None else getattr(current, "owner_id", None)
    expected_fence = fence if fence is not None else getattr(current, "fence", None)
    if (expected_owner is None) != (expected_fence is None):
        raise RuntimeError("research execution authority is incomplete")
    if expected_owner is None:
        if getattr(run, "execution_owner_id", None) is not None:
            raise RuntimeError("research execution authority is required")
        return
    if (
        getattr(run, "execution_owner_id", None) != expected_owner
        or getattr(run, "execution_fence", None) != expected_fence
    ):
        raise RuntimeError("stale quantitative research execution fence")
