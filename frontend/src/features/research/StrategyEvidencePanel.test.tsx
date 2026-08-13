import { render, screen } from "@testing-library/react";
import type { StrategyEvidence } from "../../api/contracts";
import { StrategyEvidencePanel } from "./StrategyEvidencePanel";

const evidence: StrategyEvidence = {
  strategy: "price-baseline-v2",
  mode: "live",
  status: "research_only",
  backtest_id: "backtest-1",
  snapshot_id: "live-snapshot-1",
  checks: [
    { code: "price_normalization", state: "passed", message: "价格口径通过。" },
    {
      code: "universe_coverage",
      state: "limited",
      message: "历史退市价格覆盖不足。",
    },
  ],
  limitations: ["历史退市价格覆盖不足。"],
  created_at: "2026-08-13T08:00:00Z",
};

it("shows the strategy evidence state and limitations without trading claims", () => {
  render(<StrategyEvidencePanel evidence={evidence} />);

  const status = screen.getByRole("status", { name: "策略可信度" });
  expect(status).toHaveTextContent("仅研究");
  expect(status).toHaveTextContent("价格策略 V2");
  expect(status).toHaveTextContent("历史退市价格覆盖不足");
  expect(status).toHaveTextContent("live-snapshot-1");
  expect(status).not.toHaveTextContent("可实盘");
  expect(status).not.toHaveTextContent("保证收益");
});
