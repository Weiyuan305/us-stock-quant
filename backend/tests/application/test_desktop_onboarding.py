from datetime import UTC, datetime
from types import SimpleNamespace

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


def test_optional_original_filing_permission_does_not_block_desktop_onboarding() -> None:
    optional = SimpleNamespace(
        id="sec_edgar/original_filing",
        provider="sec_edgar",
        dataset="original_filing",
        permissions=("historical_backtest", "raw_storage"),
        required=False,
    )
    authority = SimpleNamespace(
        status=lambda: ({"requirement_id": optional.id, "document_checksum": None},),
        requirements=lambda: (optional,),
    )
    usage = SimpleNamespace(
        resolve=lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("optional authority resolved")
        )
    )
    service = DesktopOnboardingService(
        SimpleNamespace(),
        SimpleNamespace(),
        authority,
        usage,
        None,
        clock=lambda: datetime(2026, 10, 8, tzinfo=UTC),
    )

    assert service._terms_ready(datetime(2026, 10, 8, tzinfo=UTC)) == (True, [])
