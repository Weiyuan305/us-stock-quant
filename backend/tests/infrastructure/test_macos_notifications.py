from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta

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


def test_same_failure_is_suppressed_across_new_process_instances(tmp_path):
    calls = []
    now = datetime(2026, 10, 20, 8, tzinfo=UTC)
    for minutes in [0, 15, 30]:
        notifier = MacOSNotificationService(
            state_directory=tmp_path / "notifications",
            clock=lambda minutes=minutes: now + timedelta(minutes=minutes),
            runner=lambda *a, **kw: calls.append((a, kw)),
        )
        assert notifier.notify(OperationNotification("backup_failed")) is None
    assert len(calls) == 1


def test_recovery_then_new_failure_notifies_but_same_success_session_does_not(tmp_path):
    calls = []
    now = datetime(2026, 10, 20, 8, tzinfo=UTC)
    notifier = MacOSNotificationService(
        state_directory=tmp_path / "notifications",
        clock=lambda: now,
        runner=lambda *a, **kw: calls.append((a, kw)),
    )
    for code in ["backup_failed", "refresh_succeeded", "refresh_succeeded", "backup_failed"]:
        notifier.notify(OperationNotification(code))
    assert len(calls) == 3


def test_ongoing_failure_reminder_is_bounded_to_once_per_day(tmp_path):
    calls = []
    now = datetime(2026, 10, 20, 8, tzinfo=UTC)
    for hours in [0, 1, 23, 24, 25]:
        MacOSNotificationService(
            state_directory=tmp_path / "notifications",
            clock=lambda hours=hours: now + timedelta(hours=hours),
            runner=lambda *a, **kw: calls.append((a, kw)),
        ).notify(OperationNotification("backup_failed"))
    assert len(calls) == 2


def test_unsafe_notification_state_does_not_fall_back_to_spam(tmp_path):
    calls = []
    target = tmp_path / "actual"
    target.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(target, target_is_directory=True)
    notifier = MacOSNotificationService(
        state_directory=alias,
        runner=lambda *a, **kw: calls.append((a, kw)),
    )
    assert notifier.notify(OperationNotification("backup_failed")) == "notification_failed"
    assert calls == []
