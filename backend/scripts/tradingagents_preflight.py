from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import tempfile
from pathlib import Path

PREFLIGHT_PREFIX = "NORTHSTAR_TRADINGAGENTS_PREFLIGHT="
SAFE_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Northstar TradingAgents configuration preflight")
    parser.add_argument("--vendor-root", required=True, type=Path)
    return parser.parse_args()


def safe_label(value: object, name: str) -> str:
    if type(value) is not str or SAFE_LABEL.fullmatch(value) is None:
        raise ValueError(f"invalid {name}")
    return value


def main() -> None:
    args = parse_args()
    sys.path.insert(0, str(args.vendor_root.resolve()))

    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    config = copy.deepcopy(DEFAULT_CONFIG)
    provider = safe_label(config.get("llm_provider"), "provider")
    quick_model = safe_label(config.get("quick_think_llm"), "quick model")
    deep_model = safe_label(config.get("deep_think_llm"), "deep model")
    with tempfile.TemporaryDirectory(prefix="northstar-tradingagents-preflight-") as temporary:
        runtime = Path(temporary)
        config["results_dir"] = str(runtime / "results")
        config["data_cache_dir"] = str(runtime / "cache")
        config["memory_log_path"] = str(runtime / "memory" / "trading_memory.md")
        TradingAgentsGraph(selected_analysts=["market"], debug=False, config=config)

    print(
        PREFLIGHT_PREFIX
        + json.dumps(
            {
                "provider": provider,
                "quick_model": quick_model,
                "deep_model": deep_model,
            },
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    main()
