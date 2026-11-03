from __future__ import annotations

import pytest

from us_stock_quant.infrastructure.wikimedia_subindustry_v2 import parse_component_subindustries


def page(heading: str = "GICS Sub-Industry", extra: str = "") -> bytes:
    return (
        "<html><table><tr><th>Symbol</th><th>GICS Sector</th><th>"
        f"{heading}</th></tr><tr><td>JPM</td><td>Financials</td>"
        "<td>Diversified Banks</td></tr>"
        f"{extra}</table></html>"
    ).encode()


@pytest.mark.parametrize("heading", ["GICS Sub-Industry", "GICS Sub Industry"])
def test_parse_exact_historical_header(heading: str) -> None:
    assert parse_component_subindustries(page(heading)) == {"JPM": "Diversified Banks"}


def test_blank_label_stays_missing() -> None:
    extra = "<tr><td>GS</td><td>Financials</td><td></td></tr>"
    assert parse_component_subindustries(page(extra=extra)) == {"JPM": "Diversified Banks"}


def test_duplicate_ticker_fails_closed() -> None:
    extra = "<tr><td>JPM</td><td>Financials</td><td>Investment Banking</td></tr>"
    with pytest.raises(ValueError, match="ambiguous"):
        parse_component_subindustries(page(extra=extra))


def test_missing_required_header_fails_closed() -> None:
    with pytest.raises(ValueError, match="table"):
        parse_component_subindustries(page("Industry"))
