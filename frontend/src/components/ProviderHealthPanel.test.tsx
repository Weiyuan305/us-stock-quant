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
  expect(screen.getByText("IEX 实时行情已连接")).toBeInTheDocument();
  expect(screen.getByText("当前多来源快照正常")).toBeInTheDocument();
  expect(screen.getByText("配置说明：docs/operations.md")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Alpaca/ })).toHaveAttribute(
    "href",
    "https://alpaca.markets/",
  );
  expect(document.body.textContent).not.toMatch(/secret|api-key-value/i);
});
