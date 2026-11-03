from __future__ import annotations

import json
import os
import selectors
import subprocess
import sys
import time
from pathlib import Path

import httpx


def test_cli_desktop_serve_reads_secret_launch_from_stdin_only(tmp_path: Path) -> None:
    token = "D" * 48
    marker = "desktop-cli-secret-marker"
    command = [sys.executable, "-m", "us_stock_quant.cli", "desktop-serve", "--launch-stdin"]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={
            key: value
            for key, value in os.environ.items()
            if not any(fragment in key.lower() for fragment in ("api_key", "token", "secret"))
        },
    )
    try:
        assert process.stdin is not None
        process.stdin.write(
            json.dumps(
                {
                    "session_token": token,
                    "runtime": str(tmp_path / "Library/Application Support/Northstar"),
                    "secrets": {"finnhub_api_key": marker},
                    "non_secret": {"news_background_enabled": False},
                }
            )
            + "\n"
        )
        process.stdin.close()
        process.stdin = None

        assert process.stdout is not None
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        assert selector.select(timeout=20), "desktop Core did not emit readiness"
        ready_line = process.stdout.readline()
        ready = json.loads(ready_line)
        assert set(ready) == {"event", "pid", "port"}, ready
        assert ready["event"] == "ready"

        deadline = time.monotonic() + 20
        while True:
            try:
                response = httpx.get(
                    f"http://127.0.0.1:{ready['port']}/api/v1/health",
                    headers={"X-Northstar-Session": token},
                    timeout=1,
                )
                if response.status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() >= deadline:
                raise AssertionError("desktop Core did not become healthy")
            time.sleep(0.05)

        assert marker not in ready_line
        assert token not in ready_line
        assert marker not in " ".join(command)
        assert token not in " ".join(command)
    finally:
        process.terminate()
        try:
            stdout, stderr = process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate(timeout=5)
        captured = ready_line + stdout + stderr if "ready_line" in locals() else stdout + stderr
        assert marker not in captured
        assert token not in captured
