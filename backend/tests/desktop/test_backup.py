from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from us_stock_quant.desktop.backup import BackupService, MigrationFailed


def _seed(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE holdings (ticker TEXT PRIMARY KEY)")
    connection.execute("INSERT INTO holdings VALUES ('INTC')")
    connection.commit()
    connection.close()
    return path


def _checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_failed_migration_restores_the_verified_backup(tmp_path: Path) -> None:
    service = BackupService(tmp_path)
    original = _seed(service.database)
    checksum = _checksum(original)

    with pytest.raises(MigrationFailed, match="desktop_migration_failed"):
        service.migrate_or_restore(
            lambda path: path.write_bytes(b"destroyed") or (_ for _ in ()).throw(RuntimeError())
        )

    assert _checksum(original) == checksum
    assert sqlite3.connect(original).execute("SELECT ticker FROM holdings").fetchone() == ("INTC",)


def test_corrupt_pre_migration_backup_is_rejected(tmp_path: Path) -> None:
    service = BackupService(tmp_path)
    _seed(service.database)
    backup = service.create_pre_migration()
    backup.database.write_bytes(b"corrupt")

    with pytest.raises(ValueError, match="verification"):
        service.verify(backup)


def test_pre_migration_retention_keeps_seven(tmp_path: Path) -> None:
    service = BackupService(tmp_path)
    _seed(service.database)
    for _ in range(9):
        service.create_pre_migration()

    assert len(service.prune()) == 2
    assert len(tuple(service.root.glob("*.json"))) == 7
