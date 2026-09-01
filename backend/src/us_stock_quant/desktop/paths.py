from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class DesktopPaths:
    runtime: Path
    database: Path
    snapshots: Path
    reports: Path
    backups: Path
    logs: Path

    @classmethod
    def for_home(cls, home: Path) -> DesktopPaths:
        resolved_home = home.expanduser().resolve()
        root = resolved_home / "Library" / "Application Support" / "Northstar"
        return cls(
            runtime=root,
            database=root / "quant.sqlite3",
            snapshots=root / "snapshots",
            reports=root / "reports",
            backups=root / "backups",
            logs=resolved_home / "Library" / "Logs" / "Northstar",
        )

    def ensure(self) -> None:
        for directory in (
            self.runtime,
            self.snapshots,
            self.reports,
            self.backups,
            self.logs,
        ):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(directory, 0o700)
