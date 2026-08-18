from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from us_stock_quant.application.autoquant_model_researcher import (
    ResearcherConfiguration,
    adapt_proposal_to_autoquant,
    run_researcher,
    with_northstar_context,
)
from us_stock_quant.application.factor_research import AgentTrialLedger
from us_stock_quant.infrastructure.database import Database

MAX_STDIN_BYTES = 2_000_000


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--context-root", required=True)
    parser.add_argument("--database-path", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--context-id", required=True)
    parser.add_argument("--round-offset", type=int, required=True)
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
            result = adapt_proposal_to_autoquant(persisted.proposal.to_json(), Path(worktree))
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
        result = adapt_proposal_to_autoquant(persisted.proposal.to_json(), Path(worktree))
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
