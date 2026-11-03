import { render, screen } from "@testing-library/react";
import type { DataAuthorityStatus, DataAuthorityStatusState } from "../api/contracts";
import { AuthorityStatusBanner } from "./AuthorityStatusBanner";

const base: DataAuthorityStatus = {
  state: "ready",
  active_snapshot_id: "live-1",
  as_of: "2026-08-28T12:00:00Z",
  latest_session: "2026-08-27",
  snapshot_age_seconds: 3600,
  progress: { completed: 12, total: 12, next_retry_at: null },
  blockers: [],
  sources: [],
};

const expected: Record<DataAuthorityStatusState, string> = {
  ready: "正式数据已就绪",
  partial: "正式数据部分就绪",
  using_last_qualified: "正在使用最近合格快照",
  license_missing: "需要确认数据使用条款",
  reauthorization_required: "数据授权需要重新确认",
  rate_limited: "数据源限流，已安排继续同步",
  bootstrap_in_progress: "正在构建正式历史数据",
  provider_unavailable: "数据源暂时无法连接",
  schema_changed: "数据格式已变化，需要重新校验",
  evidence_mismatch: "双源证据不一致，当前候选未发布",
  point_in_time_incomplete: "点时证据不完整，相关股票已隔离",
};

it.each(Object.entries(expected) as Array<[DataAuthorityStatusState, string]>) (
  "renders truthful copy for %s",
  (state, copy) => {
    render(<AuthorityStatusBanner status={{ ...base, state }} />);
    expect(screen.getByText(copy)).toBeInTheDocument();
  },
);

it("describes a rate limit as scheduled continuation and shows progress", () => {
  render(
    <AuthorityStatusBanner
      status={{
        ...base,
        state: "rate_limited",
        active_snapshot_id: null,
        progress: {
          completed: 7,
          total: 12,
          next_retry_at: "2026-08-28T12:05:00Z",
        },
      }}
    />,
  );

  expect(screen.getByText("7 / 12")).toBeInTheDocument();
  expect(screen.getByText("12 源正式证据")).toBeInTheDocument();
  expect(screen.getAllByText(/自动继续/)).toHaveLength(2);
  expect(document.body.textContent).not.toContain("不可用");
});
