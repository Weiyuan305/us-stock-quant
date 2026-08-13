from datetime import UTC, date, datetime

import pytest

from us_stock_quant.domain.errors import DomainValidationError
from us_stock_quant.domain.models import DataMode, PortfolioAction
from us_stock_quant.domain.signals import (
    ExperimentManifest,
    PriceSignalCandidate,
    ResearchNote,
    SignalBatch,
    SignalOutcome,
    SignalRecord,
    canonical_checksum,
    signal_batch_key,
)


def test_canonical_checksum_and_batch_key_are_deterministic() -> None:
    first = {"weights": {"risk": 0.35, "momentum": 0.65}, "size": 20}
    reordered = {"size": 20, "weights": {"momentum": 0.65, "risk": 0.35}}

    assert canonical_checksum(first) == canonical_checksum(reordered)
    assert canonical_checksum(first) != canonical_checksum({**first, "size": 10})
    assert signal_batch_key(
        "price-baseline-v1", date(2026, 8, 5), "snapshot-1", first
    ) == signal_batch_key("price-baseline-v1", date(2026, 8, 5), "snapshot-1", reordered)


def test_research_entities_are_frozen_and_outcomes_are_forward_only() -> None:
    batch = SignalBatch(
        id="batch-1",
        key="key-1",
        strategy="price-baseline-v1",
        session=date(2026, 8, 5),
        snapshot_id="snapshot-1",
        mode=DataMode.DEMO,
        parameters_checksum="abc",
        created_at=datetime(2026, 8, 5, 21, tzinfo=UTC),
    )
    signal = SignalRecord(
        id="signal-1",
        batch_id=batch.id,
        ticker="AAPL",
        rank=1,
        score=92.5,
        action=PortfolioAction.ADD,
        reasons=("动量 96", "质量 89"),
    )
    outcome = SignalOutcome("outcome-1", signal.id, 5, date(2026, 8, 12), 0.03, 0.01)

    assert outcome.return_value == pytest.approx(0.03)
    with pytest.raises(DomainValidationError, match="after"):
        SignalOutcome("bad", signal.id, 0, date(2026, 8, 5), 0.0, 0.0)
    with pytest.raises((AttributeError, TypeError)):
        signal.rank = 2  # type: ignore[misc]


def test_price_signal_candidate_requires_positive_finite_reference_price() -> None:
    candidate = PriceSignalCandidate("AAPL", 1, 0.9, 200.0, 0.05)

    assert candidate.reference_price == 200.0
    with pytest.raises(DomainValidationError, match="reference price"):
        PriceSignalCandidate("AAPL", 1, 0.9, 0.0, 0.05)


def test_signal_outcome_rejects_nonfinite_returns() -> None:
    with pytest.raises(DomainValidationError, match="finite"):
        SignalOutcome("bad", "signal", 1, date(2026, 8, 6), float("nan"), 0.0)


def test_experiment_manifest_checksum_covers_reproducibility_fields() -> None:
    manifest = ExperimentManifest.create(
        id="exp-1",
        name="Price Baseline",
        git_commit="abc123",
        snapshot_id="snapshot-1",
        mode=DataMode.DEMO,
        parameters={"cost_bps": 15},
        metrics={"cagr": 0.12},
        created_at=datetime(2026, 8, 5, 22, tzinfo=UTC),
    )
    note = ResearchNote(
        "note-1", manifest.id, "Reviewed holdout drawdown", datetime(2026, 8, 6, 1, tzinfo=UTC)
    )

    assert len(manifest.checksum) == 64
    assert note.experiment_id == manifest.id
