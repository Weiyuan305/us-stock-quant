from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Literal

import pandas as pd

from us_stock_quant.domain.signals import canonical_checksum

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_PRICE_FIELDS = ("open", "high", "low", "close")
_REQUIRED = frozenset({"ticker", "session", *_PRICE_FIELDS, "volume", "receipt_id"})


@dataclass(frozen=True, slots=True)
class MarketReconciliation:
    coverage_ratio: float
    status_by_symbol: dict[str, Literal["passed", "missing", "evidence_mismatch"]]
    maximum_difference_by_symbol: dict[str, float | None]
    field_maxima_by_symbol: dict[str, dict[str, float | None]]
    price_mismatch_ratio_by_symbol: dict[str, float | None]
    volume_mismatch_ratio_by_symbol: dict[str, float | None]
    tolerances: dict[str, float]
    exclusions: tuple[tuple[str, str], ...]
    primary_receipt_id: str
    secondary_receipt_id: str
    checksum: str


class MarketEvidenceReconciler:
    def __init__(
        self,
        *,
        max_close_difference: float = 0.001,
        minimum_price_difference: float = 0.01,
        max_volume_difference: float = 0.05,
        minimum_coverage: float = 0.95,
        max_price_mismatch_ratio: float = 0.05,
    ) -> None:
        if (
            type(max_close_difference) is not float
            or not math.isfinite(max_close_difference)
            or not 0 <= max_close_difference < 1
            or type(minimum_price_difference) is not float
            or not math.isfinite(minimum_price_difference)
            or minimum_price_difference < 0
            or type(max_volume_difference) is not float
            or not math.isfinite(max_volume_difference)
            or not 0 <= max_volume_difference < 1
            or type(minimum_coverage) is not float
            or not math.isfinite(minimum_coverage)
            or not 0 < minimum_coverage <= 1
            or type(max_price_mismatch_ratio) is not float
            or not math.isfinite(max_price_mismatch_ratio)
            or not 0 <= max_price_mismatch_ratio < 1
        ):
            raise ValueError("market reconciliation policy is invalid")
        self.max_close_difference = max_close_difference
        self.minimum_price_difference = minimum_price_difference
        self.max_volume_difference = max_volume_difference
        self.minimum_coverage = minimum_coverage
        self.max_price_mismatch_ratio = max_price_mismatch_ratio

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
        primary_keys_by_symbol: dict[str, set[tuple[str, date]]] = defaultdict(set)
        for key in primary_keys:
            primary_keys_by_symbol[key[0]].add(key)
        status: dict[str, Literal["passed", "missing", "evidence_mismatch"]] = {}
        maxima: dict[str, float | None] = {}
        field_maxima: dict[str, dict[str, float | None]] = {}
        price_mismatch_ratios: dict[str, float | None] = {}
        volume_mismatch_ratios: dict[str, float | None] = {}
        exclusions: list[tuple[str, str]] = []
        for ticker in symbols:
            expected = primary_keys_by_symbol[ticker]
            observed = expected.intersection(secondary_keys)
            measurements: dict[str, list[float]] = {
                **{f"{field}_bps": [] for field in _PRICE_FIELDS},
                "volume_ratio": [],
            }
            price_mismatches = 0
            volume_mismatches = 0
            for key in sorted(observed):
                primary_row = primary_rows[key]
                secondary_row = secondary_rows[key]
                price_mismatch = False
                if (
                    primary_row["currency"] != secondary_row["currency"]
                    or primary_row["adjustment"] != secondary_row["adjustment"]
                ):
                    price_mismatch = True
                for field in _PRICE_FIELDS:
                    first = float(primary_row[field])
                    second = float(secondary_row[field])
                    absolute = abs(first - second)
                    relative = absolute / max(first, second)
                    measurements[f"{field}_bps"].append(relative * 10_000)
                    if absolute > max(
                        self.minimum_price_difference,
                        max(first, second) * self.max_close_difference,
                    ):
                        price_mismatch = True
                first_volume = float(primary_row["volume"])
                second_volume = float(secondary_row["volume"])
                volume_denominator = max(first_volume, second_volume)
                volume_ratio = (
                    abs(first_volume - second_volume) / volume_denominator
                    if volume_denominator
                    else 0.0
                )
                measurements["volume_ratio"].append(volume_ratio)
                if volume_ratio > self.max_volume_difference:
                    volume_mismatches += 1
                if price_mismatch:
                    price_mismatches += 1
            field_maxima[ticker] = {
                field: (max(values) if values else None) for field, values in measurements.items()
            }
            close_bps = field_maxima[ticker]["close_bps"]
            maxima[ticker] = None if close_bps is None else close_bps / 10_000
            coverage = len(observed) / len(expected)
            price_mismatch_ratio = None if not observed else price_mismatches / len(observed)
            volume_mismatch_ratio = None if not observed else volume_mismatches / len(observed)
            price_mismatch_ratios[ticker] = price_mismatch_ratio
            volume_mismatch_ratios[ticker] = volume_mismatch_ratio
            if coverage < self.minimum_coverage:
                status[ticker] = "missing"
            elif (
                price_mismatch_ratio is not None
                and price_mismatch_ratio > self.max_price_mismatch_ratio
            ):
                status[ticker] = "evidence_mismatch"
                exclusions.append((ticker, "evidence_mismatch"))
            else:
                status[ticker] = "passed"
        coverage_ratio = len(overlap) / len(primary_keys)
        ordered_exclusions = tuple(exclusions)
        tolerances = {
            "price_absolute": self.minimum_price_difference,
            "price_bps": self.max_close_difference * 10_000,
            "volume_ratio": self.max_volume_difference,
            "price_mismatch_ratio": self.max_price_mismatch_ratio,
        }
        checksum = canonical_checksum(
            {
                "coverage_ratio": coverage_ratio,
                "status_by_symbol": status,
                "maximum_difference_by_symbol": maxima,
                "field_maxima_by_symbol": field_maxima,
                "price_mismatch_ratio_by_symbol": price_mismatch_ratios,
                "volume_mismatch_ratio_by_symbol": volume_mismatch_ratios,
                "tolerances": tolerances,
                "exclusions": [list(item) for item in ordered_exclusions],
                "primary_receipt_id": primary_receipt,
                "secondary_receipt_id": secondary_receipt,
                "policy": {
                    "max_close_difference": self.max_close_difference,
                    "minimum_price_difference": self.minimum_price_difference,
                    "max_volume_difference": self.max_volume_difference,
                    "minimum_coverage": self.minimum_coverage,
                    "max_price_mismatch_ratio": self.max_price_mismatch_ratio,
                },
            }
        )
        return MarketReconciliation(
            coverage_ratio=coverage_ratio,
            status_by_symbol=status,
            maximum_difference_by_symbol=maxima,
            field_maxima_by_symbol=field_maxima,
            price_mismatch_ratio_by_symbol=price_mismatch_ratios,
            volume_mismatch_ratio_by_symbol=volume_mismatch_ratios,
            tolerances=tolerances,
            exclusions=ordered_exclusions,
            primary_receipt_id=primary_receipt,
            secondary_receipt_id=secondary_receipt,
            checksum=checksum,
        )

    @staticmethod
    def _normalize(
        frame: pd.DataFrame,
        label: str,
    ) -> tuple[dict[tuple[str, date], dict[str, float | str]], str]:
        if not isinstance(frame, pd.DataFrame) or frame.empty or not _REQUIRED <= set(frame):
            raise ValueError(f"{label} market reconciliation frame is invalid")
        result: dict[tuple[str, date], dict[str, float | str]] = {}
        receipts: set[str] = set()
        for row in frame.itertuples(index=False):
            ticker = row.ticker
            session = row.session
            receipt_id = row.receipt_id
            if (
                type(ticker) is not str
                or not ticker
                or ticker != ticker.strip().upper().replace(".", "-")
                or type(session) is not date
                or type(receipt_id) is not str
                or _SHA256.fullmatch(receipt_id) is None
            ):
                raise ValueError(f"{label} market reconciliation frame is invalid")
            values: dict[str, float | str] = {}
            for field in (*_PRICE_FIELDS, "volume"):
                value = getattr(row, field)
                if (
                    type(value) not in {int, float}
                    or not math.isfinite(float(value))
                    or (field != "volume" and float(value) <= 0)
                    or (field == "volume" and float(value) < 0)
                ):
                    raise ValueError(f"{label} market reconciliation frame is invalid")
                values[field] = float(value)
            currency = getattr(row, "currency", "USD")
            adjustment = getattr(row, "adjustment", "raw")
            if currency != "USD" or adjustment not in {"raw", "none"}:
                raise ValueError(f"{label} market reconciliation frame is invalid")
            values["currency"] = currency
            values["adjustment"] = "raw" if adjustment == "none" else adjustment
            key = (ticker, session)
            if key in result:
                raise ValueError(f"{label} market reconciliation frame contains duplicates")
            result[key] = values
            receipts.add(receipt_id)
        if not receipts:
            raise ValueError(f"{label} market reconciliation receipt is invalid")
        receipt = (
            next(iter(receipts)) if len(receipts) == 1 else canonical_checksum(sorted(receipts))
        )
        return result, receipt


__all__ = ["MarketEvidenceReconciler", "MarketReconciliation"]
