from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.settings import ProviderSettings

ROOT = Path(__file__).parents[3]
SCRIPT = ROOT / "scripts" / "verify-official-providers.py"


def _module():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("verify_official_providers", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_provider_failure_classification_is_fixed() -> None:
    module = _module()

    assert module.classify_provider_failure(
        EvidenceProviderError("evidence_authentication_failed", False)
    ) == ("authentication", "evidence_authentication_failed", False)
    assert module.classify_provider_failure(
        EvidenceProviderError("evidence_entitlement_unavailable", False)
    ) == ("entitlement", "evidence_entitlement_unavailable", False)
    assert module.classify_provider_failure(
        EvidenceProviderError("evidence_rate_limited", True)
    ) == ("rate_limit", "evidence_rate_limited", True)
    assert module.classify_provider_failure(
        ProviderError("hidden", category="authentication", retryable=False)
    ) == ("authentication", "authentication", False)
    assert module.classify_provider_failure(
        ProviderError("hidden", category="network", retryable=True)
    ) == ("provider_outage", "network", True)
    assert module.classify_provider_failure(
        ProviderError("hidden", category="stale", retryable=True)
    ) == ("stale_data", "stale", True)
    assert module.classify_provider_failure(RuntimeError("unexpected")) == (
        "product_defect",
        "unexpected_failure",
        False,
    )


def test_official_probe_set_matches_the_eight_formal_sources() -> None:
    module = _module()

    assert [(item.name, item.required) for item in module.official_probes(ProviderSettings())] == [
        ("alpaca_sip", True),
        ("massive_bars", True),
        ("sec_edgar", True),
        ("us_treasury", True),
        ("nasdaq_trader", True),
        ("wikimedia_sp500", True),
        ("alpaca_corporate_actions", True),
        ("massive_corporate_actions", True),
    ]


def test_probe_report_never_contains_raw_failure_text() -> None:
    module = _module()

    def healthy() -> dict[str, object]:
        return {"latest_session": "2026-09-01", "receipt_sha256": "a" * 64}

    def broken() -> dict[str, object]:
        raise ProviderError(
            "secret-token-must-never-appear",
            category="rate_limited",
            retryable=True,
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
        )

    report = module.run_probes(
        (
            module.ProviderProbe("treasury", False, healthy),
            module.ProviderProbe("twelve_data", True, broken),
        )
    )

    assert report["status"] == "external_blocked"
    assert report["counts"] == {"available": 1, "failed": 1}
    assert report["providers"][1] == {
        "name": "twelve_data",
        "required": True,
        "status": "failed",
        "classification": "rate_limit",
        "safe_code": "rate_limited",
        "retryable": True,
        "provider": "twelve_data_bars",
        "dataset": "us_equity_daily_bars",
    }
    assert "secret-token" not in json.dumps(report)


def test_settings_failure_is_machine_readable_and_never_leaks_raw_text(
    monkeypatch,
    tmp_path: Path,
) -> None:
    module = _module()

    def broken_settings(_project_root: Path):  # type: ignore[no-untyped-def]
        raise ValueError("secret-token-must-never-appear")

    monkeypatch.setattr(module.ProviderSettings, "load", broken_settings)

    report = module.load_report(tmp_path)

    assert report["status"] == "product_defect"
    assert report["counts"] == {"available": 0, "failed": 1}
    assert report["providers"] == [
        {
            "name": "provider_settings",
            "required": True,
            "status": "failed",
            "classification": "product_defect",
            "safe_code": "settings_invalid",
            "retryable": False,
        }
    ]
    assert "secret-token" not in json.dumps(report)
