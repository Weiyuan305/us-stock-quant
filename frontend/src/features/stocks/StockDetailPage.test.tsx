import { render, screen } from "@testing-library/react";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import { StockDetailPage } from "./StockDetailPage";

const bars = Array.from({ length: 65 }, (_, index) => ({ session: `2026-01-${String((index % 28) + 1).padStart(2, "0")}`, open: 100 + index, high: 103 + index, low: 99 + index, close: 102 + index, adjusted_close: 102 + index, volume: 1000 + index }));
const factor = { ticker: "AAPL", sector: "Technology", eligible: true, rank: 1, status: "candidate", total_score: 92, momentum_score: 95, quality_score: null, value_score: 72, risk_score: 88, factor_coverage: 0.75, positive_drivers: ["动量 95", "风险 88"], risk_driver: "估值 72", exclusion_reasons: [] };
const client = {
  stock: async () => ({ ticker: "AAPL", name: "Apple", sector: "Technology", session: "2026-08-05", price: 220, change: 0.012, screening: factor }),
  stockBars: async () => ({ ticker: "AAPL", range: "1y", bars }),
  stockFactors: async () => factor,
  providerStatus: async () => ({ usage_tier: "personal_research", generated_at: "now", providers: [{ provider: "alpaca", role: "realtime_quotes", configured: false, state: "unconfigured", last_success_at: null, message: null, usage: {} }] }),
  quotes: async () => ({ quotes: [], generated_at: "now" }),
  alerts: async () => ({ alerts: [] }),
} as unknown as ApiClient;

it("shows professional price factor driver and data-quality detail", async () => {
  render(<ApiProvider client={client}><StockDetailPage ticker="AAPL" /></ApiProvider>);

  expect(await screen.findByRole("heading", { name: /Apple/ })).toBeInTheDocument();
  expect(screen.getByText("K 线与成交量")).toBeInTheDocument();
  expect(screen.getByText("MA20")).toBeInTheDocument();
  expect(screen.getByText("MA60")).toBeInTheDocument();
  expect(screen.getByText("因子画像")).toBeInTheDocument();
  expect(screen.getByText("质量").parentElement).toHaveTextContent("—");
  expect(screen.getByText("数据质量")).toBeInTheDocument();
  expect(screen.getByText("排名截至 2026-08-05 收盘 · 数据覆盖 75%")).toBeInTheDocument();
});
