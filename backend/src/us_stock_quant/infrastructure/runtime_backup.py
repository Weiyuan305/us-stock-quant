from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from uuid import uuid4

from sqlalchemy import select

from us_stock_quant.domain.operations import BackupManifest, BackupMember
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import RuntimeBackupORM
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION

_ALLOWED_ROOTS = (
    "snapshots",
    "quant-research",
    "factor-research",
    "market-evidence",
    "capital-reference",
    "tradingagents",
)
_IGNORED_RUNTIME_DIRECTORIES = {
    "quant-research/execution-locks",
    "quant-research/.research-context-staging",
}
_IGNORED_RUNTIME_FILES = {
    "snapshots/.live-refresh.lock",
    "snapshots/.live-refresh-writer.lock",
    "factor-research/research/factor-evaluations/.publication.lock",
}
_RETENTION = {"daily": 14, "weekly": 8, "monthly": 12}
_MAX_MEMBER_BYTES = 2 * 1024 * 1024 * 1024
_MAX_DATABASE_BYTES = 32 * 1024 * 1024 * 1024
_MAX_TOTAL_BYTES = 64 * 1024 * 1024 * 1024
_MAX_MEMBERS = 250_000
_MAX_MANIFEST_BYTES = 32 * 1024 * 1024


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _aware(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("backup clock must be timezone-aware")
    return value.astimezone(UTC)


def _require_directory(path: Path, message: str) -> os.stat_result:
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ValueError(message) from None
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise ValueError(message)
    return metadata


def _require_regular(path: Path, maximum: int, message: str) -> os.stat_result:
    try:
        metadata = os.lstat(path)
    except OSError:
        raise ValueError(message) from None
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or metadata.st_size > maximum:
        raise ValueError(message)
    return metadata


def _fsync_directory(path: Path) -> None:
    _require_directory(path, "backup directory is unsafe")
    descriptor = os.open(
        path,
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
    )
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_exclusive(path: Path, payload: bytes) -> None:
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        written = 0
        while written < len(payload):
            written += os.write(descriptor, payload[written:])
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_regular(path: Path, maximum: int, message: str) -> bytes:
    expected = _require_regular(path, maximum, message)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        observed = os.fstat(descriptor)
        if (
            observed.st_dev != expected.st_dev
            or observed.st_ino != expected.st_ino
            or observed.st_nlink != 1
        ):
            raise ValueError(message)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(1024 * 1024, maximum + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > maximum:
                raise ValueError(message)
    finally:
        os.close(descriptor)
    payload = b"".join(chunks)
    if len(payload) != expected.st_size:
        raise ValueError(message)
    return payload


def _hash_regular(path: Path, maximum: int, message: str) -> tuple[int, str]:
    expected = _require_regular(path, maximum, message)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    digest = hashlib.sha256()
    total = 0
    try:
        observed = os.fstat(descriptor)
        if (
            observed.st_dev != expected.st_dev
            or observed.st_ino != expected.st_ino
            or observed.st_nlink != 1
        ):
            raise ValueError(message)
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            if total > maximum:
                raise ValueError(message)
    finally:
        os.close(descriptor)
    if total != expected.st_size:
        raise ValueError(message)
    return total, digest.hexdigest()


def _copy_regular(
    source: Path, target: Path, message: str, *, maximum: int | None = None
) -> tuple[int, str]:
    limit = _MAX_MEMBER_BYTES if maximum is None else maximum
    expected = _require_regular(source, limit, message)
    source_descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    target_descriptor = os.open(
        target,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    digest = hashlib.sha256()
    total = 0
    try:
        observed = os.fstat(source_descriptor)
        if (
            observed.st_dev != expected.st_dev
            or observed.st_ino != expected.st_ino
            or observed.st_nlink != 1
        ):
            raise ValueError(message)
        while True:
            chunk = os.read(source_descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            written = 0
            while written < len(chunk):
                written += os.write(target_descriptor, chunk[written:])
        if total != expected.st_size:
            raise ValueError(message)
        os.fsync(target_descriptor)
    finally:
        os.close(source_descriptor)
        os.close(target_descriptor)
    return total, digest.hexdigest()


def _remove_tree(path: Path) -> None:
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise ValueError("backup cleanup target is unsafe")
    for entry in os.scandir(path):
        child = Path(entry.path)
        child_metadata = os.lstat(child)
        if stat.S_ISDIR(child_metadata.st_mode) and not stat.S_ISLNK(child_metadata.st_mode):
            _remove_tree(child)
        else:
            os.unlink(child)
    os.rmdir(path)


def _manifest_value(manifest: BackupManifest) -> dict[str, object]:
    return {
        "schema_version": 1,
        "backup_id": manifest.backup_id,
        "kind": manifest.kind,
        "created_at": manifest.created_at.isoformat(),
        "schema_revision": manifest.schema_revision,
        "members": [
            {"path": item.path, "size": item.size, "sha256": item.sha256}
            for item in manifest.members
        ],
        "checksum": manifest.checksum,
    }


@dataclass(frozen=True, slots=True)
class RestoreResult:
    path: Path
    database_integrity: str
    foreign_keys: str
    schema_revision: str


@dataclass(frozen=True, slots=True)
class LatestBackupStatus:
    manifest: BackupManifest
    verified_at: datetime | None


@dataclass(frozen=True, slots=True)
class BackupPreflight:
    files: tuple[tuple[Path, PurePosixPath], ...]
    required_bytes: int
    free_bytes: int


class RuntimeBackupService:
    def __init__(
        self,
        runtime_root: Path,
        *,
        database: Database,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        if not isinstance(runtime_root, Path) or not isinstance(database, Database):
            raise ValueError("runtime backup configuration is invalid")
        self.runtime_root = runtime_root.absolute()
        _require_directory(self.runtime_root, "runtime backup root is unsafe")
        self.database = database
        self.clock = clock
        self.backup_root = self.runtime_root / "backups"
        if not self.backup_root.exists():
            os.mkdir(self.backup_root, 0o700)
            _fsync_directory(self.runtime_root)
        _require_directory(self.backup_root, "backup root is unsafe")
        self._last_created_at: datetime | None = None

    def _created_at(self) -> datetime:
        observed = _aware(self.clock())
        if self._last_created_at is not None and observed <= self._last_created_at:
            observed = self._last_created_at + timedelta(microseconds=1)
        self._last_created_at = observed
        return observed

    def _source_files(self) -> tuple[tuple[Path, PurePosixPath], ...]:
        files: list[tuple[Path, PurePosixPath]] = []
        total = 0
        for root_name in _ALLOWED_ROOTS:
            root = self.runtime_root / root_name
            if not root.exists() and not root.is_symlink():
                continue
            _require_directory(root, "runtime backup source is unsafe")
            for current, directories, names in os.walk(root, topdown=True, followlinks=False):
                current_path = Path(current)
                _require_directory(current_path, "runtime backup source is unsafe")
                for directory in directories:
                    _require_directory(current_path / directory, "runtime backup source is unsafe")
                directories[:] = [
                    directory
                    for directory in directories
                    if (current_path / directory).relative_to(self.runtime_root).as_posix()
                    not in _IGNORED_RUNTIME_DIRECTORIES
                ]
                retained_names: list[str] = []
                for name in names:
                    relative_name = (current_path / name).relative_to(self.runtime_root).as_posix()
                    if name == ".DS_Store":
                        # Finder metadata is not research evidence; validate its
                        # type before omitting it, never follow a disguised link.
                        _require_regular(
                            current_path / name,
                            _MAX_MEMBER_BYTES,
                            "runtime backup source is unsafe",
                        )
                    elif relative_name in _IGNORED_RUNTIME_FILES:
                        _require_regular(
                            current_path / name,
                            4096,
                            "runtime backup source is unsafe",
                        )
                    else:
                        retained_names.append(name)
                if any(name.startswith(".") for name in (*directories, *retained_names)):
                    raise ValueError("runtime backup source is unsafe")
                for name in retained_names:
                    source = current_path / name
                    metadata = _require_regular(
                        source, _MAX_MEMBER_BYTES, "runtime backup source is unsafe"
                    )
                    total += metadata.st_size
                    relative = PurePosixPath(source.relative_to(self.runtime_root).as_posix())
                    files.append((source, relative))
        if len(files) + 1 > _MAX_MEMBERS or total > _MAX_TOTAL_BYTES:
            raise ValueError("runtime backup source exceeds fixed bounds")
        return tuple(sorted(files, key=lambda item: item[1].as_posix()))

    def preflight(self) -> BackupPreflight:
        database = _require_regular(
            self.runtime_root / "quant.sqlite3",
            _MAX_DATABASE_BYTES,
            "runtime backup database exceeds capacity or is unsafe",
        )
        files = self._source_files()
        required = database.st_size + sum(
            _require_regular(path, _MAX_MEMBER_BYTES, "runtime backup source is unsafe").st_size
            for path, _relative in files
        )
        if required > _MAX_TOTAL_BYTES:
            raise ValueError("runtime backup source exceeds fixed bounds")
        free = shutil.disk_usage(self.backup_root).free
        # Leave headroom for the online database snapshot and concurrent writes.
        margin = max(512 * 1024 * 1024, required // 20)
        if free < required + margin:
            raise ValueError("runtime backup free space is insufficient")
        return BackupPreflight(files, required, free)

    def _backup_database(self, target: Path) -> BackupMember:
        source_path = self.runtime_root / "quant.sqlite3"
        _require_regular(source_path, _MAX_DATABASE_BYTES, "runtime backup source is unsafe")
        source = sqlite3.connect(source_path)
        destination = sqlite3.connect(target)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        size, checksum = _hash_regular(
            target, _MAX_DATABASE_BYTES, "backup integrity validation failed"
        )
        return BackupMember(path="quant.sqlite3", size=size, sha256=checksum)

    def create(self, kind: str) -> BackupManifest:
        if kind not in _RETENTION:
            raise ValueError("backup kind is invalid")
        plan = self.preflight()
        created_at = self._created_at()
        backup_id = hashlib.sha256(
            f"{kind}:{created_at.isoformat()}:{uuid4().hex}".encode()
        ).hexdigest()
        staging = self.backup_root / f".{backup_id}.staging"
        destination = self.backup_root / backup_id
        os.mkdir(staging, 0o700)
        try:
            members = [self._backup_database(staging / "quant.sqlite3")]
            for source, relative in plan.files:
                target = staging.joinpath(*relative.parts)
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                size, checksum = _copy_regular(source, target, "runtime backup source is unsafe")
                members.append(BackupMember(path=relative.as_posix(), size=size, sha256=checksum))
            if sum(item.size for item in members) > _MAX_TOTAL_BYTES:
                raise ValueError("runtime backup source exceeds fixed bounds")
            manifest = BackupManifest.create(
                backup_id=backup_id,
                kind=kind,
                created_at=created_at,
                members=tuple(members),
                schema_revision=CURRENT_SCHEMA_REVISION,
            )
            _write_exclusive(staging / "manifest.json", _canonical(_manifest_value(manifest)))
            self._fsync_tree(staging)
            os.replace(staging, destination)
            _fsync_directory(self.backup_root)
            self._verify_directory(manifest)
            verified_at = max(_aware(self.clock()), manifest.created_at)
            with self.database.session_factory.begin() as session:
                session.add(
                    RuntimeBackupORM(
                        id=manifest.backup_id,
                        kind=manifest.kind,
                        relative_path=f"backups/{manifest.backup_id}",
                        manifest_json=_manifest_value(manifest),
                        manifest_checksum=manifest.checksum,
                        schema_revision=manifest.schema_revision,
                        created_at=manifest.created_at,
                        verified_at=verified_at,
                    )
                )
            return manifest
        finally:
            if staging.exists():
                _remove_tree(staging)

    @staticmethod
    def _fsync_tree(root: Path) -> None:
        directories: list[Path] = []
        for current, child_directories, _files in os.walk(root, topdown=True, followlinks=False):
            current_path = Path(current)
            directories.append(current_path)
            for directory in child_directories:
                _require_directory(current_path / directory, "backup directory is unsafe")
        for directory in reversed(directories):
            _fsync_directory(directory)

    def _load_manifest(self, backup_id: str) -> BackupManifest:
        if (
            type(backup_id) is not str
            or len(backup_id) != 64
            or any(character not in "0123456789abcdef" for character in backup_id)
        ):
            raise ValueError("backup identity is invalid")
        root = self.backup_root / backup_id
        _require_directory(root, "backup integrity validation failed")
        raw = _read_regular(
            root / "manifest.json", _MAX_MANIFEST_BYTES, "backup integrity validation failed"
        )
        try:
            value = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("backup integrity validation failed") from None
        if (
            raw != _canonical(value)
            or not isinstance(value, dict)
            or set(value)
            != {
                "schema_version",
                "backup_id",
                "kind",
                "created_at",
                "schema_revision",
                "members",
                "checksum",
            }
        ):
            raise ValueError("backup integrity validation failed")
        if value["schema_version"] != 1 or value["backup_id"] != backup_id:
            raise ValueError("backup integrity validation failed")
        try:
            created_at = datetime.fromisoformat(value["created_at"])
            members = tuple(BackupMember(**item) for item in value["members"])
            manifest = BackupManifest.create(
                backup_id=backup_id,
                kind=value["kind"],
                created_at=created_at,
                members=members,
                schema_revision=value["schema_revision"],
            )
        except (TypeError, ValueError, KeyError):
            raise ValueError("backup integrity validation failed") from None
        if manifest.checksum != value["checksum"]:
            raise ValueError("backup integrity validation failed")
        return manifest

    def _verify_directory(self, manifest: BackupManifest) -> None:
        root = self.backup_root / manifest.backup_id
        expected = {item.path for item in manifest.members} | {"manifest.json"}
        observed: set[str] = set()
        total = 0
        for current, directories, names in os.walk(root, topdown=True, followlinks=False):
            current_path = Path(current)
            _require_directory(current_path, "backup integrity validation failed")
            for directory in directories:
                _require_directory(current_path / directory, "backup integrity validation failed")
            for name in names:
                path = current_path / name
                relative = path.relative_to(root).as_posix()
                observed.add(relative)
                maximum = (
                    _MAX_MANIFEST_BYTES
                    if relative == "manifest.json"
                    else _MAX_DATABASE_BYTES
                    if relative == "quant.sqlite3"
                    else _MAX_MEMBER_BYTES
                )
                metadata = _require_regular(path, maximum, "backup integrity validation failed")
                total += metadata.st_size
        if observed != expected or total > _MAX_TOTAL_BYTES + _MAX_MANIFEST_BYTES:
            raise ValueError("backup integrity validation failed")
        for member in manifest.members:
            size, checksum = _hash_regular(
                root.joinpath(*PurePosixPath(member.path).parts),
                _MAX_DATABASE_BYTES if member.path == "quant.sqlite3" else _MAX_MEMBER_BYTES,
                "backup integrity validation failed",
            )
            if size != member.size or checksum != member.sha256:
                raise ValueError("backup integrity validation failed")

    def verify(self, backup_id: str) -> BackupManifest:
        manifest = self._load_manifest(backup_id)
        self._verify_directory(manifest)
        with self.database.session_factory() as session:
            row = session.get(RuntimeBackupORM, backup_id)
            if (
                row is None
                or row.manifest_checksum != manifest.checksum
                or row.manifest_json != _manifest_value(manifest)
                or row.relative_path != f"backups/{backup_id}"
                or row.schema_revision != manifest.schema_revision
            ):
                raise ValueError("backup integrity validation failed")
        return manifest

    def restore(self, backup_id: str, target: Path) -> RestoreResult:
        if not isinstance(target, Path):
            raise ValueError("restore target is invalid")
        target = target.absolute()
        if target.exists() or target.is_symlink():
            raise ValueError("restore target must be new")
        parent = target.parent
        _require_directory(parent, "restore parent is unsafe")
        manifest = self.verify(backup_id)
        staging = parent / f".{target.name}.restore-{uuid4().hex}"
        os.mkdir(staging, 0o700)
        try:
            source_root = self.backup_root / backup_id
            for member in manifest.members:
                relative = PurePosixPath(member.path)
                source = source_root.joinpath(*relative.parts)
                destination = staging.joinpath(*relative.parts)
                destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                size, checksum = _copy_regular(
                    source,
                    destination,
                    "backup integrity validation failed",
                    maximum=(
                        _MAX_DATABASE_BYTES if member.path == "quant.sqlite3" else _MAX_MEMBER_BYTES
                    ),
                )
                if size != member.size or checksum != member.sha256:
                    raise ValueError("backup integrity validation failed")
            self._fsync_tree(staging)
            restored_database = Database.from_path(staging / "quant.sqlite3")
            try:
                restored_database.initialize()
                with restored_database.engine.connect() as connection:
                    integrity = connection.exec_driver_sql("PRAGMA integrity_check").scalar_one()
                    foreign_keys = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
                if integrity != "ok" or foreign_keys:
                    raise ValueError("restored database integrity validation failed")
            finally:
                restored_database.engine.dispose()
            os.replace(staging, target)
            _fsync_directory(parent)
            return RestoreResult(target, "ok", "ok", CURRENT_SCHEMA_REVISION)
        finally:
            if staging.exists():
                _remove_tree(staging)

    def list(self, kind: str | None = None) -> tuple[BackupManifest, ...]:
        if kind is not None and kind not in _RETENTION:
            raise ValueError("backup kind is invalid")
        with self.database.session_factory() as session:
            statement = select(RuntimeBackupORM)
            if kind is not None:
                statement = statement.where(RuntimeBackupORM.kind == kind)
            rows = tuple(session.scalars(statement.order_by(RuntimeBackupORM.created_at)))
        result: list[BackupManifest] = []
        for row in rows:
            path = self.backup_root / row.id
            if not path.exists() and not path.is_symlink():
                continue
            result.append(self.verify(row.id))
        return tuple(result)

    def latest_status(self, kind: str | None = None) -> LatestBackupStatus | None:
        if kind is not None and kind not in _RETENTION:
            raise ValueError("backup kind is invalid")
        with self.database.session_factory() as session:
            statement = select(RuntimeBackupORM)
            if kind is not None:
                statement = statement.where(RuntimeBackupORM.kind == kind)
            row = session.scalar(
                statement.order_by(
                    RuntimeBackupORM.created_at.desc(), RuntimeBackupORM.id.desc()
                ).limit(1)
            )
            if row is None:
                return None
            manifest = self._load_manifest(row.id)
            if (
                row.manifest_checksum != manifest.checksum
                or row.manifest_json != _manifest_value(manifest)
                or row.relative_path != f"backups/{manifest.backup_id}"
                or row.schema_revision != manifest.schema_revision
            ):
                raise ValueError("backup integrity validation failed")
            verified_at = row.verified_at
            if verified_at is not None:
                verified_at = (
                    verified_at.replace(tzinfo=UTC)
                    if verified_at.tzinfo is None or verified_at.utcoffset() is None
                    else verified_at.astimezone(UTC)
                )
            return LatestBackupStatus(manifest=manifest, verified_at=verified_at)

    def prune(self) -> tuple[str, ...]:
        removed: list[str] = []
        for kind, retained in _RETENTION.items():
            items = self.list(kind)
            for item in items[:-retained]:
                target = self.backup_root / item.backup_id
                _require_directory(target, "backup prune target is unsafe")
                self._verify_directory(item)
                _remove_tree(target)
                _fsync_directory(self.backup_root)
                removed.append(item.backup_id)
        return tuple(removed)


__all__ = ["BackupPreflight", "LatestBackupStatus", "RestoreResult", "RuntimeBackupService"]
