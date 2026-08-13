from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from us_stock_quant.domain.signals import canonical_checksum


@dataclass(frozen=True)
class DemoDataset:
    bars: pd.DataFrame
    fundamentals: pd.DataFrame
    universe: pd.DataFrame
    market: pd.DataFrame
    universe_history: pd.DataFrame
    latest_session: date
    exclusions: tuple[dict[str, str], ...]
    metadata: dict[str, Any]

    def frames(self) -> dict[str, pd.DataFrame]:
        return {
            "bars": self.bars,
            "fundamentals": self.fundamentals,
            "universe": self.universe,
            "market": self.market,
            "universe_history": self.universe_history,
        }

    def checksum(self) -> str:
        frame_hashes: dict[str, str] = {}
        for name, frame in self.frames().items():
            hashed = pd.util.hash_pandas_object(frame, index=True).to_numpy().tobytes()
            frame_hashes[name] = hashlib.sha256(hashed).hexdigest()
        return canonical_checksum(
            {
                "frames": frame_hashes,
                "latest_session": self.latest_session,
                "exclusions": self.exclusions,
                "metadata": self.metadata,
            }
        )


class DemoProvider:
    def __init__(self, seed_path: Path) -> None:
        self.seed_path = seed_path
        self.seed_payload: dict[str, Any] = json.loads(seed_path.read_text(encoding="utf-8"))

    def _symbol_seed(self, ticker: str) -> int:
        material = f"{self.seed_payload['seed']}:{ticker}".encode()
        return int.from_bytes(hashlib.sha256(material).digest()[:8], "big")

    def _price_rows(
        self, symbol: dict[str, Any], sessions: pd.DatetimeIndex
    ) -> list[dict[str, Any]]:
        ticker = str(symbol["ticker"])
        random = np.random.Generator(np.random.PCG64(self._symbol_seed(ticker)))
        count = len(sessions)
        log_returns = random.normal(float(symbol["drift"]), float(symbol["volatility"]), count)
        close = float(symbol["base_price"]) * np.exp(np.cumsum(log_returns))
        previous = np.concatenate(([float(symbol["base_price"])], close[:-1]))
        open_price = previous * np.exp(
            random.normal(0.0, float(symbol["volatility"]) * 0.18, count)
        )
        high = np.maximum(open_price, close) * (1.0 + np.abs(random.normal(0.003, 0.002, count)))
        low = np.minimum(open_price, close) * (1.0 - np.abs(random.normal(0.003, 0.002, count)))
        volume = (
            float(symbol["dollar_volume"])
            / close
            * np.clip(random.lognormal(0.0, 0.18, count), 0.4, 2.5)
        )
        rows = [
            {
                "session": session.date(),
                "ticker": ticker,
                "open": round(float(open_price[index]), 6),
                "high": round(float(high[index]), 6),
                "low": round(float(low[index]), 6),
                "close": round(float(close[index]), 6),
                "adjustment_factor": 1.0,
                "adjusted_open": round(float(open_price[index]), 6),
                "adjusted_high": round(float(high[index]), 6),
                "adjusted_low": round(float(low[index]), 6),
                "adjusted_close": round(float(close[index]), 6),
                "volume": int(max(0, volume[index])),
                "sector": str(symbol["sector"]),
            }
            for index, session in enumerate(sessions)
        ]
        if ticker == "NEM" and len(rows) > 20:
            rows = [row for index, row in enumerate(rows) if index % 17 != 0]
        return rows

    def _market_frame(self, sessions: pd.DatetimeIndex) -> pd.DataFrame:
        rows: list[dict[str, Any]] = []
        for series, base, drift, volatility in (
            ("SPY", 182.0, 0.00038, 0.011),
            ("QQQ", 83.0, 0.00046, 0.014),
        ):
            random = np.random.Generator(np.random.PCG64(self._symbol_seed(series)))
            values = base * np.exp(np.cumsum(random.normal(drift, volatility, len(sessions))))
            rows.extend(
                {"session": session.date(), "series": series, "value": round(float(value), 6)}
                for session, value in zip(sessions, values, strict=True)
            )
        phase = np.linspace(0, 16 * np.pi, len(sessions))
        vix = np.clip(19 + 5 * np.sin(phase) + 2 * np.sin(phase * 0.23), 11, 38)
        ten_year = np.clip(3.2 + 0.9 * np.sin(phase * 0.12), 1.2, 5.2)
        for series, values in (("VIX", vix), ("TNX", ten_year)):
            rows.extend(
                {"session": session.date(), "series": series, "value": round(float(value), 6)}
                for session, value in zip(sessions, values, strict=True)
            )
        return pd.DataFrame(rows).sort_values(["session", "series"]).reset_index(drop=True)

    def generate(self, *, start: date, cutoff: date) -> DemoDataset:
        sessions = pd.bdate_range(start, cutoff)
        if sessions.empty:
            raise ValueError("demo date range has no business sessions")
        symbols = sorted(self.seed_payload["symbols"], key=lambda item: item["ticker"])
        bars = (
            pd.DataFrame([row for symbol in symbols for row in self._price_rows(symbol, sessions)])
            .sort_values(["session", "ticker"])
            .reset_index(drop=True)
        )
        fundamentals = pd.DataFrame(
            [
                {
                    "ticker": symbol["ticker"],
                    "observed_at": cutoff.isoformat(),
                    "return_on_equity": round(0.05 + float(symbol["quality"]) * 0.38, 6),
                    "net_margin": round(0.02 + float(symbol["quality"]) * 0.31, 6),
                    "free_cash_flow_margin": round(0.01 + float(symbol["quality"]) * 0.28, 6),
                    "debt_to_equity": round(1.8 - float(symbol["quality"]) * 1.55, 6),
                    "earnings_yield": round(0.01 + float(symbol["value"]) * 0.09, 6),
                    "free_cash_flow_yield": round(0.005 + float(symbol["value"]) * 0.085, 6),
                }
                for symbol in symbols
            ]
        )
        universe = pd.DataFrame(
            [
                {
                    "ticker": symbol["ticker"],
                    "name": symbol["name"],
                    "sector": symbol["sector"],
                    "start_date": start,
                    "end_date": None,
                }
                for symbol in symbols
            ]
        )
        exclusions = (
            {
                "ticker": "NEM",
                "code": "demo_missing_sessions",
                "message": "Deterministic missing sessions demonstrate partial-data handling.",
            },
        )
        universe_checksum = canonical_checksum(
            {
                "source": "deterministic-demo",
                "seed": self.seed_payload["seed"],
                "start": start,
                "tickers": [str(symbol["ticker"]) for symbol in symbols],
            }
        )
        universe_history = pd.DataFrame(
            [
                {
                    "effective_date": start,
                    "ticker": str(symbol["ticker"]),
                    "source": "deterministic-demo",
                    "version": str(self.seed_payload["seed"]),
                    "checksum": universe_checksum,
                }
                for symbol in symbols
            ]
        )
        return DemoDataset(
            bars=bars,
            fundamentals=fundamentals,
            universe=universe,
            market=self._market_frame(sessions),
            universe_history=universe_history,
            latest_session=sessions[-1].date(),
            exclusions=exclusions,
            metadata={
                "provider": "deterministic-demo",
                "seed": self.seed_payload["seed"],
                "start": start,
                "cutoff": cutoff,
                "symbol_count": len(symbols),
                "historical_universe_state": "synthetic_point_in_time",
                "historical_universe_version": str(self.seed_payload["seed"]),
                "historical_universe_checksum": universe_checksum,
            },
        )
