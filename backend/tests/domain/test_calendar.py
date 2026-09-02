from datetime import UTC, date, datetime

from us_stock_quant.domain.calendar import TradingCalendar


def test_nyse_calendar_navigates_sessions_and_ignores_weekends() -> None:
    calendar = TradingCalendar()

    assert calendar.previous_session(date(2026, 8, 3)) == date(2026, 7, 31)
    assert calendar.next_session(date(2026, 7, 31)) == date(2026, 8, 3)
    assert calendar.session_distance(date(2026, 7, 30), date(2026, 8, 5)) == 4


def test_session_on_or_after_accepts_holidays_without_treating_them_as_sessions() -> None:
    calendar = TradingCalendar()

    assert calendar.session_on_or_after(date(2021, 1, 1)) == date(2021, 1, 4)
    assert calendar.session_on_or_after(date(2021, 1, 4)) == date(2021, 1, 4)


def test_session_open_is_timezone_aware_and_rejects_non_sessions() -> None:
    calendar = TradingCalendar()

    assert calendar.session_open(date(2026, 7, 6)) == datetime(2026, 7, 6, 13, 30, tzinfo=UTC)
    try:
        calendar.session_open(date(2026, 7, 4))
    except ValueError as error:
        assert str(error) == "session must be an XNYS session"
    else:
        raise AssertionError("a holiday must not have a session open")


def test_latest_completed_session_respects_new_york_close() -> None:
    calendar = TradingCalendar()

    assert calendar.latest_completed_session(datetime(2026, 8, 6, 19, 30, tzinfo=UTC)) == date(
        2026, 8, 5
    )
    assert calendar.latest_completed_session(datetime(2026, 8, 6, 21, 30, tzinfo=UTC)) == date(
        2026, 8, 6
    )
