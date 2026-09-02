from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import pandas as pd

from us_stock_quant.application.autoquant_model_researcher import (
    ResearcherConfiguration,
    adapt_proposal_to_autoquant,
    materialize_development_factor_values,
    run_researcher,
    with_northstar_context,
)
from us_stock_quant.application.factor_research import AgentTrialLedger, FactorResearchService
from us_stock_quant.application.point_in_time import PointInTimePanelBuilder
from us_stock_quant.application.research_execution import (
    ResearchExecutionAuthority,
    bind_execution_authority,
    reset_execution_authority,
)
from us_stock_quant.application.strategy_compiler import decode_agent_proposal
from us_stock_quant.domain.research_protocol import FactorSource
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore

MAX_STDIN_BYTES = 2_000_000


def _development_values(
    proposal_json: dict[str, object],
    *,
    database: Database,
    ledger: AgentTrialLedger,
    run_id: str,
    context_id: str,
    attempt_id: str,
    quant_research_root: str | None,
    snapshot_root: str | None,
    execution_owner_id: str | None,
    execution_fence: int | None,
) -> pd.DataFrame | None:
    proposal = decode_agent_proposal(proposal_json)
    if not quant_research_root or not snapshot_root:
        if all(
            recipe.source_dependencies == (FactorSource.PRICE_VOLUME,)
            for recipe in proposal.factor_recipes
        ):
            return None
        raise ValueError("researcher_workspace_error")
    token = None
    if execution_owner_id is not None and execution_fence is not None:
        token = bind_execution_authority(
            ResearchExecutionAuthority(run_id, execution_owner_id, execution_fence)
        )
    try:
        builder = PointInTimePanelBuilder(
            database,
            SnapshotStore(Path(snapshot_root)),
            Path(quant_research_root),
        )
        service = FactorResearchService(
            database,
            panel_builder=builder,
            artifact_store=None,
            trial_ledger=ledger,
        )
        service.process_trial(run_id, attempt_id)
        return materialize_development_factor_values(
            proposal_json,
            panel_builder=builder,
            context_snapshot_id=context_id,
        )
    finally:
        if token is not None:
            reset_execution_authority(token)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--context-root", required=True)
    parser.add_argument("--database-path", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--context-id", required=True)
    parser.add_argument("--round-offset", type=int, required=True)
    parser.add_argument("--quant-research-root")
    parser.add_argument("--snapshot-root")
    parser.add_argument("--execution-owner-id")
    parser.add_argument("--execution-fence", type=int)
    arguments = parser.parse_args()
    database = Database.from_path(Path(arguments.database_path))
    ledger = AgentTrialLedger(
        database,
        execution_owner_id=arguments.execution_owner_id,
        execution_fence=arguments.execution_fence,
    )
    attempt_id: str | None = None
    raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    if len(raw) > MAX_STDIN_BYTES:
        print("researcher_input_error", file=sys.stderr)
        return 2
    try:
        brief = json.loads(raw.decode())
        if not isinstance(brief, dict):
            raise ValueError("researcher_input_error")
        relative_turn = brief.get("turn")
        history = brief.get("campaignHistory")
        if (
            type(arguments.round_offset) is not int
            or arguments.round_offset < 0
            or type(relative_turn) is not int
            or relative_turn < 1
            or not isinstance(history, list)
        ):
            raise ValueError("researcher_input_error")
        for item in history:
            if (
                not isinstance(item, dict)
                or type(item.get("turn")) is not int
                or item.get("verdict") not in {"KEEP", "REVERT", "CRASH"}
            ):
                raise ValueError("researcher_input_error")
            previous = ledger.reservation_for(
                arguments.run_id,
                arguments.context_id,
                arguments.round_offset + item["turn"],
            )
            try:
                ledger.completion(previous.id)
            except KeyError:
                ledger.complete(previous.id, verdict=item["verdict"])
        turn = arguments.round_offset + relative_turn
        attempt = ledger.reserve(arguments.run_id, arguments.context_id, turn)
        attempt_id = attempt.id
        worktree = os.environ.get("AUTOQUANT_WORKTREE")
        if not worktree:
            raise ValueError("researcher_workspace_error")
        try:
            persisted = ledger.proposal(attempt.id)
        except KeyError:
            persisted = None
        if persisted is not None:
            proposal_json = persisted.proposal.to_json()
            development_values = _development_values(
                proposal_json,
                database=database,
                ledger=ledger,
                run_id=arguments.run_id,
                context_id=arguments.context_id,
                attempt_id=attempt.id,
                quant_research_root=arguments.quant_research_root,
                snapshot_root=arguments.snapshot_root,
                execution_owner_id=arguments.execution_owner_id,
                execution_fence=arguments.execution_fence,
            )
            result = adapt_proposal_to_autoquant(
                proposal_json,
                Path(worktree),
                development_values=development_values,
            )
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
            database.engine.dispose()
            return 0
        replay_history: list[dict[str, object]] = []
        for state in ledger.trial_states(arguments.run_id, arguments.context_id):
            if state.reservation.sequence >= turn:
                break
            if state.proposal is None or state.completion is None:
                continue
            if state.completion.verdict not in {"KEEP", "REVERT", "CRASH"}:
                continue
            replay_history.append(
                {
                    "turn": state.reservation.sequence,
                    "strategy": state.proposal.proposal_checksum,
                    "hypothesis": state.proposal.proposal.conclusion,
                    "expectedEffect": (
                        "Replay persisted formal evidence across an explicit continuation boundary."
                    ),
                    "experimentId": f"persisted-{state.reservation.id[:16]}",
                    "verdict": state.completion.verdict,
                }
            )
        brief["turn"] = turn
        brief["campaignHistory"] = replay_history
        budget = brief.get("budget")
        if isinstance(budget, dict):
            budget["maxTurns"] = arguments.round_offset + budget.get("maxTurns", 0)
        brief = with_northstar_context(brief, Path(arguments.context_root))
        configuration = ResearcherConfiguration.from_environment(os.environ)
        result = run_researcher(
            brief,
            worktree=Path(worktree),
            configuration=configuration,
        )
        persisted = ledger.record_proposal(attempt.id, result)
        proposal_json = persisted.proposal.to_json()
        development_values = _development_values(
            proposal_json,
            database=database,
            ledger=ledger,
            run_id=arguments.run_id,
            context_id=arguments.context_id,
            attempt_id=attempt.id,
            quant_research_root=arguments.quant_research_root,
            snapshot_root=arguments.snapshot_root,
            execution_owner_id=arguments.execution_owner_id,
            execution_fence=arguments.execution_fence,
        )
        result = adapt_proposal_to_autoquant(
            proposal_json,
            Path(worktree),
            development_values=development_values,
        )
    except (UnicodeError, json.JSONDecodeError, RuntimeError, ValueError) as error:
        code = str(error)
        if code not in {
            "researcher_configuration_error",
            "researcher_input_error",
            "researcher_provider_error",
            "researcher_response_error",
            "researcher_workspace_error",
            "quantitative research run is not active",
        }:
            code = "researcher_failed"
        elif code == "quantitative research run is not active":
            code = "researcher_cancelled"
        if attempt_id is not None:
            safe_codes = {
                "researcher_response_error": "agent_response_invalid",
                "researcher_provider_error": "agent_provider_failed",
                "researcher_workspace_error": "agent_artifact_failed",
            }
            try:
                ledger.fail(attempt_id, code=safe_codes.get(code, "agent_runtime_failed"))
            except (KeyError, RuntimeError, ValueError):
                pass
        print(code, file=sys.stderr)
        database.engine.dispose()
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
    database.engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
