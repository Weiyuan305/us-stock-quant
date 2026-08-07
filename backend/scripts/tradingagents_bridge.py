from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

ALLOWED_ANALYSTS = ("market", "social", "news", "fundamentals")
REPORT_FIELDS = (
    "market_report",
    "sentiment_report",
    "news_report",
    "fundamentals_report",
    "investment_plan",
    "trader_investment_plan",
    "final_trade_decision",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Northstar TradingAgents bridge")
    parser.add_argument("--vendor-root", required=True, type=Path)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--result-id", required=True)
    parser.add_argument("--ticker", required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--depth", required=True, type=int, choices=(1, 2, 3))
    parser.add_argument("--analysts", required=True)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    analysts = tuple(item for item in args.analysts.split(",") if item)
    if not analysts or any(item not in ALLOWED_ANALYSTS for item in analysts):
        raise ValueError("invalid analyst selection")

    sys.path.insert(0, str(args.vendor_root.resolve()))
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    config = copy.deepcopy(DEFAULT_CONFIG)
    config["results_dir"] = str(run_dir / "native-results")
    config["data_cache_dir"] = str(run_dir / "data-cache")
    config["memory_log_path"] = str(run_dir / "memory" / "trading_memory.md")
    config["max_debate_rounds"] = args.depth
    config["max_risk_discuss_rounds"] = args.depth

    graph = TradingAgentsGraph(selected_analysts=analysts, debug=False, config=config)
    final_state, signal = graph.propagate(args.ticker, args.date)
    report_path = graph.save_reports(final_state, args.ticker, run_dir / "reports")

    sections = {
        field: value
        for field in REPORT_FIELDS
        if isinstance((value := final_state.get(field)), str) and value.strip()
    }
    risk_state = final_state.get("risk_debate_state")
    if isinstance(risk_state, dict):
        for field in (
            "aggressive_history",
            "neutral_history",
            "conservative_history",
            "judge_decision",
        ):
            value = risk_state.get(field)
            if isinstance(value, str) and value.strip():
                sections[f"risk_{field}"] = value

    payload = {
        "result_id": args.result_id,
        "ticker": args.ticker,
        "analysis_date": args.date,
        "depth": args.depth,
        "analysts": list(analysts),
        "signal": str(signal),
        "final_decision": str(final_state.get("final_trade_decision", "")),
        "sections": sections,
        "complete_report": report_path.read_text(encoding="utf-8"),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(args.output)


if __name__ == "__main__":
    main()
