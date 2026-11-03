from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[3]
SCRIPT = ROOT / "scripts" / "verify-factor-lifecycle.py"


def _module():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("verify_factor_lifecycle", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_failure_classification_is_fixed_and_safe() -> None:
    module = _module()

    assert module.classify_failure("provider_rate_limited") == "rate_limit"
    assert module.classify_failure("stale_data") == "stale_data"
    assert module.classify_failure("HTTP 401") == "authentication"
    assert module.classify_failure("HTTP 402") == "entitlement"
    assert module.classify_failure("HTTP 403") == "entitlement"
    assert module.classify_failure("sip entitlement required") == "entitlement"
    assert module.classify_failure("provider unavailable") == "provider_outage"
    assert module.classify_failure("unexpected") == "product_defect"


def test_missing_runtime_writes_machine_readable_safe_report(tmp_path: Path) -> None:
    output = tmp_path / "factor-lifecycle.json"
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--mode",
            "offline",
            "--runtime",
            str(tmp_path / "missing"),
            "--output",
            str(output),
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
    )

    assert result.returncode == 2
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["verified"] is False
    assert report["failure_classification"] == "runtime_unavailable"
    assert set(json.loads(result.stdout)) == {
        "failure_classification",
        "output",
        "verified",
    }
