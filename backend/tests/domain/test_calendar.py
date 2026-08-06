from datetime import UTC, date, datetime

from us_stock_quant.domain.calendar import TradingCalendar


def test_nyse_calendar_navigates_sessions_and_ignores_weekends() -> None:
    calendar = TradingCalendar()

    assert calendar.previous_session(date(2026, 8, 3)) == date(2026, 7, 31)
    assert calendar.next_session(date(2026, 7, 31)) == date(2026, 8, 3)
    assert calendar.session_distance(date(2026, 7, 30), date(2026, 8, 5)) == 4


def test_latest_completed_session_respects_new_york_close() -> None:
    calendar = TradingCalendar()

    assert calendar.latest_completed_session(datetime(2026, 8, 6, 19, 30, tzinfo=UTC)) == date(
        2026, 8, 5
    )
    assert calendar.latest_completed_session(datetime(2026, 8, 6, 21, 30, tzinfo=UTC)) == date(
        2026, 8, 6
    )
