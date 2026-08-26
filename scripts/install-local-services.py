#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import plistlib
import stat
import subprocess
import tempfile
from pathlib import Path

LABELS = ("com.northstar.api", "com.northstar.operations")


def _safe_existing(path: Path, *, directory: bool) -> Path:
    if not path.is_absolute():
        raise ValueError("service path is invalid")
    info = path.lstat()
    if directory and (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)):
        raise ValueError("service path is invalid")
    if not directory and not (
        stat.S_ISREG(info.st_mode)
        or (stat.S_ISLNK(info.st_mode) and path.resolve(strict=True).is_file())
    ):
        raise ValueError("service path is invalid")
    return path


def _atomic_write(path: Path, payload: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _job(template: Path, *, arguments: list[str], project: Path, log: Path) -> bytes:
    value = plistlib.loads(template.read_bytes())
    value["ProgramArguments"] = arguments
    value["WorkingDirectory"] = str(project)
    value["StandardOutPath"] = str(log)
    value["StandardErrorPath"] = str(log)
    return plistlib.dumps(value, sort_keys=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--render-only", action="store_true")
    try:
        args = parser.parse_args(argv)
        project = _safe_existing(args.project, directory=True)
        runtime = _safe_existing(args.runtime, directory=True)
        python = _safe_existing(args.python, directory=False)
        target = _safe_existing(args.target, directory=True)
        templates = project / "ops" / "launchd"
        # Packaged tests may use a minimal project directory; templates always
        # come from this script.
        if not templates.is_dir():
            templates = Path(__file__).resolve().parents[1] / "ops" / "launchd"
        log_root = runtime / "logs"
        log_root.mkdir(mode=0o700, exist_ok=True)
        common = [str(python), "-m", "us_stock_quant.cli", "--runtime", str(runtime)]
        payloads = {
            LABELS[0]: _job(
                templates / f"{LABELS[0]}.plist.template",
                arguments=[*common, "serve", "--host", "127.0.0.1", "--port", "8000"],
                project=project,
                log=log_root / "api.log",
            ),
            LABELS[1]: _job(
                templates / f"{LABELS[1]}.plist.template",
                arguments=[*common, "operations", "run-due"],
                project=project,
                log=log_root / "operations.log",
            ),
        }
        for label, payload in payloads.items():
            _atomic_write(target / f"{label}.plist", payload)
        if not args.render_only:
            domain = f"gui/{os.getuid()}"
            for label in LABELS:
                subprocess.run(
                    [
                        "/bin/launchctl",
                        "bootout",
                        domain,
                        str(target / f"{label}.plist"),
                    ],
                    check=False,
                    capture_output=True,
                )
                result = subprocess.run(
                    [
                        "/bin/launchctl",
                        "bootstrap",
                        domain,
                        str(target / f"{label}.plist"),
                    ],
                    check=False,
                    capture_output=True,
                )
                if result.returncode != 0:
                    raise RuntimeError("launch service installation failed")
    except (OSError, RuntimeError, ValueError, plistlib.InvalidFileException):
        print("local service installation failed")
        return 2
    print("local services rendered" if args.render_only else "local services installed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
