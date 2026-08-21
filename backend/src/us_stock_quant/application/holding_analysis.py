from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import pandas as pd

from us_stock_quant.domain.errors import DomainError
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.holding_repositories import HoldingRepository


class PortfolioDataNotReadyError(DomainError):
    code = "portfolio_data_not_ready"


@dataclass(frozen=True, slots=True)
class UnavailableHolding:
    ticker: str
    sync_state: str
    reason_code: str

    def to_dict(self) -> dict[str, str]:
        return {
            "ticker": self.ticker,
            "sync_state": self.sync_state,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True, slots=True)
class PortfolioAnalysisInputs:
    histories: Mapping[str, pd.DataFrame]
    names: Mapping[str, str]
    sectors: Mapping[str, str]
    origins: Mapping[str, Literal["screening_universe", "holding_overlay"]]
    sync_states: Mapping[str, str]
    factor_evidence: Mapping[str, Mapping[str, object] | None]
    unavailable: Sequence[UnavailableHolding]


class HoldingAnalysisService:
    def __init__(self, data, repository: HoldingRepository | None) -> None:  # type: ignore[no-untyped-def]
        self.data = data
        self.repository = repository

    def inputs(
        self,
        portfolio_id: str,
        tickers: Sequence[str],
        mode: DataMode,
    ) -> PortfolioAnalysisInputs:
        normalized = tuple(
            dict.fromkeys(ticker.strip().upper().replace(".", "-") for ticker in tickers)
        )
        base_bars = self.data.read_frame("bars", mode)
        base_universe = self.data.read_frame("universe", mode).set_index("ticker")
        base_histories = {
            str(ticker): frame.sort_values("session").reset_index(drop=True)
            for ticker, frame in base_bars.groupby("ticker")
            if str(ticker) in normalized
        }
        histories: dict[str, pd.DataFrame] = {}
        names: dict[str, str] = {}
        sectors: dict[str, str] = {}
        origins: dict[str, Literal["screening_universe", "holding_overlay"]] = {}
        sync_states: dict[str, str] = {}
        evidence: dict[str, Mapping[str, object] | None] = {}
        unavailable: list[UnavailableHolding] = []
        base_snapshot = self.data.active_snapshot(mode)

        for ticker in normalized:
            history = base_histories.get(ticker)
            if history is not None and ticker in base_universe.index:
                histories[ticker] = history
                names[ticker] = str(base_universe.loc[ticker, "name"])
                sectors[ticker] = str(base_universe.loc[ticker, "sector"])
                origins[ticker] = "screening_universe"
                sync_states[ticker] = "ready"
                evidence[ticker] = None
                continue
            if mode is not DataMode.LIVE or self.repository is None:
                unavailable.append(UnavailableHolding(ticker, "unavailable", "not_in_universe"))
                continue
            snapshot = self.repository.latest_ticker_snapshot(ticker)
            sync = self.repository.sync_item(portfolio_id, ticker)
            if snapshot is None:
                unavailable.append(
                    UnavailableHolding(
                        ticker,
                        "queued" if sync is None else sync.state.value,
                        (
                            "holding_data_pending"
                            if sync is None or sync.safe_error is None
                            else sync.safe_error.code
                        ),
                    )
                )
                continue
            identity = self.repository.identity(ticker)
            if identity is None:
                unavailable.append(UnavailableHolding(ticker, "failed", "identity_unavailable"))
                continue
            frame = pd.DataFrame(
                [
                    {
                        "session": bar.session,
                        "ticker": ticker,
                        "sector": identity.sector,
                        "open": bar.open,
                        "high": bar.high,
                        "low": bar.low,
                        "close": bar.close,
                        "adjusted_close": bar.adjusted_close,
                        "volume": bar.volume,
                    }
                    for bar in snapshot.bars
                ]
            )
            if len(frame) < 2:
                unavailable.append(UnavailableHolding(ticker, "failed", "history_insufficient"))
                continue
            factor = self.repository.latest_factor_snapshot(
                ticker,
                base_snapshot.id,
                holding_checksum=snapshot.checksum,
            )
            histories[ticker] = frame
            names[ticker] = identity.name
            sectors[ticker] = identity.sector
            origins[ticker] = "holding_overlay"
            sync_states[ticker] = "ready" if sync is None else sync.state.value
            evidence[ticker] = None if factor is None else factor.evidence
        return PortfolioAnalysisInputs(
            histories,
            names,
            sectors,
            origins,
            sync_states,
            evidence,
            tuple(unavailable),
        )
