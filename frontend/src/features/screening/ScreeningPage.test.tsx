import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import { ScreeningPage } from "./ScreeningPage";

const rows = [
  { ticker: "AAPL", sector: "Technology", eligible: true, rank: 1, status: "candidate", reference_price: 313.33, total_score: 92, momentum_score: 95, quality_score: 91, value_score: 72, risk_score: 88, factor_coverage: 1, positive_drivers: ["动量 95"], risk_driver: "估值 72", exclusion_reasons: [] },
  { ticker: "JPM", sector: "Financials", eligible: true, rank: 25, status: "watch", reference_price: 202.50, total_score: 70, momentum_score: 65, quality_score: 80, value_score: 82, risk_score: 61, factor_coverage: 1, positive_drivers: ["估值 82"], risk_driver: "风险 61", exclusion_reasons: [] },
  { ticker: "AEP", sector: "Utilities", eligible: true, rank: 26, status: "watch", reference_price: 110.25, total_score: 68, momentum_score: 62, quality_score: null, value_score: 74, risk_score: 69, factor_coverage: 0.75, positive_drivers: ["估值 74", "风险 69"], risk_driver: "动量 62", exclusion_reasons: [] },
  { ticker: "NEM", sector: "Materials", eligible: false, rank: null, status: "excluded", reference_price: 75.10, total_score: 0, momentum_score: 0, quality_score: 0, value_score: 0, risk_score: 0, factor_coverage: 0, positive_drivers: [], risk_driver: "", exclusion_reasons: [{ code: "blocked_price_data", message: "数据质量异常" }] },
];
const client = {
  latestScreening: async () => ({ id: "s1", snapshot_id: "d1", mode: "live", session: "2026-08-05", strategy: "v1", eligible_count: 3, excluded_count: 1, created_at: "now", rows }),
  providerStatus: async () => ({ usage_tier: "personal_research", generated_at: "now", providers: [{ provider: "alpaca", role: "realtime_quotes", configured: false, state: "unconfigured", last_success_at: null, message: null, usage: {} }] }),
  quotes: async () => ({ quotes: [], generated_at: "now" }),
  alerts: async () => ({ alerts: [] }),
} as unknown as ApiClient;

it("filters by search status and sector while preserving stock links", async () => {
  const user = userEvent.setup();
  render(<ApiProvider client={client}><ScreeningPage /></ApiProvider>);

  expect(await screen.findByRole("link", { name: /AAPL/ })).toHaveAttribute("href", "/stocks/AAPL");
  expect(screen.getByText("排名截至 2026-08-05 收盘 · 盘中报价不会改变顺序")).toBeInTheDocument();
  expect(screen.getByText("$313.33")).toBeInTheDocument();
  expect(screen.getAllByText("排名收盘")).toHaveLength(4);
  expect(screen.queryByText("不可用")).not.toBeInTheDocument();
  await user.type(screen.getByRole("searchbox"), "JPM");
  expect(screen.queryByText("AAPL")).not.toBeInTheDocument();
  expect(screen.getByText("JPM")).toBeInTheDocument();
  await user.clear(screen.getByRole("searchbox"));
  await user.type(screen.getByRole("searchbox"), "AEP");
  const aepRow = screen.getByText("AEP").closest("tr");
  expect(aepRow).not.toBeNull();
  expect(aepRow?.querySelector('[data-label="质量"]')).toHaveTextContent("—");
  await user.clear(screen.getByRole("searchbox"));
  await user.selectOptions(screen.getByLabelText("状态"), "excluded");
  expect(screen.getByText("数据质量异常")).toBeInTheDocument();
  expect(window.location.search).toContain("status=excluded");
});
