import { useEffect, useState } from "react";
import type { Experiment, ResearchNote } from "../../api/contracts";

function numberMetric(value: unknown, percent = false) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return percent ? `${(value * 100).toFixed(1)}%` : value.toFixed(2);
}

function nested(metrics: Record<string, unknown>, group: string, key: string) {
  const section = metrics[group];
  return typeof section === "object" && section !== null ? (section as Record<string, unknown>)[key] : undefined;
}

export function ExperimentLedger({ experiments, notes, onAddNote }: {
  experiments: Experiment[];
  notes: ResearchNote[];
  onAddNote: (experimentId: string, content: string) => Promise<ResearchNote>;
}) {
  const experiment = experiments[0];
  const [note, setNote] = useState("");
  const [displayedNotes, setDisplayedNotes] = useState(notes);
  const [adding, setAdding] = useState(false);

  useEffect(() => setDisplayedNotes(notes), [notes]);

  if (!experiment) return <section className="priority-section research-section"><div className="section-heading"><div><p className="section-kicker">02 · EXPERIMENT LEDGER</p><h2>实验账本</h2></div></div><div className="empty-workspace compact"><h3>还没有实验清单</h3><p>运行价格基线后会生成不可变实验记录。</p></div></section>;

  const addNote = async () => {
    const value = note.trim();
    if (!value || adding) return;
    setAdding(true);
    try {
      const created = await onAddNote(experiment.id, value);
      setDisplayedNotes((current) => [...current, created]);
      setNote("");
    } finally { setAdding(false); }
  };

  return (
    <section className="priority-section research-section" aria-labelledby="ledger-heading">
      <div className="section-heading"><div><p className="section-kicker">02 · EXPERIMENT LEDGER</p><h2 id="ledger-heading">实验账本</h2></div><p>清单锁定，备注单独追加。</p></div>
      <article className="experiment-card">
        <header><div><span className="action-tag action-retain">IMMUTABLE</span><h3>{experiment.name}</h3><p>{new Date(experiment.created_at).toLocaleString("zh-CN")}</p></div><button type="button" className="copy-button" onClick={() => navigator.clipboard?.writeText(experiment.checksum)}>复制校验值</button></header>
        <div className="manifest-grid">
          <span><small>完整性校验</small><code title={experiment.checksum}>{experiment.checksum}</code></span>
          <span><small>Git 提交</small><code>{experiment.git_commit}</code></span>
          <span><small>数据快照</small><code>{experiment.snapshot_id}</code></span>
          <span><small>参数</small><code>{JSON.stringify(experiment.parameters)}</code></span>
        </div>
        <div className="split-metrics">
          <div><small>开发集 · 2021 年及以前</small><strong>{numberMetric(nested(experiment.metrics, "development", "cagr"), true)}</strong><span>年化收益 · Sharpe {numberMetric(nested(experiment.metrics, "development", "sharpe"))}</span></div>
          <div><small>样本外 · 2022 年以后</small><strong>{numberMetric(nested(experiment.metrics, "holdout", "cagr"), true)}</strong><span>年化收益 · Sharpe {numberMetric(nested(experiment.metrics, "holdout", "sharpe"))}</span></div>
        </div>
        <div className="research-notes"><h4>研究备注（与实验清单分离）</h4>{displayedNotes.map((item) => <p key={item.id}>{item.content}<small>{new Date(item.created_at).toLocaleString("zh-CN")}</small></p>)}<div><input aria-label="实验备注" placeholder="记录判断、疑问或下一步…" value={note} onChange={(event) => setNote(event.target.value)} /><button type="button" disabled={adding} onClick={addNote}>{adding ? "追加中…" : "追加备注"}</button></div><small>备注只允许追加，不会改变实验参数、结果或校验值。</small></div>
      </article>
    </section>
  );
}
