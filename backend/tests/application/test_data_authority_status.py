from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from us_stock_quant.application.services import DataAuthorityStatusService
from us_stock_quant.domain.data_bootstrap import BootstrapProgress
from us_stock_quant.domain.models import DataMode, DataState

NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)


class MissingData:
    def active_snapshot(self, mode: DataMode):  # type: ignore[no-untyped-def]
        assert mode is DataMode.LIVE
        raise KeyError("no active snapshot")


class MissingAuthority:
    def resolve(self, **_kwargs):  # type: ignore[no-untyped-def]
        raise LookupError("missing")


class Onboarding:
    def status(self):  # type: ignore[no-untyped-def]
        return (
            {
                "provider": "twelve_data_bars",
                "dataset": "us_equity_daily_bars",
                "document_checksum": None,
            },
        )


class Bootstrap:
    def progress(self, observed_at: datetime) -> BootstrapProgress:
        assert observed_at == NOW
        return BootstrapProgress.create(
            completed=0,
            total=3,
            next_retry_at=None,
            blocking_reasons=("bootstrap_in_progress",),
        )


def test_status_is_truthful_before_first_snapshot() -> None:
    service = DataAuthorityStatusService(
        SimpleNamespace(),
        MissingData(),  # type: ignore[arg-type]
        bootstrap_repository=Bootstrap(),  # type: ignore[arg-type]
        onboarding=Onboarding(),  # type: ignore[arg-type]
        usage_authority=MissingAuthority(),  # type: ignore[arg-type]
        clock=lambda: NOW,
    )

    status = service.status()

    assert status["state"] == "license_missing"
    assert status["active_snapshot_id"] is None
    assert status["progress"] == {
        "completed": 0,
        "total": 3,
        "next_retry_at": None,
    }
    assert status["blockers"] == [
        {
            "code": "license_missing",
            "provider": "twelve_data_bars",
            "dataset": "us_equity_daily_bars",
            "ticker": None,
        }
    ]


def test_status_keeps_last_qualified_snapshot_when_new_bootstrap_is_blocked(
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    snapshot = SimpleNamespace(
        id="live-qualified",
        state=DataState.FRESH,
        latest_session="2026-08-27",
    )

    class Data:
        def active_snapshot(self, mode: DataMode):  # type: ignore[no-untyped-def]
            assert mode is DataMode.LIVE
            return snapshot

        def manifest_for_snapshot(self, snapshot_id: str, mode: DataMode):  # type: ignore[no-untyped-def]
            assert snapshot_id == snapshot.id
            assert mode is DataMode.LIVE
            return {"created_at": (NOW - timedelta(hours=2)).isoformat(), "metadata": {}}

    class RateLimitedBootstrap:
        def progress(self, observed_at: datetime) -> BootstrapProgress:
            return BootstrapProgress.create(
                completed=1,
                total=2,
                next_retry_at=observed_at + timedelta(minutes=1),
                blocking_reasons=("rate_limited",),
            )

    service = DataAuthorityStatusService(
        SimpleNamespace(),
        Data(),  # type: ignore[arg-type]
        bootstrap_repository=RateLimitedBootstrap(),  # type: ignore[arg-type]
        clock=lambda: NOW,
    )
    monkeypatch.setattr(
        service,
        "for_snapshot",
        lambda _snapshot_id: (
            SimpleNamespace(
                purpose="live_decision",
                checksum="a" * 64,
                as_of=NOW - timedelta(hours=2),
                sources=(),
                exclusions=(),
            ),
            SimpleNamespace(
                purpose="historical_backtest",
                checksum="b" * 64,
                as_of=NOW - timedelta(hours=2),
                sources=(),
                exclusions=(),
            ),
        ),
    )

    status = service.status()

    assert status["state"] == "using_last_qualified"
    assert status["active_snapshot_id"] == "live-qualified"
    assert status["snapshot_age_seconds"] == 7200
    assert status["blockers"][0]["code"] == "rate_limited"
