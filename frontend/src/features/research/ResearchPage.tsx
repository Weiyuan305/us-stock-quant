import type { MouseEvent } from "react";
import { BacktestLab } from "./BacktestLab";
import { FactorDiscoveryBatches } from "./FactorDiscoveryBatches";
import { FactorLibrary } from "./FactorLibrary";
import { ResearchOverview } from "./ResearchOverview";
import {
  navigateResearchView,
  researchHref,
  type ResearchView,
  useResearchView,
} from "./researchRoute";
import { StrategyVersions } from "./StrategyVersions";

const VIEWS: ReadonlyArray<{ id: ResearchView; label: string }> = [
  { id: "overview", label: "研究总览" },
  { id: "batches", label: "因子发现" },
  { id: "factors", label: "因子库" },
  { id: "backtests", label: "回测实验" },
  { id: "versions", label: "策略版本" },
];

export function ResearchPage() {
  const view = useResearchView();
  const navigate = (event: MouseEvent<HTMLAnchorElement>, next: ResearchView) => {
    if (
      event.button !== 0
      || event.metaKey
      || event.ctrlKey
      || event.shiftKey
      || event.altKey
    ) return;
    event.preventDefault();
    navigateResearchView(next);
  };

  return (
    <main className="page-shell research-page research-workbench" id="main-content">
      <header className="research-workbench-header">
        <div>
          <p className="eyebrow">FACTOR RESEARCH · LIVE EVIDENCE</p>
          <h1>因子研究与策略晋级</h1>
          <p className="lede">
            Agent 只提出可验证假设；固定 Judge、点时数据、回测协议与人工确认共同决定正式版本。
          </p>
        </div>
        <span className="research-live-seal">LIVE · 不执行交易</span>
      </header>
      <nav className="research-workbench-tabs" aria-label="研究工作台">
        {VIEWS.map((item) => (
          <a
            key={item.id}
            href={researchHref(item.id)}
            aria-current={view === item.id ? "page" : undefined}
            onClick={(event) => navigate(event, item.id)}
          >
            {item.label}
          </a>
        ))}
      </nav>
      <div className="research-workbench-content">
        {view === "overview" ? <ResearchOverview /> : null}
        {view === "batches" ? <FactorDiscoveryBatches /> : null}
        {view === "factors" ? <FactorLibrary /> : null}
        {view === "backtests" ? <BacktestLab /> : null}
        {view === "versions" ? <StrategyVersions /> : null}
      </div>
    </main>
  );
}
