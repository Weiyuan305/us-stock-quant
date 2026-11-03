import { useEffect } from "react";
import type { ProviderHealth } from "../api/contracts";

const providerLinks: Record<string, string> = {
  alpaca: "https://alpaca.markets/",
  finnhub: "https://finnhub.io/",
  massive: "https://massive.com/",
  "twelve-data": "https://twelvedata.com/",
  "sec-edgar": "https://www.sec.gov/edgar/sec-api-documentation",
  "nasdaq-trader": "https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs",
  "alpaca-sip": "https://docs.alpaca.markets/docs/about-market-data-api",
  "massive-bars": "https://massive.com/docs/rest/stocks/aggregates",
  "cboe-indices": "https://www.cboe.com/tradable_products/vix/vix_historical_data/",
  "federal-reserve-fred": "https://fred.stlouisfed.org/series/DGS10",
  "alpaca-corporate-actions": "https://docs.alpaca.markets/docs/corporate-actions-api",
  "massive-corporate-actions": "https://massive.com/docs/rest/stocks/corporate-actions/dividends",
  "wikimedia-sp500": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
  "us-treasury": "https://home.treasury.gov/treasury-daily-interest-rate-xml-feed",
};

const providerNames: Record<string, string> = {
  alpaca: "Alpaca",
  finnhub: "Finnhub",
  massive: "Massive",
  "twelve-data": "Twelve Data",
  "sec-edgar": "SEC EDGAR",
  "nasdaq-trader": "Nasdaq Trader",
  "alpaca-sip": "Alpaca SIP",
  "massive-bars": "Massive 股票日线",
  "cboe-indices": "CBOE 指数",
  "federal-reserve-fred": "Federal Reserve FRED",
  "alpaca-corporate-actions": "Alpaca 公司行动",
  "massive-corporate-actions": "Massive 公司行动核验",
  "wikimedia-sp500": "Wikimedia S&P 500 历史成分",
  "us-treasury": "美国财政部",
};

const roleLabels: Record<string, string> = {
  realtime_quotes: "盘中实时报价",
  realtime_quote_overflow: "溢出实时行情",
  legacy_diagnostic: "旧快照诊断（不进入新正式链路）",
  fundamentals: "公司基本面",
  universe: "股票上市状态",
  listings: "股票上市状态",
  formal_primary_bars: "正式股票日线主证据",
  formal_secondary_bars: "正式股票日线独立核验",
  corporate_actions: "公司行动点时证据",
  corporate_actions_verification: "公司行动独立核验",
  historical_universe: "历史成分股点时证据",
  macro_rates: "利率与宏观",
};

const stateLabels = {
  healthy: "已有成功数据",
  pending: "尚无成功数据",
  degraded: "部分数据可用",
  unavailable: "当前无可用数据",
  unconfigured: "未配置",
} as const;

const messageLabels: Record<string, string> = {
  "Active live snapshot": "当前多来源快照正常",
  "No successful live snapshot is active yet": "尚无已完成的免费行情快照",
  "Verified in the active formal live snapshot": "当前正式 LIVE 快照已验证",
  "Configured; no verified formal live snapshot is active yet":
    "来源已配置，但尚无通过权威校验的正式 LIVE 快照",
  "Verified in the active LIVE snapshot": "当前 LIVE 快照已验证",
  "Configured; no verified LIVE snapshot is active yet":
    "来源已配置，但尚无通过校验的 LIVE 快照",
  "Required credentials are not configured": "正式数据凭据尚未配置",
  "Add a declared SEC user agent": "填写 SEC User-Agent 后启用公司基本面",
  "Add a declared SEC user agent to enable company facts":
    "填写 SEC User-Agent 后启用公司基本面",
  "IEX realtime feed": "IEX 实时行情",
  "Set Alpaca credentials to enable realtime quotes":
    "配置 Alpaca 后启用 IEX 实时行情",
  "SEC company facts available in active snapshot":
    "当前快照已包含 SEC 公司基本面数据",
  "SEC user agent configured; no company facts recorded yet":
    "SEC User-Agent 已配置，尚未记录公司基本面数据",
  "Live IEX quote received": "已收到 Alpaca IEX 行情",
  "Credentials configured; no IEX quote recorded yet":
    "Alpaca 凭证已配置，尚未记录 IEX 行情",
  "Finnhub realtime quote received": "已收到 Finnhub 实时行情",
  "Add a Finnhub credential to enable overflow realtime quotes":
    "配置 Finnhub 后启用溢出实时行情",
  "Credential configured; no Finnhub quote recorded yet":
    "Finnhub 密钥已配置，尚未记录实时行情",
  "Massive close validation is active in the live snapshot":
    "当前实时快照已使用 Massive 收盘校验",
  "Add a Massive credential to enable grouped close validation":
    "配置 Massive 后启用批量收盘校验",
  "Credential configured; no Massive close validation recorded yet":
    "Massive 密钥已配置，尚未记录收盘校验",
};

function messageText(message: string | null): string {
  if (message === null) return "暂无状态说明";
  return messageLabels[message] ?? message;
}

function usageText(usage: Record<string, number>): string {
  if (usage.streaming_limit !== undefined) {
    return `${usage.streaming_symbols ?? 0} / ${usage.streaming_limit} 只实时订阅`;
  }
  if (usage.bootstrap_symbols !== undefined) return `${usage.bootstrap_symbols} 只历史核验`;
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
            <p>分别显示配置状态与成功数据记录，不读取或展示凭据。</p>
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
                    : "系统尚未记录成功数据"}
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
          <a href="/settings/providers">管理数据源与真实能力测试 →</a>
        </footer>
      </section>
    </div>
  );
}
