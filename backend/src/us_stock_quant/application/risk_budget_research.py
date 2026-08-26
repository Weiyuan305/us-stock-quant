from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from us_stock_quant.application.quant_research import QuantResearchService
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.risk_budget import shrinkage_inverse_volatility_weights


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _bounded_sector_weights(
    base: Mapping[str, float],
    *,
    sectors: Mapping[str, str],
    maximum_weight: float,
    maximum_sector_weight: float,
) -> dict[str, float]:
    if not 0 < maximum_sector_weight <= 1:
        raise ValueError("maximum sector weight must be within zero and one")
    grouped: dict[str, list[str]] = defaultdict(list)
    for symbol in base:
        grouped[sectors[symbol]].append(symbol)
    capacity = sum(
        min(maximum_sector_weight, len(symbols) * maximum_weight)
        for symbols in grouped.values()
    )
    if capacity < 1 - 1e-12:
        raise ValueError("sector and position limits cannot produce a fully invested portfolio")
    weights = {symbol: 0.0 for symbol in base}
    remaining = 1.0
    for _ in range(len(base) + len(grouped) + 4):
        sector_totals = {
            sector: sum(weights[symbol] for symbol in symbols)
            for sector, symbols in grouped.items()
        }
        eligible = [
            symbol
            for symbol in base
            if weights[symbol] < maximum_weight - 1e-12
            and sector_totals[sectors[symbol]] < maximum_sector_weight - 1e-12
        ]
        if remaining <= 1e-12:
            break
        if not eligible:
            raise ValueError("risk-budget limits exhausted before full investment")
        denominator = sum(base[symbol] for symbol in eligible)
        proposed = {
            symbol: remaining * base[symbol] / denominator for symbol in eligible
        }
        scale = 1.0
        for symbol, allocation in proposed.items():
            scale = min(scale, (maximum_weight - weights[symbol]) / allocation)
        for sector, symbols in grouped.items():
            allocation = sum(proposed.get(symbol, 0.0) for symbol in symbols)
            if allocation > 0:
                scale = min(
                    scale,
                    (maximum_sector_weight - sector_totals[sector]) / allocation,
                )
        allocated = 0.0
        for symbol, allocation in proposed.items():
            increment = allocation * scale
            weights[symbol] += increment
            allocated += increment
        remaining -= allocated
    if remaining > 1e-9:
        raise ValueError("risk-budget allocation did not converge")
    total = sum(weights.values())
    return {symbol: value / total for symbol, value in weights.items()}


def _policy_metrics(
    weights: Mapping[str, float],
    *,
    symbols: tuple[str, ...],
    returns: np.ndarray,
    equal: Mapping[str, float],
    cost_bps: float,
) -> dict[str, object]:
    vector = np.array([weights[symbol] for symbol in symbols], dtype=float)
    equal_vector = np.array([equal[symbol] for symbol in symbols], dtype=float)
    covariance = np.cov(returns, rowvar=False, ddof=1)
    variance = float(vector @ covariance @ vector)
    marginal = covariance @ vector
    contributions = (
        np.zeros_like(vector) if variance <= 0 else vector * marginal / variance
    )
    difference = vector - equal_vector
    tracking_variance = float(difference @ covariance @ difference)
    turnover = float(np.abs(difference).sum() / 2.0)
    return {
        "concentration": float(np.square(vector).sum()),
        "expected_volatility": float(np.sqrt(max(variance, 0.0) * 252.0)),
        "risk_contributions": {
            symbol: float(contributions[index])
            for index, symbol in enumerate(symbols)
        },
        "turnover_vs_equal": turnover,
        "estimated_cost_ratio": turnover * cost_bps / 10_000.0,
        "tracking_error_vs_equal": float(
            np.sqrt(max(tracking_variance, 0.0) * 252.0)
        ),
    }


