import { useCallback, useEffect, useMemo, useState } from "react";
import type { DataAuthorityRequirement } from "../../api/contracts";
import type { ApiClient } from "../../api/client";
import { useApi } from "../../app/ApiProvider";

const providerNames: Record<string, string> = {
  alpaca_sip: "Alpaca SIP",
  massive_bars: "Massive Bars",
  twelve_data_bars: "Twelve Data Bars",
  alpaca_corporate_actions: "Alpaca Corporate Actions",
  massive_corporate_actions: "Massive Corporate Actions",
  nasdaq_trader: "Nasdaq Trader",
  sec_edgar: "SEC EDGAR",
  fdic_bankfind: "FDIC BankFind 历史季报",
  wikimedia_sp500: "Wikimedia S&P 500",
  us_treasury: "U.S. Treasury",
};

const permissionLabels: Record<string, string> = {
  live_decision: "当日决策",
  historical_backtest: "历史回测",
  raw_storage: "原始证据落盘",
  derived_storage: "衍生数据落盘",
};

function defaultExpiry(): string {
  const date = new Date();
  date.setUTCFullYear(date.getUTCFullYear() + 1);
  return date.toISOString().slice(0, 10);
}

export function DataAuthorityPanel({ client }: { client?: ApiClient } = {}) {
  const contextApi = useApi();
  const api = client ?? contextApi;
  const [items, setItems] = useState<DataAuthorityRequirement[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmed, setConfirmed] = useState<Record<string, boolean>>({});
  const [expiries, setExpiries] = useState<Record<string, string>>({});
  const expiry = useMemo(defaultExpiry, []);

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const response = await api.dataAuthorityRequirements(signal);
      if (!signal?.aborted) setItems(response.items);
    } catch (reason) {
      if (!signal?.aborted) setError(reason instanceof Error ? reason.message : "授权状态读取失败");
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [api]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    const reveal = () => {
      if (window.location.hash === "#fdic-bankfind") {
        document.getElementById("fdic-bankfind")?.scrollIntoView?.({ block: "start" });
      }
    };
    reveal();
    window.addEventListener("hashchange", reveal);
    return () => window.removeEventListener("hashchange", reveal);
  }, [items]);

  const refresh = async (ids: string[]) => {
    setBusy(ids.length === 1 ? ids[0] : "all");
    setError(null);
    setNotice(null);
    try {
      const response = await api.refreshDataAuthorityRequirements(ids);
      setItems((current) => {
        const updated = new Map(response.items.map((item) => [item.requirement_id, item]));
        return current.map((item) => updated.get(item.requirement_id) ?? item);
      });
      setConfirmed((current) => ({ ...current, ...Object.fromEntries(ids.map((id) => [id, false])) }));
      setNotice("官方条款已重新抓取，请核对校验和后再确认。 ");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "官方条款刷新失败");
    } finally {
      setBusy(null);
    }
  };

  const confirm = async (item: DataAuthorityRequirement) => {
    if (!item.document_checksum || !confirmed[item.requirement_id]) return;
    setBusy(item.requirement_id);
    setError(null);
    setNotice(null);
    try {
      const date = expiries[item.requirement_id] ?? item.confirmed_until?.slice(0, 10) ?? expiry;
      await api.confirmDataAuthority({
        requirement_id: item.requirement_id,
        document_checksum: item.document_checksum,
        expires_at: `${date}T23:59:59Z`,
        confirmed: true,
      });
      setConfirmed((current) => ({ ...current, [item.requirement_id]: false }));
      await load();
      setNotice(`${providerNames[item.provider] ?? item.provider} 已记录本机私有研究授权。`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "授权确认失败");
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="data-authority-panel" aria-labelledby="data-authority-title">
      <header className="section-heading">
        <div>
          <p className="section-kicker">FORMAL DATA AUTHORITY</p>
          <h2 id="data-authority-title">正式数据授权</h2>
        </div>
        <button type="button" className="secondary-button" disabled={busy !== null} onClick={() => void refresh([])}>
          刷新全部官方条款
        </button>
      </header>
      <p>八个正式来源逐项确认；SEC 原始申报和 FDIC 历史季报分别为可选授权，不会自动确认。系统在本机保留官方条款副本、校验和、授权范围与到期日，不展示凭据。</p>
      {loading ? <p role="status">正在读取授权要求…</p> : null}
      {error ? <p role="alert">{error}</p> : null}
      {notice ? <p role="status">{notice}</p> : null}
      <div className="data-authority-requirements">
        {items.map((item) => {
          const name = item.requirement_id === "sec_edgar/original_filing"
            ? "SEC EDGAR 原始申报"
            : providerNames[item.provider] ?? item.provider;
          const checked = confirmed[item.requirement_id] ?? false;
          return (
            <article
              key={item.requirement_id}
              id={item.requirement_id === "fdic_bankfind/bank_call_reports" ? "fdic-bankfind" : undefined}
              className="data-authority-requirement"
            >
              <div>
                <strong>{name}</strong>
                <small>{item.dataset}</small>
              </div>
              {item.requirement_id === "sec_edgar/original_filing" ? <p>可选授权 · 未授权前不会采集或保存原始申报，也不会启用依赖它的 v2 因子。</p> : null}
              {item.requirement_id === "fdic_bankfind/bank_call_reports" ? <p>可选授权 · FRC、SBNY 等非 SEC Companyfacts 报告银行需独立核验 FDIC 证书号、原始报表和公开时间；不能仅凭季末日期用于点时回测。未授权前不采集或保存季报。<a href="/settings/providers#ffiec-pws">配置 FFIEC PWS 令牌 →</a></p> : null}
              <p>{item.permissions.map((permission) => permissionLabels[permission] ?? permission).join(" · ")}</p>
              {item.confirmed_until ? (
                <p>已确认 · 有效期至 {item.confirmed_until.slice(0, 10)}</p>
              ) : item.requirement_id === "fdic_bankfind/bank_call_reports" ? <p>尚未确认 · 未授权前不会抓取或保存</p> : null}
              <p>
                校验和：<code>{item.document_checksum ? `${item.document_checksum.slice(0, 12)}…` : "尚未抓取"}</code>
                {item.captured_at ? ` · 抓取于 ${new Date(item.captured_at).toLocaleString("zh-CN")}` : ""}
              </p>
              <div className="data-authority-actions">
                <a href={item.terms_url} target="_blank" rel="noreferrer" aria-label={`查看 ${name} 官方条款`}>官方条款 ↗</a>
                <button type="button" disabled={busy !== null} onClick={() => void refresh([item.requirement_id])}>重新抓取</button>
                <label>
                  到期日
                  <input
                    type="date"
                    value={expiries[item.requirement_id] ?? item.confirmed_until?.slice(0, 10) ?? expiry}
                    onChange={(event) => setExpiries((current) => ({ ...current, [item.requirement_id]: event.target.value }))}
                  />
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={!item.document_checksum || busy !== null}
                    onChange={(event) => setConfirmed((current) => ({ ...current, [item.requirement_id]: event.target.checked }))}
                  />
                  我已阅读并确认 {name} 条款
                </label>
                <button
                  type="button"
                  className="primary-button"
                  disabled={!checked || !item.document_checksum || busy !== null}
                  onClick={() => void confirm(item)}
                >
                  确认此来源授权
                </button>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
