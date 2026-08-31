import json
from pathlib import Path

import pytest

from us_stock_quant.infrastructure.research_universe_provider import (
    ResearchUniverseProvider,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def test_reference_universe_is_checksum_bound_and_normalized() -> None:
    path = PROJECT_ROOT / "data" / "reference" / "research-universe.json"
    provider = ResearchUniverseProvider(path)

    symbols = provider.symbols()

    assert provider.seed_path == path
    assert provider.identity()["schema_version"] == 1
    assert provider.identity()["checksum"] == provider.file_checksum
    assert len(symbols) == 60
    assert len({symbol["ticker"] for symbol in symbols}) == 60
    assert set(symbols[0]) == {"ticker", "name", "sector"}


def test_reference_universe_rejects_tampering_and_unknown_keys(tmp_path: Path) -> None:
    source = PROJECT_ROOT / "data" / "reference" / "research-universe.json"
    payload = json.loads(source.read_text(encoding="utf-8"))
    payload["symbols"][0]["name"] = "Forged"
    tampered = tmp_path / "tampered.json"
    tampered.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="checksum"):
        ResearchUniverseProvider(tampered)

    payload["unexpected"] = True
    unknown = tmp_path / "unknown.json"
    unknown.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="schema"):
        ResearchUniverseProvider(unknown)
