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
    provider: "alpaca-sip",
    role: "formal_primary_bars",
    configured: true,
    state: "healthy",
    last_success_at: "2026-08-07T14:30:00Z",
    message: "Verified in the active formal live snapshot",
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
  expect(screen.getByText("当前正式 LIVE 快照已验证")).toBeInTheDocument();
  expect(screen.getByText("正式股票日线主证据")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Alpaca SIP/ })).toHaveAttribute(
    "href",
    "https://docs.alpaca.markets/docs/about-market-data-api",
  );
  expect(screen.getByRole("link", { name: /管理数据源/ })).toHaveAttribute(
    "href",
    "/settings/providers",
  );
  expect(screen.getByRole("link", { name: "打开 Alpaca 官方网站" })).toHaveAttribute(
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

it("explains Finnhub overflow and Massive close validation", () => {
  const coverageProviders: ProviderHealth[] = [
    {
      provider: "finnhub",
      role: "realtime_quote_overflow",
      configured: true,
      state: "healthy",
      last_success_at: "2026-08-07T14:30:00Z",
      message: "Finnhub realtime quote received",
      usage: { streaming_symbols: 30, streaming_limit: 50 },
    },
    {
      provider: "massive",
      role: "legacy_diagnostic",
      configured: true,
      state: "healthy",
      last_success_at: "2026-08-07T21:00:00Z",
      message: "Massive close validation is active in the live snapshot",
      usage: {},
    },
  ];

  render(
    <ProviderHealthPanel open providers={coverageProviders} onClose={() => undefined} />,
  );

  expect(screen.getByRole("link", { name: /Finnhub/ })).toHaveAttribute(
    "href",
    "https://finnhub.io/",
  );
  expect(screen.getByRole("link", { name: /Massive/ })).toHaveAttribute(
    "href",
    "https://massive.com/",
  );
  expect(screen.getByText("溢出实时行情")).toBeInTheDocument();
  expect(screen.getByText("旧快照诊断（不进入新正式链路）")).toBeInTheDocument();
  expect(screen.getByText("已收到 Finnhub 实时行情")).toBeInTheDocument();
  expect(screen.getByText("当前实时快照已使用 Massive 收盘校验")).toBeInTheDocument();
});

it("describes Twelve Data as historical verification rather than quote fallback", () => {
  const historyProviders: ProviderHealth[] = [
    {
      provider: "twelve-data",
      role: "formal_secondary_bars",
      configured: true,
      state: "healthy",
      last_success_at: "2026-08-28T20:00:00Z",
      message: "Verified in the active formal live snapshot",
      usage: { bootstrap_symbols: 60 },
    },
  ];

  render(
    <ProviderHealthPanel open providers={historyProviders} onClose={() => undefined} />,
  );

  expect(screen.getByText("正式股票日线独立核验")).toBeInTheDocument();
  expect(screen.getByText("60 只历史核验")).toBeInTheDocument();
  expect(screen.queryByText(/备用报价|回退观察/)).not.toBeInTheDocument();
});
