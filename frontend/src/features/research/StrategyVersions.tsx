import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../../app/ApiProvider";
import type {
  ResearchOverview,
  StrategyVersionDetail,
  StrategyVersionDiff,
  StrategyVersionSummary,
} from "../../api/contracts";
import { StrategyActivationSheet } from "./StrategyActivationSheet";

const STATUS_LABELS: Record<StrategyVersionSummary["status"], string> = {
  formal: "正式",
  reference: "参考基线",
  pending: "待处理",
  candidate: "候选",
  validating: "验证中",
  rejected: "已拒绝",
  shadow: "影子运行",
  paper_ready: "纸面就绪",
  retired: "已退役",
  rollback_pending: "等待回滚",
};

function formatTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "时间不可用";
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

export function StrategyVersions() {
  const api = useApi();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [items, setItems] = useState<StrategyVersionSummary[]>([]);
  const [active, setActive] = useState<ResearchOverview["active_strategy"] | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<StrategyVersionDetail | null>(null);
  const [diff, setDiff] = useState<StrategyVersionDiff | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [sheetMode, setSheetMode] = useState<"activate" | "rollback">("activate");
  const [completed, setCompleted] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

  const refresh = useCallback(() => setReload((value) => value + 1), []);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(false);
    void Promise.all([
      api.strategyVersions(50, undefined, controller.signal),
      api.researchOverview(controller.signal),
    ]).then(([page, overview]) => {
      if (controller.signal.aborted) return;
      setItems(page.items);
      setActive(overview.active_strategy);
      setSelectedId((current) => (
        current && page.items.some((item) => item.id === current)
          ? current
          : page.items.find((item) => item.activation_eligible)?.id
            ?? page.items.find((item) => item.id === overview.active_strategy.strategy_version_id)?.id
            ?? page.items[0]?.id
            ?? null
      ));
    }).catch(() => {
      if (!controller.signal.aborted) setError(true);
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [api, reload]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      setDiff(null);
      return undefined;
    }
    const controller = new AbortController();
    setDetail(null);
    setDiff(null);
    void api.strategyVersion(selectedId, controller.signal).then(async (nextDetail) => {
      let nextDiff: StrategyVersionDiff | null = null;
      if (selectedId !== active?.strategy_version_id) {
        try {
          nextDiff = await api.strategyVersionDiff(selectedId, controller.signal);
        } catch (reason) {
          if (controller.signal.aborted) return;
          void reason;
        }
      }
      if (controller.signal.aborted) return;
      setDetail(nextDetail);
      setDiff(nextDiff);
    }).catch(() => {
      if (!controller.signal.aborted) {
        setDetail(null);
        setDiff(null);
      }
    });
    return () => controller.abort();
  }, [active?.strategy_version_id, api, selectedId, reload]);

  const selected = items.find((item) => item.id === selectedId);
  const activeVersion = items.find((item) => item.id === active?.strategy_version_id);
  const closeSheet = () => {
    setSheetOpen(false);
    queueMicrotask(() => triggerRef.current?.focus());
  };

  return (
    <section className="research-domain" aria-labelledby="strategy-versions-title">
      <header className="research-domain-heading">
        <div><span>04 · VERSION GRAPH</span><h2 id="strategy-versions-title">策略版本</h2></div>
        <p>候选失败仍保留；只有完整固定证据和人工确认才能创建待生效请求。</p>
      </header>
      {loading ? <p className="research-loading">正在读取策略版本图</p> : null}
      {error ? <p className="research-inline-error" role="alert">策略版本暂时不可用。当前正式策略保持不变。</p> : null}
      {!loading && !error && items.length === 0 ? (
        <div className="research-empty-state"><h3>还没有策略版本</h3><p>策略版本形成后会显示在这里。</p></div>
      ) : null}
      {active ? (
        <p className="research-active-strategy">
          {activeVersion?.status === "reference" ? "当前参考基线" : "当前正式策略"} · <strong>{active.strategy_version_id}</strong>
        </p>
      ) : null}
      {items.length ? (
        <div className="strategy-version-workspace">
          <aside className="strategy-version-list" aria-label="策略版本列表">
            {items.map((item) => (
              <button
                key={item.id}
                type="button"
                aria-current={item.id === selectedId ? "true" : undefined}
                onClick={() => setSelectedId(item.id)}
              >
                <span className={`research-state state-${item.status}`}>{STATUS_LABELS[item.status]}</span>
                <strong>{item.id}</strong>
                <small>{item.target_size} 只 · {item.rebalance_rule}</small>
              </button>
            ))}
          </aside>
          <div className="strategy-version-detail">
            {selected && detail?.version.id === selected.id ? (
              <Fragment>
                <header className="strategy-version-detail-heading">
                  <div>
                    <span>{STATUS_LABELS[selected.status]}</span>
                    <h3>版本证据 · {selected.id}</h3>
                    <p>父版本 {selected.parent_version_id ?? "无"} · {formatTime(selected.created_at)}</p>
                  </div>
                  {selected.status === "reference" ? (
                    <span className="research-state state-reference">仅用于研究比较</span>
                  ) : selected.id === active?.strategy_version_id ? (
                    <button
                      ref={triggerRef}
                      type="button"
                      className="secondary-button"
                      disabled={!active.rollback_eligible}
                      onClick={() => {
                        setSheetMode("rollback");
                        setSheetOpen(true);
                      }}
                    >
                      申请回滚
                    </button>
                  ) : (
                    <button
                      ref={triggerRef}
                      type="button"
                      className="primary-button"
                      disabled={!detail.version.activation_eligible}
                      onClick={() => {
                        setSheetMode("activate");
                        setSheetOpen(true);
                      }}
                    >
                      申请启用
                    </button>
                  )}
                </header>
                {completed ? (
                  <p className="research-success-note">等待下一次 LIVE 刷新 · 请求 {completed}</p>
                ) : null}
                {detail.version.failure ? (
                  <p className="strategy-failure-copy">{detail.version.gates.find((gate) => gate.state === "failed")?.reason ?? detail.version.failure.message}</p>
                ) : null}
                <section aria-labelledby="strategy-factor-title">
                  <div className="research-section-title"><span>A</span><h4 id="strategy-factor-title">因子配方</h4></div>
                  <div className="strategy-factor-list">
                    {detail.factors.map((factor) => (
                      <article key={factor.factor_version_id}>
                        <strong>{factor.factor_version_id}</strong>
                        <span>{(factor.weight * 100).toFixed(1)}%</span>
                        <small>{factor.direction === 1 ? "正向" : "反向"}</small>
                      </article>
                    ))}
                  </div>
                </section>
                <section aria-labelledby="strategy-gate-title">
                  <div className="research-section-title"><span>B</span><h4 id="strategy-gate-title">晋级门槛</h4></div>
                  <div className="strategy-gate-list">
                    {detail.version.gates.map((gate) => (
                      <article key={gate.code}>
                        <span className={`gate-${gate.state}`}>{gate.state}</span>
                        <strong>{gate.code}</strong><p>{gate.reason}</p>
                      </article>
                    ))}
                    {!detail.version.gates.length ? <p>该版本尚无完整晋级门槛。</p> : null}
                  </div>
                </section>
                {diff ? (
                  <section aria-labelledby="strategy-diff-title">
                    <div className="research-section-title"><span>C</span><h4 id="strategy-diff-title">相对正式版本</h4></div>
                    <div className="strategy-diff-strip">
                      <span>股票数 {diff.target_size.formal} → {diff.target_size.candidate}</span>
                      <span>再平衡 {diff.rebalance_rule.formal} → {diff.rebalance_rule.candidate}</span>
                      <span>换手 {diff.turnover.formal.toFixed(3)} → {diff.turnover.candidate.toFixed(3)}</span>
                    </div>
                  </section>
                ) : null}
                <section aria-labelledby="strategy-events-title">
                  <div className="research-section-title"><span>D</span><h4 id="strategy-events-title">事件时间线</h4></div>
                  <ol className="strategy-event-timeline">
                    {detail.events.map((event) => (
                      <li key={event.id}>
                        <time dateTime={event.created_at}>{formatTime(event.created_at)}</time>
                        <strong>{event.event_type}</strong>
                        <span>{event.actor_type}{event.actor_id ? ` · ${event.actor_id}` : ""}</span>
                      </li>
                    ))}
                    {!detail.events.length ? <li>尚无版本事件。</li> : null}
                  </ol>
                </section>
              </Fragment>
            ) : <p className="research-loading">正在读取版本证据</p>}
          </div>
        </div>
      ) : null}
      {sheetOpen && selected ? (
        <StrategyActivationSheet
          mode={sheetMode}
          identity={sheetMode === "rollback" ? active?.activation_id ?? "" : selected.id}
          title={selected.id}
          warnings={sheetMode === "activate" ? selected.required_warnings : []}
          onClose={closeSheet}
          onCompleted={(resultId) => {
            setCompleted(resultId);
            refresh();
          }}
          onConflict={refresh}
        />
      ) : null}
    </section>
  );
}
