import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { MorePage } from "./MorePage";
import type { ApiClient } from "../../api/client";

it("renders exactly two semantic navigation rows and truthful operations status", async () => {
  const client = {
    operationsStatus: async () => ({
      service: "running", runner: "idle", last_completed_session: null, current_run: null,
      next_due_at: "2026-08-24T20:30:00+00:00",
      evidence: { state: "unavailable", sip: "unavailable", corporate_actions: "unavailable", sec: "unavailable", latest_receipt_at: null },
      backup: { state: "unavailable", latest_backup_id: null, last_verified_at: null },
      maturity: { monthly_observations: 0, monthly_required: 20, shadow_sessions: 0, shadow_required: 63 },
      limitations: ["sip_evidence_unavailable", "corporate_action_evidence_unavailable", "sec_evidence_unavailable", "backup_unavailable", "observations_immature"],
      generated_at: "2026-08-24T13:00:00+00:00",
    }),
  } as ApiClient;
  render(<MorePage client={client} />);

  const main = screen.getByRole("main", { name: "更多" });
  expect(main).toHaveAttribute("id", "main-content");
  expect(within(main).getByRole("heading", { name: "更多" })).toBeInTheDocument();
  const links = within(main).getAllByRole("link");
  expect(links).toHaveLength(2);
  expect(links[0]).toHaveAttribute("href", "/news");
  expect(links[0]).toHaveTextContent("新闻事件");
  expect(links[0]).toHaveTextContent("查看影响持仓与候选股的重要新闻和时间线。");
  expect(links[1]).toHaveAttribute("href", "/ai-research");
  expect(links[1]).toHaveTextContent("AI 投研");
  expect(links[1]).toHaveTextContent("使用多智能体框架分析单只股票的多维证据。");
  expect(within(main).queryByText(/Automation|自动化/)).not.toBeInTheDocument();
  expect(await within(main).findByText("正式 VWAP 尚不可用")).toBeInTheDocument();
});
