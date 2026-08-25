from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from us_stock_quant.domain.operations import OperationFailure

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

    def __post_init__(self) -> None:
        if type(self.code) is not str or self.code not in _SUMMARIES:
            raise ValueError("notification code is invalid") from None


class MacOSNotificationService:
    def __init__(
        self,
        *,
        runner: Callable[..., object] = subprocess.run,
    ) -> None:
        self._runner = runner

    def notify(self, notification: OperationNotification) -> str | None:
        if not isinstance(notification, OperationNotification):
            raise ValueError("notification code is invalid") from None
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


__all__ = ["MacOSNotificationService", "OperationNotification"]
