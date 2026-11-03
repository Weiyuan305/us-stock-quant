import { useEffect, useState } from "react";
import { useApi } from "../../app/ApiProvider";
import { ApiError } from "../../api/client";
import type {
  BacktestScenario,
  CapitalReadiness,
  StrategyVersionDetail,
  StrategyVersionDiff,
} from "../../api/contracts";

const SCENARIO_LABELS: Record<BacktestScenario["code"], string> = {
  base_open: "基础·次日开盘",
  cost_30: "30 bps 成本",
  cost_50: "50 bps 压力",
  next_vwap: "次日 VWAP",
  delay_one_session: "延迟一交易日",
};

function number(value: number | null, digits = 3): string {
  return value === null ? "—" : value.toFixed(digits);
}

function percent(value: number | null): string {
  return value === null ? "—" : `${(value * 100).toFixed(2)}%`;
}

export function BacktestLab() {
  const api = useApi();
  const [detail, setDetail] = useState<StrategyVersionDetail | null>(null);
  const [diff, setDiff] = useState<StrategyVersionDiff | null>(null);
  const [capital, setCapital] = useState<CapitalReadiness | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<"stale" | "failed" | null>(null);
  const [empty, setEmpty] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setEmpty(false);
    void api.strategyVersions(50, undefined, controller.signal).then(async (page) => {
      const candidate = page.items.find((item) => !["formal", "reference"].includes(item.status) && item.backtest_id)
        ?? page.items.find((item) => !["formal", "reference"].includes(item.status));
      if (!candidate) {
        if (!controller.signal.aborted) setEmpty(true);
        return;
      }
      const [nextDetail, nextDiff, nextCapital] = await Promise.all([
        api.strategyVersion(candidate.id, controller.signal),
        api.strategyVersionDiff(candidate.id, controller.signal),
        api.capitalReadiness(candidate.id, controller.signal),
      ]);
      if (controller.signal.aborted) return;
      setDetail(nextDetail);
      setDiff(nextDiff);
      setCapital(nextCapital);
    }).catch((reason: unknown) => {
      if (controller.signal.aborted) return;
      setError(reason instanceof ApiError && reason.code === "stale_evidence" ? "stale" : "failed");
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [api]);

  const metrics = detail?.metrics ?? null;
  return (
    <section className="research-domain" aria-labelledby="backtest-lab-title">
      <header className="research-domain-heading">
        <div><span>03 · FIXED PROTOCOL</span><h2 id="backtest-lab-title">回测实验</h2></div>
        <p>五个固定场景、五段 walk-forward 与最终留出区间使用同一权威输入。</p>
      </header>
      {loading ? <p className="research-loading">正在读取固定回测证据</p> : null}
      {error === "stale" ? (
        <p className="research-inline-error" role="alert">
          证据已过期，请刷新 LIVE 数据后重新运行固定回测。旧结果不会被冒充为当前证据。
        </p>
      ) : null}
      {error === "failed" ? (
        <p className="research-inline-error" role="alert">
          回测证据暂时不可用。当前正式策略和历史结果保持不变。
        </p>
      ) : null}
      {empty ? (
        <div className="research-empty-state"><h3>还没有候选策略回测</h3><p>候选编译完成后会进入固定场景协议。</p></div>
      ) : null}
      {detail && diff ? (
        <div className="backtest-workspace">
          <section className={`backtest-shadow-gate ${capital?.ready ? "is-ready" : "is-waiting"}`} aria-label="影子观察硬门槛">
            <div><span>自动回测已绑定</span><strong>{detail.version.backtest_id ?? "回测权威缺失"}</strong></div>
            <div><span>影子观察</span><strong>{capital ? `${capital.metrics.shadow_observations} 次 / ${capital.metrics.shadow_sessions} 个交易日` : "尚未生成资本评估"}</strong></div>
            <div><span>激活门槛</span><strong>{capital?.ready ? "paper_ready，可申请人工激活" : "未达到硬门槛，不能激活"}</strong></div>
            {capital ? <small>{capital.gates.filter((gate) => ["shadow_observations", "shadow_duration", "shadow_tracking_error"].includes(gate.code) && !gate.passed).map((gate) => `${gate.code}: ${String(gate.actual)} / ${String(gate.required)}`).join("；") || "影子门槛全部通过"}</small> : null}
          </section>
          <section className="backtest-comparison" aria-labelledby="backtest-comparison-title">
            <div className="research-section-title"><span>A</span><h3 id="backtest-comparison-title">正式 / 候选参数</h3></div>
            <dl>
              <div><dt>股票数量</dt><dd>正式 {diff.target_size.formal} · 候选 {diff.target_size.candidate}</dd></div>
              <div><dt>再平衡</dt><dd>正式 {diff.rebalance_rule.formal} · 候选 {diff.rebalance_rule.candidate}</dd></div>
              <div><dt>候选现金</dt><dd>{percent(diff.cash.candidate)}</dd></div>
              <div><dt>候选换手</dt><dd>{percent(diff.turnover.candidate)}</dd></div>
              <div><dt>证据</dt><dd><code>{diff.evidence_checksum.slice(0, 12)}…</code></dd></div>
            </dl>
          </section>
          <section className="backtest-metric-strip" aria-label="晋级指标">
            <div><span>留出 Sharpe</span><strong>{number(metrics?.holdout_sharpe ?? null)}</strong></div>
            <div><span>Sharpe 增益</span><strong>{number(metrics?.holdout_sharpe_gain ?? null)}</strong></div>
            <div><span>净收益增益</span><strong>{percent(metrics?.holdout_net_return_gain ?? null)}</strong></div>
            <div data-testid="drawdown-degradation"><span>回撤恶化</span><strong>{percent(metrics?.drawdown_degradation ?? null)}</strong></div>
            <div><span>DSR 概率</span><strong>{percent(metrics?.deflated_sharpe_probability ?? null)}</strong></div>
          </section>
          <div className="backtest-scenario-scroll">
            <table className="backtest-scenario-table" aria-label="固定回测场景">
              <thead><tr><th>场景</th><th>状态</th><th>5 段</th><th>最终留出</th><th>原因</th></tr></thead>
              <tbody>
                {detail.scenarios.map((scenario) => (
                  <tr key={scenario.code}>
                    <th scope="row">{SCENARIO_LABELS[scenario.code]}</th>
                    <td><span className={`research-state scenario-${scenario.status}`}>{scenario.status === "completed" ? "完整" : "不可用"}</span></td>
                    <td>{scenario.fold_checksums.length} / 5</td>
                    <td><code>{scenario.holdout_checksum.slice(0, 8)}…</code></td>
                    <td>{scenario.reason_code ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <section className="backtest-factor-diff" aria-labelledby="factor-diff-title">
            <div className="research-section-title"><span>B</span><h3 id="factor-diff-title">因子与持仓差异</h3></div>
            <div className="backtest-diff-grid">
              {diff.factor_changes.map((change) => (
                <article key={change.factor_version_id}>
                  <strong>{change.factor_version_id}</strong>
                  <span>权重 {number(change.formal_weight)} → {number(change.candidate_weight)}</span>
                  <span>方向 {change.formal_direction ?? "—"} → {change.candidate_direction ?? "—"}</span>
                </article>
              ))}
              {!diff.factor_changes.length ? <p>正式与候选的因子配置没有差异。</p> : null}
            </div>
          </section>
        </div>
      ) : null}
    </section>
  );
}
