import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import { ScreeningPage } from "./ScreeningPage";

const rows = [
  { ticker: "AAPL", sector: "Technology", eligible: true, rank: 1, status: "candidate", total_score: 92, momentum_score: 95, quality_score: 91, value_score: 72, risk_score: 88, factor_coverage: 1, positive_drivers: ["动量 95"], risk_driver: "估值 72", exclusion_reasons: [] },
  { ticker: "JPM", sector: "Financials", eligible: true, rank: 25, status: "watch", total_score: 70, momentum_score: 65, quality_score: 80, value_score: 82, risk_score: 61, factor_coverage: 1, positive_drivers: ["估值 82"], risk_driver: "风险 61", exclusion_reasons: [] },
  { ticker: "NEM", sector: "Materials", eligible: false, rank: null, status: "excluded", total_score: 0, momentum_score: 0, quality_score: 0, value_score: 0, risk_score: 0, factor_coverage: 0, positive_drivers: [], risk_driver: "", exclusion_reasons: [{ code: "blocked_price_data", message: "数据质量异常" }] },
];
const client = { latestScreening: async () => ({ id: "s1", snapshot_id: "d1", mode: "demo", session: "2026-08-05", strategy: "v1", eligible_count: 2, excluded_count: 1, created_at: "now", rows }) } as unknown as ApiClient;

it("filters by search status and sector while preserving stock links", async () => {
  const user = userEvent.setup();
  render(<ApiProvider client={client}><ScreeningPage /></ApiProvider>);

  expect(await screen.findByRole("link", { name: /AAPL/ })).toHaveAttribute("href", "/stocks/AAPL");
  await user.type(screen.getByRole("searchbox"), "JPM");
  expect(screen.queryByText("AAPL")).not.toBeInTheDocument();
  expect(screen.getByText("JPM")).toBeInTheDocument();
  await user.clear(screen.getByRole("searchbox"));
  await user.selectOptions(screen.getByLabelText("状态"), "excluded");
  expect(screen.getByText("数据质量异常")).toBeInTheDocument();
  expect(window.location.search).toContain("status=excluded");
});

