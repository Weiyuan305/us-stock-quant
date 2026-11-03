from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from us_stock_quant.infrastructure import runtime_backup as runtime_backup_module
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import RuntimeBackupORM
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


def test_create_persists_initial_verification_and_explicit_verify_is_read_only(
    tmp_path: Path,
) -> None:
    database, service = _runtime(tmp_path / "runtime")
    try:
        backup = service.create("daily")
        with database.session_factory() as session:
            initial = session.get(RuntimeBackupORM, backup.backup_id).verified_at
        assert initial is not None
        assert initial.replace(tzinfo=UTC) == NOW

        later = datetime(2026, 8, 24, 14, tzinfo=UTC)
        service.clock = lambda: later
        service.verify(backup.backup_id)

        with database.session_factory() as session:
            verified_at = session.get(RuntimeBackupORM, backup.backup_id).verified_at
        assert verified_at == initial
    finally:
        database.engine.dispose()


def test_database_uses_its_own_capacity_bound_and_streaming_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, service = _runtime(tmp_path / "runtime")
    source_size = (service.runtime_root / "quant.sqlite3").stat().st_size
    original_read = runtime_backup_module._read_regular

    def reject_whole_database_read(path: Path, maximum: int, message: str) -> bytes:
        if path.name == "quant.sqlite3":
            raise AssertionError("database members must not be read into memory")
        return original_read(path, maximum, message)

    monkeypatch.setattr(runtime_backup_module, "_MAX_MEMBER_BYTES", source_size - 1)
    monkeypatch.setattr(
        runtime_backup_module, "_MAX_DATABASE_BYTES", source_size * 2, raising=False
    )
    monkeypatch.setattr(runtime_backup_module, "_read_regular", reject_whole_database_read)
    try:
        backup = service.create("daily")

        assert service.verify(backup.backup_id) == backup
        assert (
            next(item for item in backup.members if item.path == "quant.sqlite3").size
            >= source_size
        )
    finally:
        database.engine.dispose()


def test_list_keeps_integrity_verified_backups_after_schema_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, service = _runtime(tmp_path / "runtime")
    try:
        backup = service.create("daily")
        monkeypatch.setattr(runtime_backup_module, "CURRENT_SCHEMA_REVISION", "future_revision")

        assert service.list() == (backup,)
        assert service.verify(backup.backup_id) == backup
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
        snapshot_writer_lock = service.runtime_root / "snapshots" / ".live-refresh-writer.lock"
        snapshot_writer_lock.write_bytes(b"")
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
        assert "snapshots/.live-refresh-writer.lock" not in paths
        assert not any(path.startswith("quant-research/execution-locks/") for path in paths)
        assert "factor-research/research/factor-evaluations/.publication.lock" not in paths

        (service.runtime_root / "snapshots" / ".env").write_text("unsafe", encoding="utf-8")
        with pytest.raises(ValueError, match="runtime backup source is unsafe"):
            service.create("daily")
    finally:
        database.engine.dispose()


def test_backup_omits_finder_metadata_and_unpublished_contexts_without_deleting_them(tmp_path):
    database, service = _runtime(tmp_path / "runtime")
    finder = service.runtime_root / "snapshots" / ".DS_Store"
    finder.write_bytes(b"finder metadata" * 10_000)
    staging = service.runtime_root / "quant-research" / ".research-context-staging"
    staging.mkdir(parents=True)
    (staging / ".run.owner.json").write_text("{}", encoding="utf-8")
    try:
        backup = service.create("daily")
        assert all(".DS_Store" not in member.path for member in backup.members)
        assert all(".research-context-staging" not in member.path for member in backup.members)
        assert finder.is_file() and (staging / ".run.owner.json").is_file()
        assert service.verify(backup.backup_id) == backup
    finally:
        database.engine.dispose()


def test_ignored_finder_metadata_still_rejects_a_symlink(tmp_path):
    database, service = _runtime(tmp_path / "runtime")
    (service.runtime_root / "snapshots" / ".DS_Store").symlink_to(
        service.runtime_root / "quant.sqlite3"
    )
    try:
        with pytest.raises(ValueError, match="source is unsafe"):
            service.create("daily")
    finally:
        database.engine.dispose()


def test_preflight_accepts_a_database_above_old_16_gib_limit_without_copying_it(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    monkeypatch.setattr(
        runtime_backup_module.shutil, "disk_usage", lambda _: SimpleNamespace(free=64 * 1024**3)
    )
    database, service = _runtime(tmp_path / "runtime")
    try:
        # Sparse metadata-only fixture: do not copy or read seventeen GiB.
        path = service.runtime_root / "quant.sqlite3"
        with path.open("r+b") as handle:
            handle.truncate(17 * 1024**3)
        assert service.preflight().required_bytes >= 17 * 1024**3
    finally:
        database.engine.dispose()


def test_low_disk_space_fails_before_database_copy(tmp_path, monkeypatch):
    from collections import namedtuple

    database, service = _runtime(tmp_path / "runtime")
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(runtime_backup_module.shutil, "disk_usage", lambda _: usage(1000, 999, 1))
    copied = []
    monkeypatch.setattr(service, "_backup_database", lambda path: copied.append(path))
    try:
        with pytest.raises(ValueError, match="free space is insufficient"):
            service.create("daily")
        assert copied == []
        assert list(service.backup_root.iterdir()) == []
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
