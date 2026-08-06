import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import { parsePortfolioCsv, PortfolioPage } from "./PortfolioPage";

const analysis = {
  portfolio_id: "portfolio-1",
  session: "2026-08-05",
  weights: { AAPL: 0.62, MSFT: 0.38 },
  volatility: 0.21,
  beta: 1.08,
  maximum_drawdown: 0.18,
  position_concentration: 0.62,
  sector_weights: { Technology: 1 },
  correlation: { AAPL: { AAPL: 1, MSFT: 0.71 }, MSFT: { AAPL: 0.71, MSFT: 1 } },
  risk_contributions: { AAPL: 0.67, MSFT: 0.33 },
  turnover: 0.44,
  actions: [
    { ticker: "AAPL", action: "retain", reason: "仍在保留区间" },
    { ticker: "NVDA", action: "add", reason: "进入目标组合" },
  ],
  target_positions: [{ ticker: "NVDA", sector: "Technology", weight: 0.05, action: "add", rank: 1, score: 92 }],
  cash_weight: 0.1,
};

it("keeps valid CSV positions when another row is malformed", () => {
  const parsed = parsePortfolioCsv("ticker,shares,cost_basis\nAAPL,12,188.5\nbad row\nMSFT,5,");
  expect(parsed.positions).toEqual([
    { ticker: "AAPL", shares: 12, cost_basis: 188.5 },
    { ticker: "MSFT", shares: 5 },
  ]);
  expect(parsed.errors).toHaveLength(1);
});

it("imports editable positions and explains portfolio risk without trading controls", async () => {
  const user = userEvent.setup();
  let imported: unknown;
  const client = {
    defaultPortfolio: async () => ({ portfolio: null }),
    importPortfolio: async (input: unknown) => {
      imported = input;
      return { id: "portfolio-1", name: "我的组合", mode: "demo", invalid_tickers: ["FAKE"] };
    },
    portfolioAnalysis: async () => analysis,
  } as unknown as ApiClient;
  render(<ApiProvider client={client}><PortfolioPage /></ApiProvider>);

  const input = await screen.findByLabelText("CSV 持仓");
  await user.clear(input);
  await user.type(input, "ticker,shares,cost_basis\nAAPL,12,188.5\nFAKE,3,10\ninvalid");
  await user.click(screen.getByRole("button", { name: "检查并分析" }));

  expect(await screen.findByText(/未识别代码：FAKE/)).toBeInTheDocument();
  expect(imported).toEqual({
    name: "我的组合",
    positions: [
      { ticker: "AAPL", shares: 12, cost_basis: 188.5 },
      { ticker: "FAKE", shares: 3, cost_basis: 10 },
    ],
  });
  for (const label of ["风险总览", "持仓与行业暴露", "相关性矩阵", "风险贡献", "建议动作", "预计换手"]) {
    expect(screen.getByText(label)).toBeInTheDocument();
  }
  expect(screen.getByText(/集中度偏高/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /交易|下单|买入|卖出/ })).not.toBeInTheDocument();
});
