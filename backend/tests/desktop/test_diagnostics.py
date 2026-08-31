from __future__ import annotations

import zipfile
from pathlib import Path

from us_stock_quant.desktop.diagnostics import DiagnosticExporter


def test_diagnostic_export_is_allowlisted_and_redacts_sensitive_fields(tmp_path: Path) -> None:
    secret = "sk-never-print-this-secret"
    archive = DiagnosticExporter(tmp_path).export_safe(
        build={"version": "0.2.0", "api_key": secret},
        schema_revision="20260831_0026",
        provider_states={"alpaca": "healthy", "request_payload": secret},
        task_counts={"queued": 2, "balance": 99},
        known_secrets=(secret,),
    )

    with zipfile.ZipFile(archive) as source:
        assert source.namelist() == ["diagnostic.json"]
        value = source.read("diagnostic.json").decode()
    assert secret not in value
    assert "api_key" not in value
    assert "request_payload" not in value
    assert '"alpaca": "healthy"' in value
    assert '"queued": 2' in value
