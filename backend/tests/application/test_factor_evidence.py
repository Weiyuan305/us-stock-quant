from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tests.application.test_factor_research import _locked_compiler_authority
from us_stock_quant.application.factor_evidence import FactorEvidenceService
from us_stock_quant.application.factor_research import AgentTrialLedger
from us_stock_quant.application.strategy_compiler import StrategyCompiler
from us_stock_quant.domain.research_protocol import canonical_factor_id


def test_completed_judge_rejection_is_not_an_execution_failure() -> None:
    assert FactorEvidenceService._state("failed", None) == "rejected"
    failed_job = SimpleNamespace(state=SimpleNamespace(value="failed"))
    assert FactorEvidenceService._state("qualified", failed_job) == "failed"


def test_factor_evidence_reads_verified_analytics_and_semantic_trial_count(
    tmp_path: Path,
) -> None:
    database, factor_research, candidate, _proposal = _locked_compiler_authority(tmp_path)
    try:
        strategy = StrategyCompiler(
            database,
            artifact_store=factor_research.artifact_store,
        ).compile("strategy-price-baseline-v2", _proposal, "quant-run-1")
        service = FactorEvidenceService(
            database,
            factor_research.artifact_store,
            AgentTrialLedger(database),
        )

        evidence = service.read(canonical_factor_id(candidate))

        assert evidence.factor_version_id == canonical_factor_id(candidate)
        assert evidence.lifecycle_state == "qualified_not_active"
        assert evidence.semantic_trial_count == 1
        assert evidence.first_hard_failure is None
        assert evidence.benchmarks == ("SPY", "investable_equal_weight")
        assert evidence.analytics["rolling_metrics"]
        assert evidence.analytics["gate_evidence"]
        assert evidence.strategy_version_id == strategy.id
        assert evidence.backtest_id is None
        assert evidence.equity == ()
    finally:
        database.engine.dispose()


def test_missing_factor_evidence_is_not_fabricated(tmp_path: Path) -> None:
    database, factor_research, _candidate, _proposal = _locked_compiler_authority(tmp_path)
    try:
        service = FactorEvidenceService(
            database,
            factor_research.artifact_store,
            AgentTrialLedger(database),
        )

        assert service.read("f" * 64) is None
    finally:
        database.engine.dispose()
