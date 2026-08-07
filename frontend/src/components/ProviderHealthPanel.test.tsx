import { render, screen } from "@testing-library/react";
import type { ProviderHealth } from "../api/contracts";
import { ProviderHealthPanel } from "./ProviderHealthPanel";

const providers: ProviderHealth[] = [
  {
    provider: "alpaca",
    role: "realtime_quotes",
    configured: true,
    state: "healthy",
    last_success_at: "2026-08-07T14:30:00Z",
    message: "IEX realtime feed",
    usage: { streaming_symbols: 18, streaming_limit: 30 },
  },
  {
    provider: "yahoo-finance",
    role: "daily_bars",
    configured: true,
    state: "healthy",
    last_success_at: "2026-08-07T14:30:00Z",
    message: "Active live snapshot",
    usage: {},
  },
  {
    provider: "sec-edgar",
    role: "fundamentals",
    configured: false,
    state: "unconfigured",
    last_success_at: null,
    message: "Add a declared SEC user agent to enable company facts",
    usage: {},
  },
];

it("shows source boundaries without rendering credential values", () => {
  render(
    <ProviderHealthPanel open providers={providers} onClose={() => undefined} />,
  );

  expect(screen.getByRole("dialog", { name: "数据源状态" })).toBeInTheDocument();
  expect(screen.getAllByText("已有成功数据")).toHaveLength(2);
  expect(screen.getByText("IEX 实时行情")).toBeInTheDocument();
  expect(screen.getByText("当前多来源快照正常")).toBeInTheDocument();
  expect(screen.getByText("配置说明：docs/operations.md")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Alpaca/ })).toHaveAttribute(
    "href",
    "https://alpaca.markets/",
  );
  expect(document.body.textContent).not.toMatch(/secret|api-key-value/i);
});

it("describes configured providers without data as pending instead of failed", () => {
  const pendingProviders: ProviderHealth[] = [
    {
      provider: "sec-edgar",
      role: "fundamentals",
      configured: true,
      state: "pending",
      last_success_at: null,
      message: "SEC user agent configured; no company facts recorded yet",
      usage: {},
    },
    {
      provider: "alpaca",
      role: "realtime_quotes",
      configured: true,
      state: "pending",
      last_success_at: null,
      message: "Credentials configured; no IEX quote recorded yet",
      usage: { streaming_symbols: 23, streaming_limit: 30 },
    },
  ];

  render(
    <ProviderHealthPanel open providers={pendingProviders} onClose={() => undefined} />,
  );

  expect(screen.getAllByText("尚无成功数据")).toHaveLength(2);
  expect(screen.getByText("SEC User-Agent 已配置，尚未记录公司基本面数据")).toBeInTheDocument();
  expect(screen.getByText("Alpaca 凭证已配置，尚未记录 IEX 行情")).toBeInTheDocument();
  expect(screen.getAllByText("系统尚未记录成功数据")).toHaveLength(2);
  expect(screen.queryByText("部分可用")).not.toBeInTheDocument();
  expect(screen.queryByText("暂不可用")).not.toBeInTheDocument();
  expect(screen.queryByText("IEX 实时行情已连接")).not.toBeInTheDocument();
});
