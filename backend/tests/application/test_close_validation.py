from us_stock_quant.application.close_validation import CloseValidatorCascade
from us_stock_quant.infrastructure.provider_errors import ProviderError


class FakeValidator:
    def __init__(
        self,
        values: dict[str, float] | None = None,
        error: ProviderError | None = None,
    ) -> None:
        self.values = values or {}
        self.error = error
        self.requests: list[list[str]] = []

    def latest_closes(self, tickers: list[str]) -> dict[str, float]:
        self.requests.append(tickers)
        if self.error is not None:
            raise self.error
        return {ticker: self.values[ticker] for ticker in tickers if ticker in self.values}


def test_close_validator_cascade_only_requests_missing_symbols_from_next_source() -> None:
    massive = FakeValidator({"AAPL": 220})
    twelve = FakeValidator({"AAPL": 219, "MSFT": 450})
    cascade = CloseValidatorCascade(("massive", massive), ("twelve-data", twelve))

    closes = cascade.latest_closes(["AAPL", "MSFT", "AAPL"])

    assert closes == {"AAPL": 220, "MSFT": 450}
    assert massive.requests == [["AAPL", "MSFT"]]
    assert twelve.requests == [["MSFT"]]
    assert cascade.providers_used == ("massive", "twelve-data")
    assert cascade.provider_name == "massive+twelve-data"
    assert cascade.failures == {}


def test_close_validator_cascade_falls_through_safe_provider_error() -> None:
    massive = FakeValidator(
        error=ProviderError(
            "safe fixed message",
            category="rate_limited",
            retryable=True,
        )
    )
    twelve = FakeValidator({"AAPL": 220})
    cascade = CloseValidatorCascade(("massive", massive), ("twelve-data", twelve))

    assert cascade.latest_closes(["AAPL"]) == {"AAPL": 220}
    assert cascade.providers_used == ("twelve-data",)
    assert cascade.provider_name == "twelve-data"
    assert cascade.failures == {"massive": "rate_limited"}


def test_close_validator_cascade_reports_no_provider_when_every_source_fails() -> None:
    first = FakeValidator(error=ProviderError("fixed", category="network", retryable=True))
    second = FakeValidator({})
    cascade = CloseValidatorCascade(("massive", first), ("twelve-data", second))

    assert cascade.latest_closes(["AAPL"]) == {}
    assert cascade.providers_used == ()
    assert cascade.provider_name == "unavailable"
    assert cascade.failures == {"massive": "network"}
