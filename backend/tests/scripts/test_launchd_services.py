from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
INSTALL = ROOT / "scripts" / "install-local-services.py"
UNINSTALL = ROOT / "scripts" / "uninstall-local-services.py"


def _run(script: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *arguments],
        check=False,
        capture_output=True,
        text=True,
    )


def test_rendered_jobs_use_explicit_paths_fixed_schedule_and_no_secrets(tmp_path: Path) -> None:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    target = tmp_path / "agents"
    python = tmp_path / "venv" / "bin" / "python"
    for path in (project, runtime, python.parent, target):
        path.mkdir(parents=True, exist_ok=True)
    python.write_bytes(b"python")

    result = _run(
        INSTALL,
        "--project",
        str(project),
        "--runtime",
        str(runtime),
        "--python",
        str(python),
        "--target",
        str(target),
        "--render-only",
    )
    assert result.returncode == 0, result.stderr

    api = plistlib.loads((target / "com.northstar.api.plist").read_bytes())
    operations = plistlib.loads((target / "com.northstar.operations.plist").read_bytes())
    assert api["Label"] == "com.northstar.api"
    assert api["RunAtLoad"] is True and api["KeepAlive"] is True
    assert api["ProgramArguments"] == [
        str(python),
        "-m",
        "us_stock_quant.cli",
        "--runtime",
        str(runtime),
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "8000",
    ]
    assert operations["Label"] == "com.northstar.operations"
    assert operations["StartInterval"] == 900
    assert operations["ProgramArguments"][-2:] == ["operations", "run-due"]
    rendered = b"".join(path.read_bytes() for path in sorted(target.iterdir()))
    assert b".env" not in rendered
    assert b"API_KEY" not in rendered
    assert b"TOKEN" not in rendered


def test_render_accepts_a_venv_python_symlink_to_a_regular_interpreter(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    target = tmp_path / "agents"
    python = tmp_path / "venv" / "bin" / "python"
    interpreter = tmp_path / "python3.12"
    for path in (project, runtime, python.parent, target):
        path.mkdir(parents=True, exist_ok=True)
    interpreter.write_bytes(b"python")
    python.symlink_to(interpreter)

    result = _run(
        INSTALL,
        "--project",
        str(project),
        "--runtime",
        str(runtime),
        "--python",
        str(python),
        "--target",
        str(target),
        "--render-only",
    )

    assert result.returncode == 0, result.stderr
    api = plistlib.loads((target / "com.northstar.api.plist").read_bytes())
    assert api["ProgramArguments"][0] == str(python)


def test_render_is_atomic_idempotent_and_uninstall_is_exact(tmp_path: Path) -> None:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    target = tmp_path / "agents"
    python = tmp_path / "python"
    project.mkdir()
    runtime.mkdir()
    target.mkdir()
    python.write_bytes(b"python")
    arguments = (
        "--project",
        str(project),
        "--runtime",
        str(runtime),
        "--python",
        str(python),
        "--target",
        str(target),
        "--render-only",
    )
    assert _run(INSTALL, *arguments).returncode == 0
    first = {path.name: path.read_bytes() for path in target.iterdir()}
    assert _run(INSTALL, *arguments).returncode == 0
    assert {path.name: path.read_bytes() for path in target.iterdir()} == first
    unrelated = target / "keep.plist"
    unrelated.write_text("keep", encoding="utf-8")

    removed = _run(UNINSTALL, "--target", str(target), "--render-only")
    assert removed.returncode == 0
    assert unrelated.read_text(encoding="utf-8") == "keep"
    assert sorted(path.name for path in target.iterdir()) == ["keep.plist"]


def test_render_rejects_relative_symlink_and_missing_paths(tmp_path: Path) -> None:
    target = tmp_path / "agents"
    target.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(project, target_is_directory=True)

    result = _run(
        INSTALL,
        "--project",
        str(linked),
        "--runtime",
        str(tmp_path / "missing"),
        "--python",
        str(tmp_path / "missing-python"),
        "--target",
        str(target),
        "--render-only",
    )
    assert result.returncode == 2
    assert "missing-python" not in result.stdout
    assert "linked" not in result.stdout
