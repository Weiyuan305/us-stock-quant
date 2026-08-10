from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode


def test_brief_candidates_are_point_in_time_and_read_only(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    try:
        container.data.ensure_demo()
        container.screenings.create(DataMode.DEMO)
        container.news.refresh(mode=DataMode.DEMO, providers=("demo",))

        before = container.news.brief_candidates(
            DataMode.DEMO,
            as_of=datetime(2026, 8, 9, tzinfo=UTC),
            limit=20,
        )
        after = container.news.brief_candidates(
            DataMode.DEMO,
            as_of=datetime(2026, 8, 11, tzinfo=UTC),
            limit=20,
        )

        assert before == ()
        assert all(item.first_seen_at <= datetime(2026, 8, 11, tzinfo=UTC) for item in after)
        assert after
    finally:
        container.close()


def test_news_status_does_not_probe_providers(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    try:
        provider = container.news.registry.get("gdelt")
        assert provider is not None

        def forbidden_probe() -> object:
            raise AssertionError("status must not probe")

        provider.probe = forbidden_probe  # type: ignore[method-assign]
        status = container.news.status(DataMode.DEMO)
        assert len(status["sources"]) == 9
    finally:
        container.close()


def test_news_status_does_not_fabricate_upcoming_earnings_without_evidence(
    tmp_path: Path,
) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    try:
        status = container.news.status(DataMode.DEMO)

        assert status["upcoming_earnings"] == {
            "state": "unavailable",
            "count": 0,
            "items": [],
        }
        assert status["event_count"] == 0
    finally:
        container.close()


def test_closed_fixed_slot_persists_atomic_skip_without_cursor_change(tmp_path: Path) -> None:
    container = Container.for_demo(tmp_path, inline_runs=True)
    try:
        container.news.clock = lambda: datetime(2026, 8, 8, 12, tzinfo=UTC)
        result = container.news.refresh_fixed_slot(
            mode=DataMode.DEMO,
            slot="06:00",
            providers=("demo",),
        )

        assert result.status.value == "skipped"
        assert container.news_repository.get_cursor("demo", "market") is None
        runs = container.news.runs(mode=DataMode.DEMO)["items"]
        assert runs[0]["id"] == result.run_id
        assert runs[0]["status"] == "skipped"
    finally:
        container.close()
