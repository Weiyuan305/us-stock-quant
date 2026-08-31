#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

TARGET = "aarch64-apple-darwin"


def generate(
    *,
    version: str,
    commit: str,
    dirty: bool,
    release_url: str,
    built_at: str | None = None,
) -> dict[str, str]:
    parsed = urlsplit(release_url)
    if dirty:
        raise ValueError("release build requires a clean tree")
    if re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        raise ValueError("release commit is invalid")
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        raise ValueError("release URL is invalid")
    timestamp = built_at or datetime.now(UTC).replace(microsecond=0).isoformat()
    return {
        "version": version,
        "commit": commit,
        "built_at": timestamp,
        "target": TARGET,
        "release_page_url": release_url,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--dirty", action="store_true")
    parser.add_argument("--release-url", required=True)
    parser.add_argument("--built-at")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    value = generate(
        version=args.version,
        commit=args.commit,
        dirty=args.dirty,
        release_url=args.release_url,
        built_at=args.built_at,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(value, sort_keys=True, separators=(",", ":")), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
