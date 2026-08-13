import pytest

from us_stock_quant.domain.strategy_evidence import EvidenceCheck, reduce_evidence_status


def check(code: str, state: str) -> EvidenceCheck:
    return EvidenceCheck(code=code, state=state, message=f"{code}:{state}")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("checks", "expected"),
    [
        ([check("price_normalization", "failed")], "blocked"),
        ([check("matching_backtest", "failed")], "unvalidated"),
        ([check("universe_coverage", "limited")], "research_only"),
        (
            [
                check("price_normalization", "passed"),
                check("historical_universe", "passed"),
                check("matching_backtest", "passed"),
                check("holdout", "passed"),
            ],
            "paper_ready",
        ),
    ],
)
def test_evidence_status_reduction(checks: list[EvidenceCheck], expected: str) -> None:
    assert reduce_evidence_status(checks) == expected


def test_evidence_check_rejects_unknown_state_and_blank_public_text() -> None:
    with pytest.raises(ValueError, match="state"):
        EvidenceCheck("code", "unknown", "message")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="nonblank"):
        EvidenceCheck("", "passed", "message")
