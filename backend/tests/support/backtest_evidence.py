from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime

import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import (
    BarEvidence,
    BenchmarkInput,
    CalendarEvidence,
    CorporateAction,
    CorporateActionEvidence,
    MembershipEvidence,
    PortfolioBacktestEvidenceBundle,
    SimulationBounds,
    _repository_evidence_bundle,
)


def session_close(session: date, calendar: TradingCalendar | None = None) -> datetime:
    exchange = calendar or TradingCalendar()
    value = exchange._calendar.session_close(pd.Timestamp(session))  # noqa: SLF001
    return value.to_pydatetime().astimezone(UTC)


class InMemoryPortfolioBacktestEvidenceRepository:
    """Explicit test repository; it has no production persistence authority."""

    def __init__(
        self,
        *,
        bars: pd.DataFrame,
        membership: Mapping[date, set[str]],
        benchmarks: Mapping[str, pd.Series],
        corporate_actions: tuple[CorporateAction, ...] = (),
        corporate_action_status: str = "complete",
        calendar: TradingCalendar | None = None,
        context_snapshot_id: str = "in-memory-context",
        mode: str = "test",
    ) -> None:
        self.bars = bars.copy(deep=True)
        self.membership = {session: set(members) for session, members in membership.items()}
        self.benchmarks = {name: series.copy(deep=True) for name, series in benchmarks.items()}
        self.corporate_actions = corporate_actions
        self.corporate_action_status = corporate_action_status
        self.calendar = calendar or TradingCalendar()
        self.context_snapshot_id = context_snapshot_id
        self.mode = mode

    def load(self) -> PortfolioBacktestEvidenceBundle:
        frame = self.bars.copy(deep=True)
        if "high" not in frame:
            try:
                frame["high"] = frame[["open", "close"]].max(axis=1)
            except TypeError:
                frame["high"] = frame["close"]
        if "low" not in frame:
            try:
                frame["low"] = frame[["open", "close"]].min(axis=1)
            except TypeError:
                frame["low"] = frame["close"]
        if "adjusted_close" not in frame:
            frame["adjusted_close"] = frame["close"]
        if "vwap" in frame:
            if "vwap_provider" not in frame:
                frame["vwap_provider"] = "polygon-sip-vwap"
            if "vwap_available_at" not in frame:
                frame["vwap_available_at"] = frame["session"].map(
                    lambda session: session_close(session, self.calendar)
                )
        symbols = tuple(sorted(str(item) for item in frame["ticker"].unique()))
        first_bar = min(frame["session"])
        last_bar = max(frame["session"])
        action_checksum = canonical_checksum(
            {
                "repository": "in-memory-corporate-actions",
                "actions": [item.to_json() for item in self.corporate_actions],
            }
        )
        action_kwargs = {
            "source": "in-memory-corporate-actions",
            "source_checksum": action_checksum,
            "symbols": symbols,
            "start_session": first_bar,
            "end_session": last_bar,
        }
        actions = (
            CorporateActionEvidence.complete(
                actions=self.corporate_actions,
                **action_kwargs,
            )
            if self.corporate_action_status == "complete"
            else CorporateActionEvidence.unavailable(
                reason="source_does_not_publish_point_in_time_actions",
                **action_kwargs,
            )
        )
        snapshot_checksum = canonical_checksum({"repository": "in-memory-bars", "rows": len(frame)})
        bars = BarEvidence.from_snapshot(
            frame,
            provider="in-memory-market-data",
            snapshot_id="in-memory-snapshot",
            snapshot_checksum=snapshot_checksum,
            corporate_actions=actions,
        )
        membership_checksum = canonical_checksum(
            {
                session.isoformat(): sorted(members)
                for session, members in sorted(self.membership.items())
            }
        )
        membership = MembershipEvidence.from_snapshot(
            self.membership,
            available_at={
                session: session_close(session, self.calendar) for session in self.membership
            },
            source="in-memory-membership",
            source_checksum=membership_checksum,
        )
        benchmark_inputs = {
            name: BenchmarkInput.levels(
                series,
                available_at={
                    session: session_close(session, self.calendar) for session in series.index
                },
                source=f"in-memory-{name.lower()}",
                source_checksum=canonical_checksum(
                    {
                        "name": name,
                        "sessions": [session.isoformat() for session in series.index],
                        "values": [
                            None if pd.isna(value) else float(value) for value in series.tolist()
                        ],
                    }
                ),
                price_basis=("strategy_nav" if name == "formal_strategy" else "adjusted_close"),
            )
            for name, series in self.benchmarks.items()
        }
        return self.from_components(
            bars=bars,
            membership=membership,
            benchmarks=benchmark_inputs,
            calendar=self.calendar,
            context_snapshot_id=self.context_snapshot_id,
            mode=self.mode,
        )

    @staticmethod
    def from_components(
        *,
        bars: BarEvidence,
        membership: MembershipEvidence,
        benchmarks: Mapping[str, BenchmarkInput],
        calendar: TradingCalendar | None = None,
        context_snapshot_id: str = "in-memory-context",
        mode: str = "test",
    ) -> PortfolioBacktestEvidenceBundle:
        exchange = calendar or TradingCalendar()
        bar_frame = bars.to_frame()
        component_sessions = [
            *bar_frame["session"].tolist(),
            *(record.session for record in membership.records),
            *(
                level.session
                for benchmark in benchmarks.values()
                for level in benchmark.levels_data
            ),
        ]
        last = max(component_sessions)
        calendar_evidence = CalendarEvidence.from_calendar(
            exchange,
            SimulationBounds(min(component_sessions), exchange.next_session(last)),
        )
        context_checksum = canonical_checksum(
            {
                "repository": "in-memory-backtest-evidence",
                "bars": bars.to_json(),
                "membership": membership.to_json(),
                "benchmarks": {name: value.to_json() for name, value in sorted(benchmarks.items())},
                "calendar": calendar_evidence.to_json(),
            }
        )
        return _repository_evidence_bundle(
            context_snapshot_id=context_snapshot_id,
            context_checksum=context_checksum,
            mode=mode,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            calendar=calendar_evidence,
        )
