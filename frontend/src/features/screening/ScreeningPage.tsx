import { useCallback, useEffect, useMemo, useState } from "react";
import { useApi } from "../../app/ApiProvider";
import { AppLink } from "../../app/App";
import { useRemote } from "../../api/useRemote";
import { useQuotes } from "../../api/useQuotes";
import { ErrorState, LoadingState } from "../../components/AsyncState";
import { LiveQuote } from "../../components/LiveQuote";
import { ScoreBar } from "../../components/ScoreBar";

function displayFactorScore(score: number | null) {
  return score === null ? "—" : Math.round(score);
}

export function ScreeningPage() {
  const api = useApi();
  const load = useCallback((signal: AbortSignal) => api.latestScreening(signal), [api]);
  const remote = useRemote(load, [load]);
  const realtime = useQuotes(remote.data?.rows.map((row) => row.ticker) ?? []);
  const initial = new URLSearchParams(window.location.search);
  const [search, setSearch] = useState(initial.get("q") ?? "");
  const [status, setStatus] = useState(initial.get("status") ?? "all");
  const [sector, setSector] = useState(initial.get("sector") ?? "all");
  const [sort, setSort] = useState(initial.get("sort") ?? "rank");

  useEffect(() => {
    const parameters = new URLSearchParams();
    if (search) parameters.set("q", search);
    if (status !== "all") parameters.set("status", status);
    if (sector !== "all") parameters.set("sector", sector);
    if (sort !== "rank") parameters.set("sort", sort);
    const query = parameters.toString();
    window.history.replaceState({}, "", `${window.location.pathname}${query ? `?${query}` : ""}`);
  }, [search, status, sector, sort]);

  const rows = useMemo(() => {
    if (!remote.data) return [];
    const filtered = remote.data.rows.filter((row) =>
      (!search || row.ticker.toLowerCase().includes(search.toLowerCase()))
      && (status === "all" || row.status === status)
      && (sector === "all" || row.sector === sector));
    return [...filtered].sort((left, right) => sort === "score"
      ? right.total_score - left.total_score || left.ticker.localeCompare(right.ticker)
      : (left.rank ?? 99_999) - (right.rank ?? 99_999) || left.ticker.localeCompare(right.ticker));
  }, [remote.data, search, sector, sort, status]);

  if (remote.loading) return <main className="page-shell"><LoadingState label="正在计算股票横截面" /></main>;
  if (remote.error || !remote.data) return <main className="page-shell"><ErrorState error={remote.error} retry={remote.reload} /></main>;
  const sectors = [...new Set(remote.data.rows.map((row) => row.sector))].sort();
  const screeningSession = remote.data.session;

  return (
    <main className="page-shell screening-page" id="main-content">
      <header className="page-heading split-heading"><div><p className="eyebrow">SCREEN · {remote.data.session}</p><h1>把 60 只股票，<br />缩成能解释的名单。</h1><p className="rank-cutoff">排名截至 {remote.data.session} 收盘 · 盘中报价不会改变顺序</p></div><div className="screen-summary"><strong>{remote.data.eligible_count}</strong><span>只通过资格过滤</span><small>{remote.data.excluded_count} 只因数据或流动性被排除</small></div></header>
      <div className="filter-bar">
        <label className="search-field"><span className="sr-only">搜索股票</span><input type="search" role="searchbox" placeholder="搜索代码" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
        <label><span>状态</span><select value={status} onChange={(event) => setStatus(event.target.value)}><option value="all">全部状态</option><option value="candidate">候选</option><option value="watch">观察</option><option value="outside">名单外</option><option value="excluded">已排除</option></select></label>
        <label><span>行业</span><select value={sector} onChange={(event) => setSector(event.target.value)}><option value="all">全部行业</option>{sectors.map((item) => <option key={item}>{item}</option>)}</select></label>
        <label><span>排序</span><select value={sort} onChange={(event) => setSort(event.target.value)}><option value="rank">综合排名</option><option value="score">综合得分</option></select></label>
        <span className="result-count">{rows.length} 条结果</span>
      </div>

      <div className="screening-table-wrap">
        <table className="screening-table">
          <thead><tr><th>排名</th><th>股票</th><th>状态</th><th>综合</th><th>动量</th><th>质量</th><th>估值</th><th>风险</th><th>盘中观察</th><th>主要解释</th></tr></thead>
          <tbody>{rows.map((row) => <tr key={row.ticker} className={!row.eligible ? "excluded-row" : ""}><td data-label="排名">{row.rank ? String(row.rank).padStart(2, "0") : "—"}</td><td data-label="股票"><AppLink to={`/stocks/${row.ticker}`} label={`${row.ticker} 股票详情`}><strong>{row.ticker}</strong><small>{row.sector}</small></AppLink></td><td data-label="状态"><span className={`status-chip chip-${row.status}`}>{row.status === "candidate" ? "候选" : row.status === "watch" ? "观察" : row.status === "outside" ? "名单外" : "已排除"}</span></td><td data-label="综合"><strong className="table-score">{row.eligible ? Math.round(row.total_score) : "—"}</strong></td><td data-label="动量">{row.eligible ? displayFactorScore(row.momentum_score) : "—"}</td><td data-label="质量">{row.eligible ? displayFactorScore(row.quality_score) : "—"}</td><td data-label="估值">{row.eligible ? displayFactorScore(row.value_score) : "—"}</td><td data-label="风险">{row.eligible ? displayFactorScore(row.risk_score) : "—"}</td><td data-label="盘中观察" className="intraday-cell"><LiveQuote quote={realtime.quotes[row.ticker] ?? null} referencePrice={row.reference_price} referenceSession={screeningSession} compact /></td><td data-label="解释"><span className="explanation-cell">{row.eligible ? row.positive_drivers.join(" · ") : row.exclusion_reasons.map((reason) => reason.message).join(" · ")}</span></td></tr>)}</tbody>
        </table>
      </div>
      {rows.length === 0 && <div className="inline-empty">没有符合当前筛选条件的股票。</div>}
      <section className="method-note"><div><p className="section-kicker">SCORING METHOD</p><h2>分数不是预测价格，<br />而是统一比较尺度。</h2></div><div className="method-bars"><ScoreBar label="动量" value={35} weight="总分权重 35%" /><ScoreBar label="质量" value={25} weight="总分权重 25%" /><ScoreBar label="估值" value={15} weight="总分权重 15%" /><ScoreBar label="风险" value={25} weight="总分权重 25%" /></div></section>
    </main>
  );
}
