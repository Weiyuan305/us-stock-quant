from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.runtime_backup import RuntimeBackupService
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION

NOW = datetime(2026, 8, 24, 13, tzinfo=UTC)
BACKEND_ROOT = Path(__file__).resolve().parents[2]


def test_runtime_schema_revision_matches_migration_head() -> None:
    script = ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini")))

    assert script.get_current_head() == CURRENT_SCHEMA_REVISION


def _runtime(root: Path) -> tuple[Database, RuntimeBackupService]:
    root.mkdir()
    database = Database.from_path(root / "quant.sqlite3")
    database.initialize()
    snapshot = root / "snapshots" / "live" / "snapshot-a"
    snapshot.mkdir(parents=True)
    (snapshot / "manifest.json").write_text('{"mode":"live"}', encoding="utf-8")
    service = RuntimeBackupService(root, database=database, clock=lambda: NOW)
    return database, service


def test_online_backup_verifies_and_restores_to_a_new_runtime(tmp_path: Path) -> None:
    database, service = _runtime(tmp_path / "runtime")
    try:
        backup = service.create("daily")

        assert service.verify(backup.backup_id) == backup
        restored = service.restore(backup.backup_id, tmp_path / "restored-runtime")
        assert restored.database_integrity == "ok"
        assert restored.foreign_keys == "ok"
        assert restored.schema_revision == CURRENT_SCHEMA_REVISION
        assert (restored.path / "snapshots/live/snapshot-a/manifest.json").is_file()
    finally:
        database.engine.dispose()


def test_restore_refuses_existing_target_and_corrupt_member(tmp_path: Path) -> None:
    database, service = _runtime(tmp_path / "runtime")
    try:
        backup = service.create("daily")
        target = tmp_path / "existing"
        target.mkdir()
        with pytest.raises(ValueError, match="restore target must be new"):
            service.restore(backup.backup_id, target)

        member = service.backup_root / backup.backup_id / "quant.sqlite3"
        member.write_bytes(member.read_bytes() + b"corrupt")
        with pytest.raises(ValueError, match="backup integrity"):
            service.verify(backup.backup_id)
    finally:
        database.engine.dispose()


def test_backup_rejects_symlink_hardlink_and_unknown_runtime_members(tmp_path: Path) -> None:
    database, service = _runtime(tmp_path / "runtime")
    try:
        unsafe = service.runtime_root / "factor-research"
        unsafe.mkdir()
        os.symlink(service.runtime_root / "quant.sqlite3", unsafe / "linked.sqlite3")
        with pytest.raises(ValueError, match="runtime backup source is unsafe"):
            service.create("daily")
        (unsafe / "linked.sqlite3").unlink()

        original = unsafe / "artifact.json"
        original.write_text("{}", encoding="utf-8")
        os.link(original, unsafe / "hardlink.json")
        with pytest.raises(ValueError, match="runtime backup source is unsafe"):
            service.create("daily")
    finally:
        database.engine.dispose()


def test_backup_omits_known_runtime_locks_but_rejects_other_hidden_members(tmp_path: Path) -> None:
    database, service = _runtime(tmp_path / "runtime")
    try:
        snapshot_lock = service.runtime_root / "snapshots" / ".live-refresh.lock"
        snapshot_lock.write_bytes(b"")
        execution_locks = service.runtime_root / "quant-research" / "execution-locks"
        execution_locks.mkdir(parents=True)
        (execution_locks / "run-safe.lock").write_bytes(b"")
        publication_lock = (
            service.runtime_root
            / "factor-research"
            / "research"
            / "factor-evaluations"
            / ".publication.lock"
        )
        publication_lock.parent.mkdir(parents=True)
        publication_lock.write_bytes(b"")

        backup = service.create("daily")

        paths = {member.path for member in backup.members}
        assert "snapshots/.live-refresh.lock" not in paths
        assert not any(path.startswith("quant-research/execution-locks/") for path in paths)
        assert "factor-research/research/factor-evaluations/.publication.lock" not in paths

        (service.runtime_root / "snapshots" / ".env").write_text("unsafe", encoding="utf-8")
        with pytest.raises(ValueError, match="runtime backup source is unsafe"):
            service.create("daily")
    finally:
        database.engine.dispose()


def test_retention_prunes_only_published_backup_directories(tmp_path: Path) -> None:
    database, service = _runtime(tmp_path / "runtime")
    try:
        backups = [service.create("daily") for _ in range(16)]
        removed = service.prune()

        assert len(removed) == 2
        assert tuple(item.backup_id for item in service.list("daily")) == tuple(
            item.backup_id for item in backups[-14:]
        )
    finally:
        database.engine.dispose()
