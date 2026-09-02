#!/usr/bin/env python3
"""Run bounded official-provider probes and emit only safe machine-readable evidence."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import EvidenceRequest
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.alpaca_corporate_actions_provider import (
    AlpacaCorporateActionsProvider,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import (
    AlpacaSipEvidenceProvider,
    EvidenceProviderError,
)
from us_stock_quant.infrastructure.massive_corporate_actions_provider import (
    MassiveCorporateActionsProvider,
)
from us_stock_quant.infrastructure.massive_evidence_provider import (
    MassiveBarsEvidenceProvider,
)
from us_stock_quant.infrastructure.nasdaq_provider import NasdaqUniverseProvider
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.sec_provider import SecFundamentalProvider
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.treasury_provider import TreasuryRateProvider
from us_stock_quant.infrastructure.twelve_data_history_provider import (
    TwelveDataHistoryProvider,
)
from us_stock_quant.infrastructure.wikimedia_sp500_provider import (
    WikimediaSp500Provider,
)

_EXTERNAL_FAILURES = frozenset(
    {"authentication", "entitlement", "rate_limit", "provider_outage", "stale_data"}
)
_SAFE_HEALTH_FIELDS = frozenset(
    {"latest_session", "receipt_sha256", "rows", "pages", "revision_timestamp"}
)


@dataclass(frozen=True, slots=True)
class ProviderProbe:
    name: str
    required: bool
    call: Callable[[], dict[str, object]]


def classify_provider_failure(error: Exception) -> tuple[str, str, bool]:
    if isinstance(error, EvidenceProviderError):
        classification = {
            "evidence_authentication_failed": "authentication",
            "evidence_entitlement_unavailable": "entitlement",
            "evidence_rate_limited": "rate_limit",
            "evidence_provider_unavailable": "provider_outage",
            "evidence_invalid_response": "product_defect",
        }[error.code]
        return classification, error.code, error.retryable
    if isinstance(error, ProviderError):
        classification = {
            "authentication": "authentication",
            "configuration": "authentication",
            "license": "entitlement",
            "entitlement": "entitlement",
            "rate_limited": "rate_limit",
            "stale": "stale_data",
            "point_in_time_incomplete": "stale_data",
            "network": "provider_outage",
            "unavailable": "provider_outage",
            "provider_unavailable": "provider_outage",
        }.get(error.category, "product_defect")
        return classification, error.category, error.retryable
    return "product_defect", "unexpected_failure", False


def _safe_health(value: dict[str, object]) -> dict[str, object]:
    return {key: value[key] for key in sorted(value) if key in _SAFE_HEALTH_FIELDS}


def run_probes(probes: Sequence[ProviderProbe]) -> dict[str, object]:
    results: list[dict[str, object]] = []
    for probe in probes:
        try:
            health = _safe_health(probe.call())
            results.append(
                {
                    "name": probe.name,
                    "required": probe.required,
                    "status": "available",
                    "health": health,
                }
            )
        except Exception as error:  # noqa: BLE001 - report boundary hides raw exceptions.
            classification, safe_code, retryable = classify_provider_failure(error)
            result: dict[str, object] = {
                "name": probe.name,
                "required": probe.required,
                "status": "failed",
                "classification": classification,
                "safe_code": safe_code,
                "retryable": retryable,
            }
            if (
                isinstance(error, (EvidenceProviderError, ProviderError))
                and error.provider is not None
                and error.dataset is not None
            ):
                result.update(provider=error.provider, dataset=error.dataset)
            results.append(result)
    failures = [item for item in results if item["status"] == "failed"]
    product_defect = any(
        item.get("classification") == "product_defect" for item in failures
    )
    required_external = any(
        item["required"] is True and item.get("classification") in _EXTERNAL_FAILURES
        for item in failures
    )
    status = (
        "product_defect"
        if product_defect
        else "external_blocked"
        if required_external
        else "degraded"
        if failures
        else "available"
    )
    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "status": status,
        "counts": {"available": len(results) - len(failures), "failed": len(failures)},
        "providers": results,
    }


def _missing(name: str) -> ProviderError:
    return ProviderError(
        "Provider credentials are missing.",
        category="configuration",
        retryable=False,
        provider=name,
        dataset="configuration",
    )


def _receipt(pages: Sequence[Any]) -> str:
    return canonical_checksum([page.sha256 for page in pages])


def official_probes(settings: ProviderSettings) -> tuple[ProviderProbe, ...]:
    now = datetime.now(UTC)
    calendar = TradingCalendar()
    end = calendar.latest_completed_session(now - timedelta(minutes=15))
    start = end - timedelta(days=14)

    def alpaca_bars() -> dict[str, object]:
        if settings.alpaca_api_key is None or settings.alpaca_secret_key is None:
            raise _missing("alpaca_sip")
        capture = AlpacaSipEvidenceProvider(
            settings.alpaca_api_key, settings.alpaca_secret_key
        ).fetch(EvidenceRequest.sip_daily_bars(("AAPL", "SPY"), start, end))
        latest = max(row.session for row in capture.rows)
        if latest != end or {row.ticker for row in capture.rows} != {"AAPL", "SPY"}:
            raise ProviderError(
                "Alpaca SIP evidence is stale.",
                category="stale",
                retryable=True,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        return {
            "latest_session": latest.isoformat(),
            "rows": len(capture.rows),
            "pages": len(capture.pages),
            "receipt_sha256": _receipt(capture.pages),
        }

    def twelve_bars() -> dict[str, object]:
        if settings.twelve_data_api_key is None:
            raise _missing("twelve_data_bars")
        capture = TwelveDataHistoryProvider(settings.twelve_data_api_key).daily_bars(
            "AAPL", start, end, adjust="none"
        )
        latest = capture.frame["session"].max()
        if latest != end:
            raise ProviderError(
                "Twelve Data evidence is stale.",
                category="stale",
                retryable=True,
                provider="twelve_data_bars",
                dataset="us_equity_daily_bars",
            )
        return {
            "latest_session": latest.isoformat(),
            "rows": len(capture.frame),
            "receipt_sha256": capture.raw_sha256,
        }

    def massive_bars() -> dict[str, object]:
        if settings.massive_api_key is None:
            raise _missing("massive_bars")
        capture = MassiveBarsEvidenceProvider(settings.massive_api_key).fetch(
            EvidenceRequest.massive_daily_bars(("AAPL", "SPY"), start, end)
        )
        latest = max(row.session for row in capture.rows)
        if latest != end or {row.ticker for row in capture.rows} != {"AAPL", "SPY"}:
            raise ProviderError(
                "Massive evidence is stale.",
                category="stale",
                retryable=True,
                provider="massive_bars",
                dataset="us_equity_daily_bars",
            )
        return {
            "latest_session": latest.isoformat(),
            "rows": len(capture.rows),
            "pages": len(capture.pages),
            "receipt_sha256": _receipt(capture.pages),
        }

    def sec_facts() -> dict[str, object]:
        if settings.sec_user_agent is None:
            raise _missing("sec_edgar")
        capture = SecFundamentalProvider(
            settings.sec_user_agent.get_secret_value()
        ).fundamentals_with_evidence(["AAPL"], now, {"AAPL": 200.0})
        if capture.fundamentals.empty or capture.facts.empty or not capture.pages:
            raise ProviderError(
                "SEC evidence is unavailable.",
                category="provider_unavailable",
                retryable=True,
                provider="sec_edgar",
                dataset="company_facts",
            )
        return {
            "rows": len(capture.facts),
            "pages": len(capture.pages),
            "receipt_sha256": capture.content_checksum,
        }

    def treasury() -> dict[str, object]:
        capture = TreasuryRateProvider().capture(now.year)
        if capture.frame.empty:
            raise ProviderError(
                "Treasury evidence is unavailable.",
                category="provider_unavailable",
                retryable=True,
                provider="us_treasury",
                dataset="daily_rates",
            )
        return {"rows": len(capture.frame), "receipt_sha256": capture.raw_sha256}

    def nasdaq() -> dict[str, object]:
        frame = NasdaqUniverseProvider().current()
        if not {"AAPL", "INTC", "SPY"} <= set(frame["ticker"]):
            raise ProviderError(
                "Nasdaq listing evidence is incomplete.",
                category="schema_changed",
                retryable=False,
                provider="nasdaq_trader",
                dataset="us_equity_listings",
            )
        return {
            "rows": len(frame),
            "receipt_sha256": canonical_checksum(
                {
                    "tickers": sorted(frame["ticker"].tolist()),
                    "source_timestamps": frame.attrs.get("source_timestamps", []),
                }
            ),
        }

    def wikimedia() -> dict[str, object]:
        evidence = WikimediaSp500Provider().historical(end, end, now)
        if "AAPL" not in set().union(*evidence.membership.values()):
            raise ProviderError(
                "Wikimedia membership evidence is incomplete.",
                category="point_in_time_incomplete",
                retryable=False,
                provider="wikimedia_sp500",
                dataset="historical_membership",
            )
        return {
            "revision_timestamp": evidence.revision_timestamp.isoformat(),
            "receipt_sha256": evidence.content_sha256,
        }

    def alpaca_actions() -> dict[str, object]:
        if settings.alpaca_api_key is None or settings.alpaca_secret_key is None:
            raise _missing("alpaca_corporate_actions")
        capture = AlpacaCorporateActionsProvider(
            settings.alpaca_api_key, settings.alpaca_secret_key
        ).fetch(
            symbols=("AAPL", "SPY"),
            start=now.date() - timedelta(days=120),
            end=now.date(),
        )
        return {
            "rows": len(capture.items),
            "pages": len(capture.pages),
            "receipt_sha256": _receipt(capture.pages),
        }

    def massive_actions() -> dict[str, object]:
        if settings.massive_api_key is None:
            raise _missing("massive_corporate_actions")
        capture = MassiveCorporateActionsProvider(settings.massive_api_key).fetch(
            symbols=("AAPL", "SPY"),
            start=now.date() - timedelta(days=120),
            end=now.date(),
        )
        return {
            "rows": len(capture.items),
            "pages": len(capture.pages),
            "receipt_sha256": _receipt(capture.pages),
        }

    return (
        ProviderProbe("alpaca_sip", True, alpaca_bars),
        ProviderProbe("twelve_data", True, twelve_bars),
        ProviderProbe("massive_bars", True, massive_bars),
        ProviderProbe("sec_edgar", True, sec_facts),
        ProviderProbe("us_treasury", True, treasury),
        ProviderProbe("nasdaq_trader", True, nasdaq),
        ProviderProbe("wikimedia_sp500", True, wikimedia),
        ProviderProbe("alpaca_corporate_actions", True, alpaca_actions),
        ProviderProbe("massive_corporate_actions", True, massive_actions),
    )


def load_report(project_root: Path) -> dict[str, object]:
    try:
        settings = ProviderSettings.load(project_root)
        return run_probes(official_probes(settings))
    except Exception:  # noqa: BLE001 - CLI boundary must never expose settings or secrets.
        return {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "status": "product_defect",
            "counts": {"available": 0, "failed": 1},
            "providers": [
                {
                    "name": "provider_settings",
                    "required": True,
                    "status": "failed",
                    "classification": "product_defect",
                    "safe_code": "settings_invalid",
                    "retryable": False,
                }
            ],
        }


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--strict", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _arguments()
    report = load_report(args.project_root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {"output": str(args.output), "status": report["status"]},
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return (
        2
        if report["status"] == "product_defect"
        or args.strict
        and report["status"] != "available"
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
