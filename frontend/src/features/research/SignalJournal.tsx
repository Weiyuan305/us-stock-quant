import type { SignalBatch } from "../../api/contracts";
import { AppLink } from "../../app/App";

function returnCopy(value: number | undefined) {
  return value === undefined ? "待观察" : `${value >= 0 ? "+" : ""}${(value * 100).toFixed(2)}%`;
}

const actionCopy: Record<SignalBatch["signals"][number]["action"], string> = {
  add: "研究候选",
  retain: "继续观察",
  review: "需要复核",
  cash: "保留现金",
};

export function SignalJournal({ batches }: { batches: SignalBatch[] }) {
  const batch = batches[0];
  return (
    <section className="priority-section research-section" aria-labelledby="journal-heading">
      <div className="section-heading"><div><p className="section-kicker">01 · SIGNAL JOURNAL</p><h2 id="journal-heading">信号日志</h2></div><div><p>生成后不可编辑或删除；未来收益与原始信号分开记录。</p><p className="compliance-note">研究记录，不是交易指令</p></div></div>
      {!batch ? <div className="empty-workspace compact"><h3>还没有价格策略信号批次</h3><p>每月最后一个完成交易日刷新后，系统会保存当时的数据快照、排名与参考价格。</p></div> : <>
        <div className="integrity-strip"><span><small>信号时间</small><strong>{batch.session}</strong></span><span><small>数据快照</small><code>{batch.snapshot_id}</code></span><span><small>策略</small><code>{batch.strategy}</code></span><span><small>参数校验</small><code title={batch.parameters_checksum}>{batch.parameters_checksum.slice(0, 12)}…</code></span></div>
        <div className="journal-list">
          {batch.signals.map((signal) => {
            const outcomes = new Map(signal.outcomes.map((outcome) => [outcome.horizon, outcome]));
            return <article className="journal-row" key={signal.id}>
              <div className="journal-rank"><small>RANK</small><strong>{String(signal.rank).padStart(2, "0")}</strong></div>
              <div className="journal-security"><AppLink to={`/stocks/${signal.ticker}`}>{signal.ticker}</AppLink><span className={`action-tag action-${signal.action}`}>{actionCopy[signal.action]}</span><p>{signal.reasons.join(" · ")}</p></div>
              <div className="outcome-grid" aria-label={`${signal.ticker} 后续收益`}>
                {([1, 5, 20] as const).map((horizon) => {
                  const outcome = outcomes.get(horizon);
                  const excess = outcome?.benchmark_return === null || outcome === undefined
                    ? undefined
                    : outcome.return_value - outcome.benchmark_return;
                  return <span key={horizon} className={outcome === undefined ? "pending" : outcome.return_value >= 0 ? "positive" : "negative"}>
                    <small>{horizon} 日</small>
                    <strong>{returnCopy(outcome?.return_value)}</strong>
                    {excess === undefined ? null : <small>较 SPY {returnCopy(excess)}</small>}
                  </span>;
                })}
              </div>
            </article>;
          })}
        </div>
      </>}
    </section>
  );
}
