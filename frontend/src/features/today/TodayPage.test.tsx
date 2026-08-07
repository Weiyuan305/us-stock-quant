import { render, screen } from "@testing-library/react";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import { TodayPage } from "./TodayPage";

const client = {
  dataStatus: async () => ({ snapshot_id: "d1", mode: "demo", state: "fresh", latest_session: "2026-08-05", created_at: "now", provider: "demo", symbol_count: 60, partial_count: 1, exclusions: [], can_generate: true }),
  marketOverview: async () => ({ snapshot_id: "d1", session: "2026-08-05", regime: { score: 76, label: "risk_on", components: {}, explanations: {}, ten_year_yield: 4.1 }, indices: { SPY: 632, QQQ: 571, VIX: 16.2, TNX: 4.1 }, breadth: 0.68 }),
  latestScreening: async () => ({ id: "s1", snapshot_id: "d1", mode: "demo", session: "2026-08-05", strategy: "v1", eligible_count: 59, excluded_count: 1, created_at: "now", rows: [{ ticker: "AAPL", sector: "Technology", eligible: true, rank: 1, status: "candidate", total_score: 92, momentum_score: 95, quality_score: 91, value_score: 72, risk_score: 88, factor_coverage: 1, positive_drivers: ["动量 95", "质量 91"], risk_driver: "估值 72", exclusion_reasons: [] }] }),
  providerStatus: async () => ({ usage_tier: "personal_research", generated_at: "now", providers: [{ provider: "alpaca", role: "realtime_quotes", configured: false, state: "unconfigured", last_success_at: null, message: null, usage: {} }] }),
  quotes: async () => ({ quotes: [], generated_at: "now" }),
  alerts: async () => ({ alerts: [] }),
} as unknown as ApiClient;

it("prioritizes status regime decisions candidates risk and research", async () => {
  render(<ApiProvider client={client}><TodayPage /></ApiProvider>);

  await screen.findByText("市场环境");
  const content = document.body.textContent ?? "";
  const labels = ["数据已就绪", "市场环境", "今日动作", "优先候选", "实时监控", "组合风险", "最近研究"];
  for (const label of labels) expect(content).toContain(label);
  for (let index = 1; index < labels.length; index += 1) {
    expect(content.indexOf(labels[index - 1])).toBeLessThan(content.indexOf(labels[index]));
  }
  expect(screen.getByText("AAPL")).toBeInTheDocument();
});
