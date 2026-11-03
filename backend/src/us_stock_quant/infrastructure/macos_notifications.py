from __future__ import annotations

import fcntl
import json
import os
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from us_stock_quant.domain.operations import OperationFailure
from us_stock_quant.infrastructure.sec_evidence_store import (
    _fsync_directory,
    _read,
    _secure_directory,
    _write,
)

NotificationCode = Literal["refresh_succeeded", "sip_unavailable", "backup_failed"]
_SUMMARIES: dict[str, str] = {
    "refresh_succeeded": "Northstar 今日刷新成功",
    "sip_unavailable": "SIP 权限不可用",
    "backup_failed": "备份校验失败",
}
_SCRIPT = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"


@dataclass(frozen=True, slots=True)
class OperationNotification:
    code: NotificationCode
    session: date | None = None

    def __post_init__(self) -> None:
        if type(self.code) is not str or self.code not in _SUMMARIES:
            raise ValueError("notification code is invalid") from None
        if self.session is not None and type(self.session) is not date:
            raise ValueError("notification session is invalid")


class MacOSNotificationService:
    def __init__(
        self,
        *,
        runner: Callable[..., object] = subprocess.run,
        state_directory: Path | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._runner = runner
        self.state_directory = state_directory
        self.clock = clock

    def notify(self, notification: OperationNotification) -> str | None:
        if not isinstance(notification, OperationNotification):
            raise ValueError("notification code is invalid") from None
        try:
            if self.state_directory is not None:
                return self._notify_once(notification)
            return self._deliver(notification)
        except Exception:
            # An unusable deduplication store must not fall back to flooding.
            return OperationFailure("notification_failed", True).code

    def _deliver(self, notification: OperationNotification) -> str | None:
        summary = _SUMMARIES[notification.code]
        try:
            result = self._runner(
                ["/usr/bin/osascript", "-e", _SCRIPT, "--", "Northstar", summary],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
                shell=False,
            )
        except BaseException:
            return OperationFailure("notification_failed", True).code
        if getattr(result, "returncode", 0) != 0:
            return OperationFailure("notification_failed", True).code
        return None

    def _notify_once(self, notification: OperationNotification) -> str | None:
        root = _secure_directory(self.state_directory)
        descriptor = os.open(
            root / "delivery.lock",
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        temporary = None
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError("notification lock is unsafe")
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            now = self.clock()
            if type(now) is not datetime or now.tzinfo is None or now.utcoffset() is None:
                raise ValueError("notification clock is invalid")
            now = now.astimezone(UTC)
            session = (notification.session or now.date()).isoformat()
            path = root / "last-attempt.json"
            if path.exists() or path.is_symlink():
                previous = json.loads(_read(path, 4096))
                if (
                    type(previous) is not dict
                    or set(previous) != {"version", "code", "session", "attempted_at"}
                    or type(previous["version"]) is not int
                    or previous["version"] != 1
                    or previous["code"] not in _SUMMARIES
                    or date.fromisoformat(previous["session"]).isoformat() != previous["session"]
                ):
                    raise ValueError("notification state is invalid")
                attempted = datetime.fromisoformat(previous["attempted_at"])
                if attempted.tzinfo is None or attempted.utcoffset() is None:
                    raise ValueError("notification timestamp is invalid")
                if previous["code"] == notification.code and (
                    previous["session"] == session
                    if notification.code == "refresh_succeeded"
                    else now - attempted < timedelta(days=1)
                ):
                    return None
            # Persist the attempt before invoking the OS. A crash or a stalled
            # osascript must not make the next scheduled process show it again.
            payload = json.dumps(
                {
                    "version": 1,
                    "code": notification.code,
                    "session": session,
                    "attempted_at": now.isoformat(),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
            temporary = root / f".attempt-{uuid4().hex}.json"
            _write(temporary, payload)
            os.replace(temporary, path)
            _fsync_directory(root)
            return self._deliver(notification)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)


__all__ = ["MacOSNotificationService", "OperationNotification"]
