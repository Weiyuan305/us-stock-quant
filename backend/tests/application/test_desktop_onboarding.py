from datetime import UTC, datetime

from us_stock_quant.application.desktop_onboarding import DesktopOnboardingService
from us_stock_quant.domain.data_bootstrap import BootstrapProgress


def test_terminal_schema_isolation_counts_as_bootstrap_ready() -> None:
    isolated = BootstrapProgress.create(
        completed=61,
        total=63,
        next_retry_at=None,
        blocking_reasons=("schema_changed",),
    )
    pending = BootstrapProgress.create(
        completed=61,
        total=63,
        next_retry_at=datetime(2026, 9, 2, tzinfo=UTC),
        blocking_reasons=("rate_limited",),
    )

    assert DesktopOnboardingService._bootstrap_is_ready(isolated) is True
    assert DesktopOnboardingService._bootstrap_is_ready(pending) is False
