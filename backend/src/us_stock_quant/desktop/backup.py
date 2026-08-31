from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from sqlalchemy import inspect, text

from alembic import command
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION


class MigrationFailed(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class PreMigrationBackup:
    backup_id: str
    database: Path
    manifest: Path
    sha256: str
    source_revision: str


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class BackupService:
    """Protect the SQLite authority before a desktop schema transition."""

    def __init__(self, runtime_root: Path) -> None:
        self.runtime_root = runtime_root.resolve()
        if self.runtime_root == Path(self.runtime_root.anchor):
            raise ValueError("desktop runtime root is invalid")
        self.runtime_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = self.runtime_root / "quant.sqlite3"
        self.root = self.runtime_root / "backups" / "pre-migration"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def current_revision(self) -> str:
        if not self.database.is_file():
            return "absent"
        connection = sqlite3.connect(f"file:{self.database}?mode=ro", uri=True)
        try:
            row = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='alembic_version'"
            ).fetchone()
            if row is None:
                return "unmanaged"
            revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()
            return str(revision[0]) if revision is not None else "unmanaged"
        finally:
            connection.close()

    def create_pre_migration(self) -> PreMigrationBackup:
        if not self.database.is_file() or self.database.is_symlink():
            raise ValueError("desktop database is unavailable")
        free = shutil.disk_usage(self.root).free
        required = max(self.database.stat().st_size * 2, 8 * 1024 * 1024)
        if free < required:
            raise ValueError("insufficient disk space for migration backup")
        backup_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:12]
        destination = self.root / f"{backup_id}.sqlite3"
        staging = self.root / f".{backup_id}.sqlite3.tmp"
        source = sqlite3.connect(self.database)
        try:
            source.execute("PRAGMA wal_checkpoint(FULL)")
        finally:
            source.close()
        shutil.copyfile(self.database, staging)
        with staging.open("rb") as copied:
            os.fsync(copied.fileno())
        integrity = sqlite3.connect(staging)
        try:
            if integrity.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("migration backup integrity check failed")
        finally:
            integrity.close()
        os.replace(staging, destination)
        checksum = _sha256(destination)
        manifest_path = self.root / f"{backup_id}.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "backup_id": backup_id,
                    "created_at": datetime.now(UTC).isoformat(),
                    "database": destination.name,
                    "sha256": checksum,
                    "source_revision": self.current_revision(),
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        return PreMigrationBackup(
            backup_id,
            destination,
            manifest_path,
            checksum,
            self.current_revision(),
        )

    def verify(self, backup: PreMigrationBackup) -> None:
        if (
            not backup.database.is_file()
            or backup.database.is_symlink()
            or _sha256(backup.database) != backup.sha256
        ):
            raise ValueError("migration backup verification failed")
        value = json.loads(backup.manifest.read_text(encoding="utf-8"))
        if value.get("backup_id") != backup.backup_id or value.get("sha256") != backup.sha256:
            raise ValueError("migration backup verification failed")

    def restore(self, backup: PreMigrationBackup) -> None:
        self.verify(backup)
        staging = self.database.with_name(f".{self.database.name}.restore-{uuid4().hex}")
        shutil.copyfile(backup.database, staging)
        if _sha256(staging) != backup.sha256:
            staging.unlink(missing_ok=True)
            raise ValueError("migration backup restore verification failed")
        os.replace(staging, self.database)
        for suffix in ("-wal", "-shm"):
            self.database.with_name(self.database.name + suffix).unlink(missing_ok=True)

    def prune(self, keep: int = 7) -> tuple[str, ...]:
        if type(keep) is not int or keep < 1:
            raise ValueError("backup retention is invalid")
        manifests = sorted(self.root.glob("*.json"), key=lambda item: item.name)
        removed: list[str] = []
        for manifest in manifests[:-keep]:
            value = json.loads(manifest.read_text(encoding="utf-8"))
            backup_id = str(value.get("backup_id", ""))
            database = self.root / str(value.get("database", ""))
            if database.parent != self.root or not database.name.endswith(".sqlite3"):
                raise ValueError("migration backup manifest is unsafe")
            database.unlink(missing_ok=True)
            manifest.unlink()
            removed.append(backup_id)
        return tuple(removed)

    def migrate_or_restore(self, migration) -> PreMigrationBackup | None:  # type: ignore[no-untyped-def]
        if self.current_revision() == CURRENT_SCHEMA_REVISION:
            return None
        backup = self.create_pre_migration() if self.database.is_file() else None
        try:
            migration(self.database)
            self.audit()
        except Exception as error:
            if backup is not None:
                self.restore(backup)
            raise MigrationFailed("desktop_migration_failed") from error
        self.prune()
        return backup

    def audit(self) -> None:
        database = Database.from_path(self.database)
        try:
            with database.engine.connect() as connection:
                revision = connection.scalar(text("SELECT version_num FROM alembic_version"))
                integrity = connection.exec_driver_sql("PRAGMA integrity_check").scalar_one()
                foreign_keys = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
            if revision != CURRENT_SCHEMA_REVISION or integrity != "ok" or foreign_keys:
                raise ValueError("desktop schema audit failed")
        finally:
            database.engine.dispose()


def migrate_desktop_database(database_path: Path, project_root: Path) -> None:
    backend_root = project_root / "backend"
    config = Config(str(backend_root / "alembic.ini"))
    config.cmd_opts = type("Options", (), {"x": [f"db_url=sqlite:///{database_path.resolve()}"]})()
    database = Database.from_path(database_path)
    try:
        tables = set(inspect(database.engine).get_table_names())
        unmanaged = bool(tables) and "alembic_version" not in tables
        if unmanaged:
            database.initialize()
    finally:
        database.engine.dispose()
    if unmanaged:
        command.stamp(config, CURRENT_SCHEMA_REVISION)
    else:
        command.upgrade(config, "head")
