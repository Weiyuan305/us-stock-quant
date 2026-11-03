import type { ApiClient } from "../../api/client";
import { OperationsStatusPanel } from "./OperationsStatusPanel";
import { DataAuthorityPanel } from "./DataAuthorityPanel";

const moreDestinations = [
  {
    to: "/settings/providers",
    title: "本机设置",
    description: "配置自己的数据源、查看能力探测与后台任务。",
  },
  {
    to: "/news",
    title: "新闻事件",
    description: "查看影响持仓与候选股的重要新闻和时间线。",
  },
  {
    to: "/ai-research",
    title: "AI 投研",
    description: "使用多智能体框架分析单只股票的多维证据。",
  },
  {
    to: "#fdic-bankfind",
    title: "FDIC 历史季报授权",
    description: "直达下方的可选授权卡片，查看条款、校验和与确认状态。",
  },
] as const;

export function MorePage({ client }: { client?: ApiClient } = {}) {
  return (
    <main className="page-shell more-page" id="main-content" aria-labelledby="more-title">
      <header>
        <p className="eyebrow">MORE</p>
        <h1 id="more-title">更多</h1>
        <p className="lede">进入新闻事件中心或单股 AI 投研。</p>
      </header>
      <nav className="more-destinations" aria-label="更多功能">
        {moreDestinations.map((destination) => (
          <a key={destination.to} href={destination.to}>
            <span>
              <strong>{destination.title}</strong>
              <small>{destination.description}</small>
            </span>
            <span className="more-affordance" aria-hidden="true">›</span>
          </a>
        ))}
      </nav>
      <DataAuthorityPanel client={client} />
      <OperationsStatusPanel client={client} />
    </main>
  );
}