class RiskBudgetResearchService:
    """Build a content-addressed LIVE sizing challenger without activation authority."""

    def __init__(
        self,
        runtime_root: Path,
        *,
        data: object,
        screenings: object,
        maximum_weight: float = 0.15,
        maximum_sector_weight: float = 0.35,
        cost_bps: float = 10.0,
    ) -> None:
        self.root = runtime_root.resolve() / "risk-budget"
        self.data = data
        self.screenings = screenings
        self.maximum_weight = maximum_weight
        self.maximum_sector_weight = maximum_sector_weight
        self.cost_bps = cost_bps

    def latest(self) -> dict[str, object]:
        snapshot = self.data.active_snapshot(DataMode.LIVE)  # type: ignore[attr-defined]
        screening = self.screenings.latest(DataMode.LIVE)  # type: ignore[attr-defined]
        if screening.get("snapshot_id") != snapshot.id:
            raise ValueError("screening snapshot identity does not match LIVE market data")
        exact_manifest = getattr(self.data, "manifest_for_snapshot", None)
        manifest = (
            exact_manifest(snapshot.id, DataMode.LIVE)
            if callable(exact_manifest)
            else self.data.manifest(DataMode.LIVE)  # type: ignore[attr-defined]
        )
        if manifest.get("snapshot_id") != snapshot.id:
            raise ValueError("LIVE manifest snapshot identity changed")
        exact_frame = getattr(self.data, "read_frame_for_snapshot", None)
        bars = (
            exact_frame("bars", snapshot.id, DataMode.LIVE)
            if callable(exact_frame)
            else self.data.read_frame("bars", DataMode.LIVE)  # type: ignore[attr-defined]
        ).copy()
        rows = [item for item in screening.get("rows", []) if isinstance(item, dict)]
        rows.sort(key=lambda item: (int(item.get("rank", 10**9)), str(item.get("ticker", ""))))
        candidates = tuple(str(item["ticker"]).upper() for item in rows[:20])
        sectors = {
            str(item["ticker"]).upper(): str(item.get("sector") or "Unknown")
            for item in rows[:20]
        }
        required = {"session", "ticker", "adjusted_close"}
        if not required <= set(bars.columns):
            raise ValueError("LIVE bars do not contain adjusted close history")
        bars["ticker"] = bars["ticker"].astype(str).str.upper()
        selected = bars.loc[bars["ticker"].isin(candidates), list(required)].copy()
        pivot = selected.pivot_table(
            index="session", columns="ticker", values="adjusted_close", aggfunc="last"
        ).sort_index()
        eligible = tuple(
            symbol
            for symbol in candidates
            if symbol in pivot.columns and int(pivot[symbol].notna().sum()) >= 253
        )
        if len(eligible) < 3:
            raise ValueError("at least three symbols need 253 common price observations")
        prices = pivot.loc[:, list(eligible)].dropna().tail(253)
        if len(prices) < 253:
            raise ValueError("252 point-in-time return observations are required")
        returns = prices.pct_change(fill_method=None).iloc[1:].to_numpy(dtype=float)
        if not np.isfinite(returns).all():
            raise ValueError("LIVE return history contains nonfinite values")
        symbols = eligible
        equal = {symbol: 1.0 / len(symbols) for symbol in symbols}
        volatility = np.std(returns, axis=0, ddof=1)
        if np.any(volatility <= np.finfo(float).eps):
            raise ValueError("return variance is insufficient")
        raw_inverse = 1.0 / volatility
        raw_inverse /= raw_inverse.sum()
        inverse = {
            symbol: float(raw_inverse[index]) for index, symbol in enumerate(symbols)
        }
        challenger = shrinkage_inverse_volatility_weights(
            returns,
            symbols=symbols,
            maximum_weight=self.maximum_weight,
        )
        constrained = _bounded_sector_weights(
            challenger.weights,
            sectors={symbol: sectors[symbol] for symbol in symbols},
            maximum_weight=self.maximum_weight,
            maximum_sector_weight=self.maximum_sector_weight,
        )
        policies = {
            name: {
                "weights": weights,
                "metrics": _policy_metrics(
                    weights,
                    symbols=symbols,
                    returns=returns,
                    equal=equal,
                    cost_bps=self.cost_bps,
                ),
            }
            for name, weights in (
                ("equal_weight", equal),
                ("inverse_volatility", inverse),
                ("shrinkage_risk_budget", constrained),
            )
        }
        artifact: dict[str, object] = {
            "schema_version": 1,
            "candidate_id": "sizing-shrinkage-risk-budget-v1",
            "state": "research_only",
            "can_activate": False,
            "formal_strategy_changed": False,
            "input": {
                "mode": "live",
                "snapshot_id": snapshot.id,
                "snapshot_checksum": str(manifest.get("checksum", "")),
                "screening_id": screening.get("id"),
                "as_of_session": snapshot.latest_session.isoformat(),
                "price_window": 253,
                "observations": int(returns.shape[0]),
                "symbols": list(symbols),
                "sectors": {symbol: sectors[symbol] for symbol in symbols},
            },
            "estimator": {
                "formula": challenger.formula,
                "shrinkage": challenger.shrinkage,
                "maximum_weight": self.maximum_weight,
                "maximum_sector_weight": self.maximum_sector_weight,
                "cost_bps": self.cost_bps,
            },
            "policies": policies,
            "promotion_gates": {
                gate: "not_run" for gate in QuantResearchService.sizing_challenger_gates()
            },
        }
        checksum = hashlib.sha256(_canonical(artifact).encode()).hexdigest()
        artifact["checksum"] = checksum
        self._persist(artifact)
        return artifact

    def _persist(self, artifact: dict[str, object]) -> None:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        checksum = str(artifact["checksum"])
        target = self.root / f"{checksum}.json"
        if target.exists():
            stored = json.loads(target.read_text(encoding="utf-8"))
            if stored != artifact:
                raise RuntimeError("risk-budget artifact checksum collision")
            return
        payload = json.dumps(artifact, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        descriptor, temporary = tempfile.mkstemp(prefix=".risk-budget-", dir=self.root)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
