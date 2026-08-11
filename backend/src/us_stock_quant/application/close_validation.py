from __future__ import annotations

from typing import Any

from us_stock_quant.infrastructure.provider_errors import ProviderError


class CloseValidatorCascade:
    def __init__(self, *providers: tuple[str, Any]) -> None:
        names = [name for name, _provider in providers]
        if not names or any(not name for name in names) or len(names) != len(set(names)):
            raise ValueError("close validators require unique nonempty names")
        self.providers = providers
        self.providers_used: tuple[str, ...] = ()
        self.failures: dict[str, str] = {}

    @property
    def provider_name(self) -> str:
        return "+".join(self.providers_used) if self.providers_used else "unavailable"

    def latest_closes(self, tickers: list[str]) -> dict[str, float]:
        requested = tuple(
            dict.fromkeys(ticker.strip().upper().replace(".", "-") for ticker in tickers)
        )
        remaining = list(requested)
        closes: dict[str, float] = {}
        used: list[str] = []
        failures: dict[str, str] = {}
        for name, provider in self.providers:
            if not remaining:
                break
            try:
                values = provider.latest_closes(remaining)
            except ProviderError as error:
                failures[name] = error.category
                continue
            accepted = {
                ticker: float(values[ticker])
                for ticker in remaining
                if ticker in values and float(values[ticker]) > 0
            }
            if accepted:
                closes.update(accepted)
                used.append(name)
                remaining = [ticker for ticker in remaining if ticker not in accepted]
        self.providers_used = tuple(used)
        self.failures = failures
        return closes
