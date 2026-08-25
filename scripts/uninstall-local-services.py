#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import stat
import subprocess
from pathlib import Path

LABELS = ("com.northstar.api", "com.northstar.operations")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--render-only", action="store_true")
    try:
        args = parser.parse_args(argv)
        if not args.target.is_absolute():
            raise ValueError("service path is invalid")
        info = args.target.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("service path is invalid")
        domain = f"gui/{os.getuid()}"
        for label in LABELS:
            path = args.target / f"{label}.plist"
            if path.exists() or path.is_symlink():
                details = path.lstat()
                if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
                    raise ValueError("service file is invalid")
                if not args.render_only:
                    subprocess.run(
                        ["/bin/launchctl", "bootout", domain, str(path)],
                        check=False,
                        capture_output=True,
                    )
                path.unlink()
        descriptor = os.open(args.target, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except (OSError, ValueError):
        print("local service removal failed")
        return 2
    print("local services removed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
