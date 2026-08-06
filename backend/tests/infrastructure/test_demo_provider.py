from datetime import date
from pathlib import Path

from us_stock_quant.infrastructure.demo_provider import DemoProvider

SEED = Path(__file__).parents[3] / "data" / "demo" / "universe.json"


def test_demo_generation_is_deterministic_and_complete() -> None:
    provider = DemoProvider(SEED)

    first = provider.generate(start=date(2024, 1, 2), cutoff=date(2026, 8, 5))
    second = provider.generate(start=date(2024, 1, 2), cutoff=date(2026, 8, 5))

    assert first.checksum() == second.checksum()
    assert len(first.universe) == 60
    assert first.bars.equals(second.bars)
    assert set(first.market["series"].unique()) == {"SPY", "QQQ", "VIX", "TNX"}
    assert first.fundamentals["ticker"].nunique() == 60
    assert first.latest_session == date(2026, 8, 5)
    assert first.exclusions  # deterministic partial-data cases exercise UI explanations


def test_per_symbol_seed_is_stable_when_universe_order_changes(tmp_path: Path) -> None:
    provider = DemoProvider(SEED)
    original = provider.generate(start=date(2025, 1, 2), cutoff=date(2026, 8, 5))
    reordered_path = tmp_path / "universe.json"
    payload = provider.seed_payload
    payload["symbols"] = list(reversed(payload["symbols"]))
    reordered_path.write_text(__import__("json").dumps(payload), encoding="utf-8")

    reordered = DemoProvider(reordered_path).generate(
        start=date(2025, 1, 2), cutoff=date(2026, 8, 5)
    )

    assert (
        original.bars[original.bars["ticker"] == "AAPL"]
        .reset_index(drop=True)
        .equals(reordered.bars[reordered.bars["ticker"] == "AAPL"].reset_index(drop=True))
    )
