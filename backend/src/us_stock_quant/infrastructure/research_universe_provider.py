from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from us_stock_quant.domain.signals import canonical_checksum

_ROOT_KEYS = frozenset({"schema_version", "source", "symbols", "checksum"})
_SYMBOL_KEYS = frozenset({"ticker", "name", "sector"})
_SOURCE = "project-curated-us-equity-research-universe-v1"


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("research universe schema contains duplicate keys")
        result[key] = value
    return result


def _text(value: object, field: str) -> str:
    if type(value) is not str or not value or value.strip() != value:
        raise ValueError(f"research universe {field} is invalid")
    return value


def _ticker(value: object) -> str:
    ticker = _text(value, "ticker").upper().replace(".", "-")
    if ticker != value:
        raise ValueError("research universe ticker is not normalized")
    return ticker


class ResearchUniverseProvider:
    def __init__(self, seed_path: Path) -> None:
        self.seed_path = seed_path
        try:
            payload = json.loads(
                seed_path.read_text(encoding="utf-8"),
                object_pairs_hook=_unique_object,
            )
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError("research universe file is invalid") from error
        if type(payload) is not dict or set(payload) != _ROOT_KEYS:
            raise ValueError("research universe schema is invalid")
        if payload["schema_version"] != 1 or payload["source"] != _SOURCE:
            raise ValueError("research universe schema is invalid")
        raw_symbols = payload["symbols"]
        if type(raw_symbols) is not list or not raw_symbols:
            raise ValueError("research universe schema is invalid")

        symbols: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw_symbol in raw_symbols:
            if type(raw_symbol) is not dict or set(raw_symbol) != _SYMBOL_KEYS:
                raise ValueError("research universe symbol schema is invalid")
            ticker = _ticker(raw_symbol["ticker"])
            if ticker in seen:
                raise ValueError("research universe tickers must be unique")
            seen.add(ticker)
            symbols.append(
                {
                    "ticker": ticker,
                    "name": _text(raw_symbol["name"], "name"),
                    "sector": _text(raw_symbol["sector"], "sector"),
                }
            )

        checksum = payload["checksum"]
        if (
            type(checksum) is not str
            or len(checksum) != 64
            or any(character not in "0123456789abcdef" for character in checksum)
        ):
            raise ValueError("research universe checksum is invalid")
        expected = canonical_checksum(
            {
                "schema_version": 1,
                "source": _SOURCE,
                "symbols": symbols,
            }
        )
        if checksum != expected:
            raise ValueError("research universe checksum does not match its content")
        self.file_checksum = checksum
        self._symbols = tuple(symbols)

    def symbols(self) -> tuple[dict[str, str], ...]:
        return tuple(dict(symbol) for symbol in self._symbols)

    def identity(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "source": _SOURCE,
            "checksum": self.file_checksum,
            "path": str(self.seed_path),
        }


__all__ = ["ResearchUniverseProvider"]
