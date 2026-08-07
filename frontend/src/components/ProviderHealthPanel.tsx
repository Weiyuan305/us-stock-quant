import { useEffect } from "react";
import type { ProviderHealth } from "../api/contracts";

const providerLinks: Record<string, string> = {
  alpaca: "https://alpaca.markets/",
  "twelve-data": "https://twelvedata.com/",
  "sec-edgar": "https://www.sec.gov/edgar/sec-api-documentation",
  "nasdaq-trader": "https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs",
  "us-treasury": "https://home.treasury.gov/resource-center/data-chart-center/interest-rates",
  "yahoo-finance": "https://finance.yahoo.com/",
};

const providerNames: Record<string, string> = {
  alpaca: "Alpaca",
  "twelve-data": "Twelve Data",
  "sec-edgar": "SEC EDGAR",
  "nasdaq-trader": "Nasdaq Trader",
  "us-treasury": "U.S. Treasury",
  "yahoo-finance": "Yahoo Finance",
};

const roleLabels: Record<string, string> = {
  realtime_quotes: "盘中实时报价",
  quote_fallback: "报价校验与回退",
  fundamentals: "公司基本面",
  universe: "股票上市状态",
  daily_bars: "日线价格",
  macro_rates: "利率与宏观",
};

const stateLabels = {
  healthy: "正常",
  degraded: "部分可用",
  unavailable: "暂不可用",
  unconfigured: "未配置",
} as const;

const messageLabels: Record<string, string> = {
  "Active live snapshot": "当前多来源快照正常",
  "No successful live snapshot is active yet": "尚无已完成的免费行情快照",
  "Add a declared SEC user agent": "填写 SEC User-Agent 后启用公司基本面",
  "Add a declared SEC user agent to enable company facts":
    "填写 SEC User-Agent 后启用公司基本面",
  "IEX realtime feed": "IEX 实时行情已连接",
  "Set Alpaca credentials to enable realtime quotes":
    "配置 Alpaca 后启用 IEX 实时行情",
  "Add a Twelve Data credential to enable quote fallback":
    "配置 Twelve Data 后启用备用报价",
};

function messageText(message: string | null): string {
  if (message === null) return "暂无状态说明";
  return messageLabels[message] ?? message;
}

function usageText(usage: Record<string, number>): string {
  if (usage.streaming_limit !== undefined) {
    return `${usage.streaming_symbols ?? 0} / ${usage.streaming_limit} 只实时订阅`;
  }
  if (usage.polling_symbols !== undefined) return `${usage.polling_symbols} 只回退观察`;
  return "按需使用";
}

export function ProviderHealthPanel({
  open,
  providers,
  onClose,
}: {
  open: boolean;
  providers: ProviderHealth[];
  onClose: () => void;
}) {
  useEffect(() => {
    if (!open) return;
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose, open]);

  if (!open) return null;
  return (
    <div className="provider-sheet-backdrop">
      <section
        className="provider-sheet"
        role="dialog"
        aria-modal="true"
        aria-label="数据源状态"
      >
        <header>
          <div>
            <h2>数据源状态</h2>
            <p>这里只显示连接边界和可用性，不读取或展示凭据。</p>
          </div>
          <button type="button" className="sheet-close" onClick={onClose} aria-label="关闭">
            <span aria-hidden="true">×</span>
          </button>
        </header>
        <div className="provider-list">
          {providers.map((provider) => (
            <article key={provider.provider} className={`provider-row provider-${provider.state}`}>
              <div className="provider-identity">
                <span className="provider-state-dot" aria-hidden="true" />
                <div>
                  <strong>{providerNames[provider.provider] ?? provider.provider}</strong>
                  <small>{roleLabels[provider.role] ?? provider.role}</small>
                </div>
              </div>
              <div className="provider-boundary">
                <span>{stateLabels[provider.state]}</span>
                <p>{messageText(provider.message)}</p>
              </div>
              <div className="provider-usage">
                <span>{usageText(provider.usage)}</span>
                <small>
                  {provider.last_success_at
                    ? `最近成功 ${new Date(provider.last_success_at).toLocaleString("zh-CN")}`
                    : "尚无成功记录"}
                </small>
              </div>
              <a
                href={providerLinks[provider.provider]}
                target="_blank"
                rel="noreferrer"
                aria-label={`打开 ${providerNames[provider.provider] ?? provider.provider} 官方网站`}
              >
                官方说明 <span aria-hidden="true">↗</span>
              </a>
            </article>
          ))}
        </div>
        <footer>
          <p>实时行情只用于盘中观察；筛选、排名和回测仍固定在每日快照。</p>
          <span>配置说明：docs/operations.md</span>
        </footer>
      </section>
    </div>
  );
}
