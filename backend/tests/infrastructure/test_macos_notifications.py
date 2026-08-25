from __future__ import annotations

import subprocess

import pytest

from us_stock_quant.infrastructure.macos_notifications import (
    MacOSNotificationService,
    OperationNotification,
)


def test_only_fixed_safe_notifications_reach_argument_vector_runner() -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def runner(arguments: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        calls.append((arguments, options))
        return subprocess.CompletedProcess(arguments, 0, "", "")

    notifier = MacOSNotificationService(runner=runner)
    assert notifier.notify(OperationNotification("refresh_succeeded")) is None
    assert notifier.notify(OperationNotification("sip_unavailable")) is None
    assert notifier.notify(OperationNotification("backup_failed")) is None

    assert [call[0][-2:] for call in calls] == [
        ["Northstar", "Northstar 今日刷新成功"],
        ["Northstar", "SIP 权限不可用"],
        ["Northstar", "备份校验失败"],
    ]
    assert all(call[0][0] == "/usr/bin/osascript" for call in calls)
    assert all(call[1]["shell"] is False for call in calls)


@pytest.mark.parametrize(
    "value",
    ["AAPL", "api_key=secret", "portfolio 100000", "refresh_succeeded\nsecret"],
)
def test_arbitrary_notification_text_is_rejected_before_runner(value: str) -> None:
    calls: list[object] = []
    notifier = MacOSNotificationService(runner=lambda *args, **kwargs: calls.append((args, kwargs)))

    with pytest.raises(ValueError, match="notification code is invalid"):
        notifier.notify(OperationNotification(value))  # type: ignore[arg-type]

    assert calls == []


def test_notifier_failure_is_fixed_safe_and_never_raises() -> None:
    def failing(*_args: object, **_kwargs: object) -> object:
        raise OSError("api_key=secret")

    notifier = MacOSNotificationService(runner=failing)
    assert notifier.notify(OperationNotification("backup_failed")) == "notification_failed"
