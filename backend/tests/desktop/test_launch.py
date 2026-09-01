import json
from pathlib import Path

import pytest

from us_stock_quant.desktop.launch import DesktopLaunchEnvelope, desktop_launch_error_code


def test_launch_envelope_accepts_only_allowlisted_fields(tmp_path: Path) -> None:
    envelope = DesktopLaunchEnvelope.from_json_line(
        json.dumps(
            {
                "session_token": "A" * 48,
                "runtime": str(tmp_path / "Northstar"),
                "secrets": {"twelve_data_api_key": "secret-1234"},
                "non_secret": {"news_ai_model": "gpt-test"},
            }
        )
    )

    assert envelope.runtime == tmp_path / "Northstar"
    assert envelope.secrets["twelve_data_api_key"].get_secret_value() == "secret-1234"


@pytest.mark.parametrize(
    "payload",
    [
        {
            "session_token": "A" * 48,
            "runtime": "/tmp/n",
            "secrets": {"twelve_data_api_key": ""},
            "extra": 1,
        },
        {
            "session_token": "short",
            "runtime": "/tmp/n",
            "secrets": {},
        },
        {
            "session_token": "A" * 48,
            "runtime": "/tmp/n",
            "secrets": {"unknown_key": "must-not-echo"},
        },
    ],
)
def test_launch_envelope_rejects_invalid_input_without_echoing_values(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="desktop launch envelope is invalid") as captured:
        DesktopLaunchEnvelope.from_json_line(json.dumps(payload))

    assert "must-not-echo" not in str(captured.value)
    assert "unknown_key" not in str(captured.value)


def test_launch_envelope_repr_is_redacted(tmp_path: Path) -> None:
    marker = "never-print-desktop-secret"
    envelope = DesktopLaunchEnvelope.from_json_line(
        json.dumps(
            {
                "session_token": "B" * 48,
                "runtime": str(tmp_path / "Northstar"),
                "secrets": {"finnhub_api_key": marker},
            }
        )
    )

    assert marker not in repr(envelope)
    assert "B" * 48 not in repr(envelope)


def test_desktop_launch_error_code_accepts_only_known_safe_stage_codes() -> None:
    class PackagedFailure(RuntimeError):
        code = "desktop_migration_failed"

    class UnsafeFailure(RuntimeError):
        code = "secret-value-from-provider"

    assert desktop_launch_error_code(PackagedFailure()) == "desktop_migration_failed"
    assert desktop_launch_error_code(UnsafeFailure()) == "desktop_launch_failed"
    assert desktop_launch_error_code(RuntimeError("internal path")) == "desktop_launch_failed"
