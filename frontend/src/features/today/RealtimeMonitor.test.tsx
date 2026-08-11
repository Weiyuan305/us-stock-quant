import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ScreeningRow } from "../../api/contracts";
import { RealtimeMonitor } from "./RealtimeMonitor";

const rows = Array.from({ length: 6 }, (_, index) => ({
  ticker: `S${index + 1}`,
  sector: "Technology",
  reference_price: 100 + index,
  eligible: true,
  rank: index + 1,
  status: "candidate",
  total_score: 90 - index,
  momentum_score: 90,
  quality_score: 90,
  value_score: 90,
  risk_score: 90,
  factor_coverage: 1,
  positive_drivers: ["动量"],
  risk_driver: "估值",
  exclusion_reasons: [],
})) as ScreeningRow[];

it("keeps daily ranking fixed and expands beyond five monitoring rows", async () => {
  const user = userEvent.setup();
  render(
    <RealtimeMonitor
      rows={rows}
      quotes={{}}
      alerts={[]}
      connectionState="connected"
      session="2026-08-05"
    />,
  );

  expect(screen.getByText("排名截至 2026-08-05 收盘")).toBeInTheDocument();
  expect(screen.queryByText("S6")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "展开全部" }));
  expect(screen.getByText("S6")).toBeInTheDocument();
});

it("shows one compact setup message when realtime is unconfigured", () => {
  render(
    <RealtimeMonitor
      rows={rows}
      quotes={{}}
      alerts={[]}
      connectionState="unconfigured"
      session="2026-08-05"
    />,
  );

  expect(screen.getByText("实时行情尚未配置")).toBeInTheDocument();
  expect(screen.getAllByRole("link", { name: /Alpaca/ })).toHaveLength(1);
});
