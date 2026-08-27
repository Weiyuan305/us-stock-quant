from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

import pandas as pd

from us_stock_quant.domain.signals import canonical_checksum

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED = frozenset({"ticker", "session", "close", "receipt_id"})


@dataclass(frozen=True, slots=True)
class MarketReconciliation:
    coverage_ratio: float
    status_by_symbol: dict[str, Literal["passed", "missing", "conflict"]]
    maximum_difference_by_symbol: dict[str, float | None]
    exclusions: tuple[tuple[str, str], ...]
    primary_receipt_id: str
    secondary_receipt_id: str
    checksum: str


class MarketEvidenceReconciler:
    def __init__(
        self,
        *,
        max_close_difference: float = 0.005,
        minimum_coverage: float = 0.95,
    ) -> None:
        if (
            type(max_close_difference) is not float
            or not math.isfinite(max_close_difference)
            or not 0 <= max_close_difference < 1
            or type(minimum_coverage) is not float
            or not math.isfinite(minimum_coverage)
            or not 0 < minimum_coverage <= 1
        ):
            raise ValueError("market reconciliation policy is invalid")
        self.max_close_difference = max_close_difference
        self.minimum_coverage = minimum_coverage

    def reconcile(
        self,
        primary: pd.DataFrame,
        secondary: pd.DataFrame,
    ) -> MarketReconciliation:
        primary_rows, primary_receipt = self._normalize(primary, "primary")
        secondary_rows, secondary_receipt = self._normalize(secondary, "secondary")
        primary_keys = set(primary_rows)
        secondary_keys = set(secondary_rows)
        overlap = primary_keys.intersection(secondary_keys)
        symbols = sorted({ticker for ticker, _session in primary_keys})
        status: dict[str, Literal["passed", "missing", "conflict"]] = {}
        maxima: dict[str, float | None] = {}
        exclusions: list[tuple[str, str]] = []
        for ticker in symbols:
            expected = {key for key in primary_keys if key[0] == ticker}
            observed = expected.intersection(secondary_keys)
            differences = tuple(
                abs(primary_rows[key] - secondary_rows[key])
                / max(primary_rows[key], secondary_rows[key])
                for key in sorted(observed)
            )
            maxima[ticker] = max(differences) if differences else None
            coverage = len(observed) / len(expected)
            if coverage < self.minimum_coverage:
                status[ticker] = "missing"
                exclusions.append((ticker, "secondary_close_missing"))
            elif maxima[ticker] is not None and maxima[ticker] > self.max_close_difference:
                status[ticker] = "conflict"
                exclusions.append((ticker, "secondary_close_conflict"))
            else:
                status[ticker] = "passed"
        coverage_ratio = len(overlap) / len(primary_keys)
        ordered_exclusions = tuple(exclusions)
        checksum = canonical_checksum(
            {
                "coverage_ratio": coverage_ratio,
                "status_by_symbol": status,
                "maximum_difference_by_symbol": maxima,
                "exclusions": [list(item) for item in ordered_exclusions],
                "primary_receipt_id": primary_receipt,
                "secondary_receipt_id": secondary_receipt,
                "policy": {
                    "max_close_difference": self.max_close_difference,
                    "minimum_coverage": self.minimum_coverage,
                },
            }
        )
        return MarketReconciliation(
            coverage_ratio=coverage_ratio,
            status_by_symbol=status,
            maximum_difference_by_symbol=maxima,
            exclusions=ordered_exclusions,
            primary_receipt_id=primary_receipt,
            secondary_receipt_id=secondary_receipt,
            checksum=checksum,
        )

    @staticmethod
    def _normalize(
        frame: pd.DataFrame,
        label: str,
    ) -> tuple[dict[tuple[str, date], float], str]:
        if not isinstance(frame, pd.DataFrame) or frame.empty or not _REQUIRED <= set(frame):
            raise ValueError(f"{label} market reconciliation frame is invalid")
        result: dict[tuple[str, date], float] = {}
        receipts: set[str] = set()
        for row in frame.itertuples(index=False):
            ticker = row.ticker
            session = row.session
            close = row.close
            receipt_id = row.receipt_id
            if (
                type(ticker) is not str
                or not ticker
                or ticker != ticker.strip().upper().replace(".", "-")
                or type(session) is not date
                or type(close) not in {int, float}
                or not math.isfinite(float(close))
                or float(close) <= 0
                or type(receipt_id) is not str
                or _SHA256.fullmatch(receipt_id) is None
            ):
                raise ValueError(f"{label} market reconciliation frame is invalid")
            key = (ticker, session)
            if key in result:
                raise ValueError(f"{label} market reconciliation frame contains duplicates")
            result[key] = float(close)
            receipts.add(receipt_id)
        if len(receipts) != 1:
            raise ValueError(f"{label} market reconciliation receipt is invalid")
        return result, receipts.pop()


__all__ = ["MarketEvidenceReconciler", "MarketReconciliation"]
