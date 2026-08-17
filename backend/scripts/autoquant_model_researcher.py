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

MAX_STDIN_BYTES = 2_000_000


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--context-root", required=True)
    arguments = parser.parse_args()
    raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    if len(raw) > MAX_STDIN_BYTES:
        print("researcher_input_error", file=sys.stderr)
        return 2
    try:
        brief = json.loads(raw.decode())
        if not isinstance(brief, dict):
            raise ValueError("researcher_input_error")
        brief = with_northstar_context(brief, Path(arguments.context_root))
        worktree = os.environ.get("AUTOQUANT_WORKTREE")
        if not worktree:
            raise ValueError("researcher_workspace_error")
        configuration = ResearcherConfiguration.from_environment(os.environ)
        result = run_researcher(
            brief,
            worktree=Path(worktree),
            configuration=configuration,
        )
        result = adapt_proposal_to_autoquant(result, Path(worktree))
    except (UnicodeError, json.JSONDecodeError, ValueError) as error:
        code = str(error)
        if code not in {
            "researcher_configuration_error",
            "researcher_input_error",
            "researcher_provider_error",
            "researcher_response_error",
            "researcher_workspace_error",
        }:
            code = "researcher_failed"
        print(code, file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
