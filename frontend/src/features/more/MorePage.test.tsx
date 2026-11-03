import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { MorePage } from "./MorePage";
import type { ApiClient } from "../../api/client";

it("renders settings and research navigation rows with truthful operations status", async () => {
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
  expect(links).toHaveLength(4);
  expect(links[0]).toHaveAttribute("href", "/settings/providers");
  expect(links[0]).toHaveTextContent("本机设置");
  expect(links[1]).toHaveAttribute("href", "/news");
  expect(links[2]).toHaveAttribute("href", "/ai-research");
  expect(links[3]).toHaveAttribute("href", "#fdic-bankfind");
  expect(links[3]).toHaveTextContent("FDIC 历史季报授权");
  expect(within(main).queryByText(/Automation|自动化/)).not.toBeInTheDocument();
  expect(await within(main).findByText("正式 VWAP 尚不可用")).toBeInTheDocument();
});
