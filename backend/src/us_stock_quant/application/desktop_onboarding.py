from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from us_stock_quant.application.data_authority_onboarding import DataAuthorityOnboardingService
from us_stock_quant.application.data_bootstrap import DataBootstrapService
from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.application.personal_accounts import PersonalAccountService
from us_stock_quant.domain.provider_configuration import (
    DesktopSetting,
    provider_registry,
)
from us_stock_quant.infrastructure.provider_configuration_repositories import (
    DesktopConfigurationRepository,
)

OnboardingStep = Literal["profile", "providers", "terms", "bootstrap", "complete"]


class DesktopOnboardingService:
    def __init__(
        self,
        repository: DesktopConfigurationRepository,
        accounts: PersonalAccountService,
        authority: DataAuthorityOnboardingService,
        usage: DataUsageAuthorityService,
        bootstrap: DataBootstrapService | None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self.accounts = accounts
        self.authority = authority
        self.usage = usage
        self.bootstrap = bootstrap
        self.clock = clock

    def _terms_ready(self, now: datetime) -> tuple[bool, list[dict[str, object]]]:
        captures = {item["requirement_id"]: item for item in self.authority.status()}
        blockers: list[dict[str, object]] = []
        for requirement in self.authority.requirements():
            if not requirement.required:
                continue
            capture = captures.get(requirement.id)
            if capture is None or capture.get("document_checksum") is None:
                blockers.append(
                    self._blocker(
                        "terms_missing",
                        requirement_id=requirement.id,
                        recovery_action="confirm_terms",
                    )
                )
                continue
            try:
                for permission in requirement.permissions:
                    self.usage.resolve(
                        provider=requirement.provider,
                        dataset=requirement.dataset,
                        purpose=permission,
                        now=now,
                    )
            except LookupError:
                blockers.append(
                    self._blocker(
                        "terms_missing",
                        requirement_id=requirement.id,
                        recovery_action="confirm_terms",
                    )
                )
            except ValueError:
                blockers.append(
                    self._blocker(
                        "terms_changed",
                        requirement_id=requirement.id,
                        recovery_action="confirm_terms",
                    )
                )
        return not blockers, blockers

    @staticmethod
    def _bootstrap_is_ready(progress: object | None) -> bool:
        if progress is None:
            return False
        completed = getattr(progress, "completed", 0)
        total = getattr(progress, "total", 0)
        reasons = set(getattr(progress, "blocking_reasons", ()))
        next_retry_at = getattr(progress, "next_retry_at", None)
        if total <= 0 or completed <= 0:
            return False
        if completed == total and not reasons:
            return True
        return next_retry_at is None and reasons == {"schema_changed"}

    @staticmethod
    def _blocker(
        code: str,
        *,
        provider_id: str | None = None,
        requirement_id: str | None = None,
        recovery_action: str,
    ) -> dict[str, object]:
        return {
            "code": code,
            "provider_id": provider_id,
            "requirement_id": requirement_id,
            "recovery_action": recovery_action,
        }

    def read(self) -> dict[str, object]:
        now = self.clock().astimezone(UTC)
        blockers: list[dict[str, object]] = []
        profile_ready = bool(self.accounts.repository.list_accounts())
        if not profile_ready:
            blockers.append(self._blocker("profile_missing", recovery_action="complete_profile"))

        providers_ready = True
        for provider_id, definition in provider_registry().items():
            if not definition.required:
                continue
            checkpoint = self.repository.get_checkpoint(f"provider_{provider_id}")
            if checkpoint is None or checkpoint.status != "verified":
                providers_ready = False
                blockers.append(
                    self._blocker(
                        "provider_unhealthy",
                        provider_id=provider_id,
                        recovery_action="test_provider",
                    )
                )

        terms_ready, terms_blockers = self._terms_ready(now)
        blockers.extend(terms_blockers)

        progress = self.bootstrap.progress() if self.bootstrap is not None else None
        bootstrap_ready = self._bootstrap_is_ready(progress)
        if not bootstrap_ready:
            if progress is not None and "rate_limited" in progress.blocking_reasons:
                blockers.append(self._blocker("rate_limited", recovery_action="wait_until_retry"))
            else:
                blockers.append(
                    self._blocker("bootstrap_in_progress", recovery_action="retry_task")
                )

        current_step: OnboardingStep = (
            "profile"
            if not profile_ready
            else "providers"
            if not providers_ready
            else "terms"
            if not terms_ready
            else "bootstrap"
            if not bootstrap_ready
            else "complete"
        )
        return {
            "current_step": current_step,
            "profile_ready": profile_ready,
            "providers_ready": providers_ready,
            "terms_ready": terms_ready,
            "bootstrap_ready": bootstrap_ready,
            "blockers": blockers,
        }

    def visit(self, requested_step: OnboardingStep) -> dict[str, object]:
        if requested_step not in {"profile", "providers", "terms", "bootstrap", "complete"}:
            raise ValueError("onboarding step is invalid")
        state = self.read()
        if requested_step == "complete" and state["current_step"] != "complete":
            raise LookupError("onboarding is incomplete")
        self.repository.put_setting(DesktopSetting("onboarding_step", requested_step, self.clock()))
        return state


__all__ = ["DesktopOnboardingService", "OnboardingStep"]
