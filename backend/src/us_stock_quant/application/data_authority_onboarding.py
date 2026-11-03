from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.domain.data_authority import DataPermission, DataUsageGrant
from us_stock_quant.infrastructure.terms_document_store import TermsDocumentStore


@dataclass(frozen=True, slots=True)
class AuthorityRequirement:
    id: str
    provider: str
    dataset: str
    terms_url: str
    permissions: tuple[DataPermission, ...]
    required: bool = True


REQUIREMENTS = (
    AuthorityRequirement(
        "alpaca_sip/us_equity_daily_bars",
        "alpaca_sip",
        "us_equity_daily_bars",
        "https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf",
        ("live_decision", "historical_backtest", "raw_storage", "derived_storage"),
    ),
    AuthorityRequirement(
        "massive_bars/us_equity_daily_bars",
        "massive_bars",
        "us_equity_daily_bars",
        "https://massive.com/terms/market_data_terms.pdf",
        ("live_decision", "historical_backtest", "raw_storage", "derived_storage"),
    ),
    AuthorityRequirement(
        "alpaca_corporate_actions/us_equity_corporate_actions",
        "alpaca_corporate_actions",
        "us_equity_corporate_actions",
        "https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf",
        ("live_decision", "historical_backtest", "raw_storage"),
    ),
    AuthorityRequirement(
        "massive_corporate_actions/us_equity_corporate_actions",
        "massive_corporate_actions",
        "us_equity_corporate_actions",
        "https://massive.com/terms/market_data_terms.pdf",
        ("live_decision", "historical_backtest", "raw_storage"),
    ),
    AuthorityRequirement(
        "nasdaq_trader/us_equity_listings",
        "nasdaq_trader",
        "us_equity_listings",
        "https://nasdaqtrader.com/Trader.aspx?id=symbollookup",
        ("live_decision", "historical_backtest", "raw_storage"),
    ),
    AuthorityRequirement(
        "sec_edgar/company_facts",
        "sec_edgar",
        "company_facts",
        "https://www.sec.gov/about/webmaster-frequently-asked-questions",
        ("live_decision", "historical_backtest", "raw_storage"),
    ),
    AuthorityRequirement(
        "sec_edgar/original_filing",
        "sec_edgar",
        "original_filing",
        "https://www.sec.gov/about/webmaster-frequently-asked-questions",
        ("historical_backtest", "raw_storage"),
        required=False,
    ),
    AuthorityRequirement(
        "fdic_bankfind/bank_call_reports",
        "fdic_bankfind",
        "bank_call_reports",
        "https://www.fdic.gov/about/website-policies",
        ("historical_backtest", "raw_storage"),
        required=False,
    ),
    AuthorityRequirement(
        "wikimedia_sp500/historical_membership",
        "wikimedia_sp500",
        "historical_membership",
        "https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use",
        ("live_decision", "historical_backtest", "raw_storage"),
    ),
    AuthorityRequirement(
        "us_treasury/daily_rates",
        "us_treasury",
        "daily_rates",
        "https://home.treasury.gov/treasury-daily-interest-rate-xml-feed",
        ("live_decision", "historical_backtest", "raw_storage"),
    ),
)

_BY_ID = {item.id: item for item in REQUIREMENTS}


class TermsCaptureRequiredError(LookupError):
    pass


class TermsDocumentChangedError(ValueError):
    pass


class AuthorityRequirementError(ValueError):
    pass


class DataAuthorityOnboardingService:
    def __init__(
        self,
        usage_authority: DataUsageAuthorityService,
        terms_store: TermsDocumentStore,
        *,
        transport: Callable[[str], object] | None = None,
    ) -> None:
        self.usage_authority = usage_authority
        self.terms_store = terms_store
        self.transport = transport

    @staticmethod
    def requirements() -> tuple[AuthorityRequirement, ...]:
        return REQUIREMENTS

    def status(self) -> tuple[dict[str, object], ...]:
        result: list[dict[str, object]] = []
        for requirement in REQUIREMENTS:
            capture = self.terms_store.latest(requirement.id)
            result.append(
                {
                    "requirement_id": requirement.id,
                    "provider": requirement.provider,
                    "dataset": requirement.dataset,
                    "terms_url": requirement.terms_url,
                    "permissions": list(requirement.permissions),
                    "required": requirement.required,
                    "document_checksum": (
                        capture.document_checksum if capture is not None else None
                    ),
                    "captured_at": capture.captured_at if capture is not None else None,
                    "confirmed_until": (
                        self.usage_authority.confirmed_until(
                            provider=requirement.provider,
                            dataset=requirement.dataset,
                            terms_url=requirement.terms_url,
                            document_checksum=capture.document_checksum,
                            permissions=requirement.permissions,
                        )
                        if capture is not None
                        else None
                    ),
                }
            )
        return tuple(result)

    def refresh_terms(self, requirement_ids: tuple[str, ...]) -> tuple[dict[str, object], ...]:
        if type(requirement_ids) is not tuple:
            raise ValueError("data authority requirement selection is invalid")
        selected = (
            REQUIREMENTS
            if not requirement_ids
            else tuple(self._requirement(requirement_id) for requirement_id in requirement_ids)
        )
        if len({item.id for item in selected}) != len(selected):
            raise ValueError("data authority requirement selection is invalid")
        for requirement in selected:
            self.terms_store.capture(requirement, transport=self.transport)
        status = {item["requirement_id"]: item for item in self.status()}
        return tuple(status[item.id] for item in selected)

    def confirm(
        self,
        *,
        requirement_id: str,
        document_checksum: str,
        expires_at: datetime,
        confirmed: bool,
    ) -> DataUsageGrant:
        if confirmed is not True:
            raise ValueError("data authority requires explicit confirmation")
        requirement = self._requirement(requirement_id)
        capture = self.terms_store.latest(requirement.id)
        if capture is None:
            raise TermsCaptureRequiredError("server-captured terms are required")
        if capture.document_checksum != document_checksum:
            raise TermsDocumentChangedError("the captured terms document has changed")
        return self.usage_authority.attest_and_register(
            provider=requirement.provider,
            dataset=requirement.dataset,
            terms_url=requirement.terms_url,
            document_checksum=document_checksum,
            expires_at=expires_at,
            permissions=requirement.permissions,
            confirmed=True,
        )

    @staticmethod
    def _requirement(requirement_id: str) -> AuthorityRequirement:
        try:
            return _BY_ID[requirement_id]
        except (KeyError, TypeError):
            raise AuthorityRequirementError("data authority requirement is invalid") from None


__all__ = [
    "AuthorityRequirement",
    "AuthorityRequirementError",
    "DataAuthorityOnboardingService",
    "REQUIREMENTS",
    "TermsCaptureRequiredError",
    "TermsDocumentChangedError",
]
