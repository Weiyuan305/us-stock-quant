from __future__ import annotations

from datetime import UTC, date, datetime
from functools import cached_property

import exchange_calendars as xcals
import pandas as pd


class TradingCalendar:
    """Small date-only boundary around the XNYS exchange calendar."""

    @cached_property
    def _calendar(self):  # type: ignore[no-untyped-def]
        return xcals.get_calendar("XNYS")

    @property
    def evidence_version(self) -> str:
        return f"exchange_calendars-{xcals.__version__}"

    @staticmethod
    def _timestamp(value: date) -> pd.Timestamp:
        return pd.Timestamp(value.isoformat())

    def previous_session(self, session: date) -> date:
        return self._calendar.previous_session(self._timestamp(session)).date()

    def next_session(self, session: date) -> date:
        return self._calendar.next_session(self._timestamp(session)).date()

    def session_on_or_after(self, value: date) -> date:
        return self._calendar.date_to_session(self._timestamp(value), direction="next").date()

    def future_sessions(self, session: date, count: int) -> tuple[date, ...]:
        if count <= 0:
            raise ValueError("session count must be positive")
        result: list[date] = []
        candidate = session
        for _ in range(count):
            candidate = self.next_session(candidate)
            result.append(candidate)
        return tuple(result)

    def is_session(self, session: date) -> bool:
        return bool(self._calendar.is_session(self._timestamp(session)))

    def session_close(self, session: date) -> datetime:
        if not self.is_session(session):
            raise ValueError("session must be an XNYS session")
        return self._calendar.session_close(self._timestamp(session)).to_pydatetime()

    def session_open(self, session: date) -> datetime:
        if not self.is_session(session):
            raise ValueError("session must be an XNYS session")
        return self._calendar.session_open(self._timestamp(session)).to_pydatetime()

    def session_distance(self, older: date, newer: date) -> int:
        if older > newer:
            raise ValueError("older session must not be after newer session")
        sessions = self._calendar.sessions_in_range(self._timestamp(older), self._timestamp(newer))
        return max(0, len(sessions) - 1)

    def sessions_in_range(self, start: date, end: date) -> tuple[date, ...]:
        if type(start) is not date or type(end) is not date or start > end:
            raise ValueError("session range is invalid")
        sessions = self._calendar.sessions_in_range(self._timestamp(start), self._timestamp(end))
        return tuple(session.date() for session in sessions)

    def latest_completed_session(self, now_utc: datetime) -> date:
        if now_utc.tzinfo is None:
            raise ValueError("now_utc must be timezone-aware")
        now = pd.Timestamp(now_utc.astimezone(UTC))
        candidate = self._calendar.date_to_session(now.date(), direction="previous")
        if self._calendar.session_close(candidate) <= now:
            return candidate.date()
        return self._calendar.previous_session(candidate).date()
