import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../../app/ApiProvider";
import type {
  CapitalReadiness,
  CapitalReadinessState,
  CapitalWarning,
  QlibReason,
  QlibValidationStatus,
} from "../../api/contracts";

interface CapitalAuthority {
  strategy_version_id: string;
  context_snapshot_id: string;
}

const STATE_LABELS: Readonly<Record<CapitalReadinessState, string>> = {
  blocked: "资本参考未就绪",
  historically_qualified: "历史验证通过，尚未完成前瞻观察",
  shadow_observing: "前瞻影子观察中",
  capital_reference_ready: "资本参考就绪",
};

const WARNING_LABELS: Readonly<Record<CapitalWarning, string>> = {
  missing_delisted_prices: "退市证券历史价格证据不完整",
  missing_corporate_actions: "公司行动证据不完整",
  missing_authoritative_vwap: "缺少可核验的真实 VWAP",
  insufficient_shadow_history: "前瞻影子记录尚未达到最低周期",
  execution_model_uncalibrated: "真实成交样本不足，成本模型尚未校准",
  provider_license_unverified: "数据许可尚无机器可验证凭据",
};

const GATE_LABELS: Readonly<Record<string, string>> = {
  live_only: "仅使用 LIVE 权威数据",
  historical_promotion: "固定历史晋级协议",
  authoritative_data: "数据与时间点权威",
  qlib_baselines: "Qlib 线性与 LightGBM 基线",
  qlib_incremental_rank_ic: "相对 Alpha158 的增量 Rank IC",
  qlib_seed_stability: "20 个固定种子稳定性",
  deflated_sharpe: "去膨胀夏普",
  backtest_overfitting: "组合回测过拟合概率",
  execution_calibration: "真实成交成本校准",
  stress_tests: "熊市与高波动压力测试",
  shadow_observations: "前瞻影子观测数量",
  shadow_duration: "前瞻影子持续时间",
  shadow_tracking_error: "影子信号跟踪误差",
  unresolved_warnings: "未解决证据警告",
};

const QLIB_STATUS_LABELS: Readonly<Record<string, string>> = {
  not_run: "未运行",
  completed: "已完成",
  unavailable: "证据不可用",
  failed: "执行失败",
};

const QLIB_REASON_LABELS: Readonly<Record<QlibReason, string>> = {
  qlib_not_installed: "本机未安装固定版本 Qlib",
  qlib_worker_failed: "Qlib 子进程执行失败",
  qlib_worker_timeout: "Qlib 子进程超过固定时限",
  qlib_result_invalid: "Qlib 输出未通过严格校验",
  authoritative_vwap_unavailable: "缺少可核验的真实 VWAP",
  corporate_action_evidence_unavailable: "缺少完整公司行动证据",
  insufficient_qlib_history: "历史交易日不足以完成固定训练/验证/测试切分",
};

function formatMetric(value: number | null, digits = 3): string {
  return value === null ? "未取得" : value.toFixed(digits);
}

function formatPercent(value: number | null): string {
  return value === null ? "未取得" : `${(value * 100).toFixed(1)}%`;
}

export function CapitalReferencePanel({ authority }: { authority: CapitalAuthority | null }) {
  const api = useApi();
  const [assessment, setAssessment] = useState<CapitalReadiness | null>(null);
  const [qlib, setQlib] = useState<QlibValidationStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [working, setWorking] = useState<"qlib" | "assess" | "execution" | "license" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [savedExecution, setSavedExecution] = useState<string | null>(null);
  const [signalId, setSignalId] = useState("");
  const [executedAt, setExecutedAt] = useState("");
  const [shares, setShares] = useState("");
  const [fillPrice, setFillPrice] = useState("");
  const [fees, setFees] = useState("0");
  const [licenseProvider, setLicenseProvider] = useState("");
  const [licenseUrl, setLicenseUrl] = useState("");
  const [licenseChecksum, setLicenseChecksum] = useState("");
  const [licenseExpiry, setLicenseExpiry] = useState("");
  const [licenseConfirmed, setLicenseConfirmed] = useState(false);

  const load = useCallback(async (signal?: AbortSignal) => {
    if (authority === null) return;
    setLoading(true);
    setError(null);
    try {
      const [nextAssessment, nextQlib] = await Promise.all([
        api.capitalReadiness(authority.strategy_version_id, signal),
        api.qlibValidationStatus(authority.strategy_version_id, signal),
      ]);
      if (signal?.aborted) return;
      setAssessment(nextAssessment);
      setQlib(nextQlib);
    } catch (reason) {
      if (!(reason instanceof DOMException && reason.name === "AbortError")) {
        setError("资本参考证据读取失败；既有正式策略与历史证据没有改变。");
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [api, authority]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const run = async (kind: "qlib" | "assess") => {
    if (authority === null) return;
    setWorking(kind);
    setError(null);
    try {
      if (kind === "qlib") await api.runQlibValidation(authority);
      else await api.assessCapitalReadiness(authority);
      await load();
    } catch {
      setError(kind === "qlib"
        ? "Qlib 复核未完成；不会用缺失结果替代。"
        : "资本参考评估未完成；不会改变当前状态。",
      );
    } finally {
      setWorking(null);
    }
  };

  const recordExecution = async (event: FormEvent) => {
    event.preventDefault();
    if (authority === null) return;
    const parsedShares = Number(shares);
    const parsedPrice = Number(fillPrice);
    const parsedFees = Number(fees);
    const timestamp = new Date(executedAt);
    if (
      !signalId.trim()
      || !Number.isFinite(parsedShares)
      || parsedShares <= 0
      || !Number.isFinite(parsedPrice)
      || parsedPrice <= 0
      || !Number.isFinite(parsedFees)
      || parsedFees < 0
      || Number.isNaN(timestamp.valueOf())
    ) {
      setError("请填写有效的 LIVE 信号、成交时间、股数、成交价与费用。");
      return;
    }
    setWorking("execution");
    setError(null);
    setSavedExecution(null);
    try {
      const value = await api.recordExecutionObservation({
        strategy_version_id: authority.strategy_version_id,
        signal_id: signalId.trim(),
        executed_at: timestamp.toISOString(),
        shares: parsedShares,
        fill_price: parsedPrice,
        fees: parsedFees,
      });
      setSavedExecution(value.id);
      setSignalId("");
      setExecutedAt("");
      setShares("");
      setFillPrice("");
      setFees("0");
      await load();
    } catch {
      setError("成交记录未保存。只接受系统内已有的同策略 LIVE 信号，不会自动创建交易。");
    } finally {
      setWorking(null);
    }
  };

  const recordLicense = async (event: FormEvent) => {
    event.preventDefault();
    const provider = licenseProvider || assessment?.metrics.missing_license_providers[0] || "";
    const expiry = new Date(licenseExpiry);
    if (
      !provider
      || !/^https:\/\/[^?#]+$/.test(licenseUrl)
      || !/^[0-9a-f]{64}$/.test(licenseChecksum)
      || Number.isNaN(expiry.valueOf())
      || !licenseConfirmed
    ) {
      setError("请填写 HTTPS 条款地址、条款文件 SHA-256、到期时间，并确认其明确允许私人投研使用。");
      return;
    }
    setWorking("license");
    setError(null);
    try {
      await api.recordDataLicenseAttestation({
        provider,
        terms_url: licenseUrl,
        document_checksum: licenseChecksum,
        expires_at: expiry.toISOString(),
        private_research_permitted: true,
      });
      setLicenseProvider("");
      setLicenseUrl("");
      setLicenseChecksum("");
      setLicenseExpiry("");
      setLicenseConfirmed(false);
      await run("assess");
    } catch {
      setError("数据许可声明未保存；不会把 API Key 或自行填写的来源名当作许可证明。");
    } finally {
      setWorking(null);
    }
  };

  if (authority === null) {
    return (
      <div className="capital-empty">
        <strong>资本参考未就绪</strong>
        <p>尚无已完成且绑定 LIVE 数据上下文的正式候选。Agent 报告不能替代正式 Judge 与回测证据。</p>
      </div>
    );
  }

  const metrics = assessment?.metrics;
  const failedGates = assessment?.gates.filter((gate) => !gate.passed) ?? [];
  const qlibStatus = metrics?.qlib_status ?? qlib?.latest?.status ?? "not_run";
  const qlibReason = metrics?.qlib_reason ?? qlib?.latest?.reason_code ?? null;

  return (
    <div className="capital-reference-panel">
      <header className="capital-reference-head">
        <div>
          <span className={`capital-state state-${assessment?.state ?? "blocked"}`}>
            {assessment ? STATE_LABELS[assessment.state] : "尚未评估"}
          </span>
          <p>只提供研究与人工交易参考；系统没有券商下单、账户授权或自动执行接口。</p>
        </div>
        <div className="capital-actions">
          <button type="button" className="secondary-button" disabled={working !== null} onClick={() => void run("qlib")}>
            {working === "qlib" ? "Qlib 复核中…" : "运行 Qlib 复核"}
          </button>
          <button type="button" className="primary-button" disabled={working !== null} onClick={() => void run("assess")}>
            {working === "assess" ? "评估中…" : "重新评估资本参考"}
          </button>
        </div>
      </header>
      {loading ? <p className="research-loading">正在读取不可变资本证据</p> : null}
      {error ? <p className="research-inline-error" role="alert">{error}</p> : null}
      <div className="capital-metric-grid">
        <article><span>Qlib / Alpha158</span><strong>{QLIB_STATUS_LABELS[qlibStatus]}</strong><small>{qlibReason ? QLIB_REASON_LABELS[qlibReason] : `${metrics?.qlib_seed_runs ?? qlib?.latest?.seed_count ?? 0} / 20 种子`}</small></article>
        <article><span>增量 Rank IC</span><strong>{formatMetric(metrics?.qlib_incremental_rank_ic ?? qlib?.latest?.incremental_rank_ic ?? null, 4)}</strong><small>相对固定 Alpha158 基线</small></article>
        <article><span>去膨胀夏普</span><strong>{formatPercent(metrics?.dsr_probability ?? null)}</strong><small>计入每次持久化尝试</small></article>
        <article><span>过拟合概率 PBO</span><strong>{formatPercent(metrics?.pbo_probability ?? null)}</strong><small>组合对称交叉验证</small></article>
        <article><span>真实成交校准</span><strong>{metrics?.execution_observations ?? 0} 笔</strong><small>RMSE {formatMetric(metrics?.execution_rmse ?? null, 4)}</small></article>
        <article><span>压力情景</span><strong>{metrics?.regime_status ?? "未评估"}</strong><small>熊市 / 高波动 / 常态</small></article>
        <article><span>影子观察</span><strong>{metrics?.shadow_observations ?? 0} 条</strong><small>{metrics?.shadow_sessions ?? 0} 个交易日</small></article>
        <article><span>影子跟踪误差</span><strong>{formatMetric(metrics?.shadow_tracking_error ?? null, 4)}</strong><small>只统计成熟结果</small></article>
      </div>
      <div className="capital-evidence-columns">
        <section aria-labelledby="capital-failed-gates">
          <h4 id="capital-failed-gates">仍在阻断的门槛</h4>
          {failedGates.length ? (
            <ul>{failedGates.map((gate) => <li key={gate.code}>{GATE_LABELS[gate.code] ?? gate.code}</li>)}</ul>
          ) : <p>固定门槛全部通过。</p>}
        </section>
        <section aria-labelledby="capital-warnings">
          <h4 id="capital-warnings">不可忽略的数据警告</h4>
          {metrics?.warnings.length ? (
            <ul>{metrics.warnings.map((warning) => <li key={warning}>{WARNING_LABELS[warning]}</li>)}</ul>
          ) : <p>当前没有未解决的固定警告。</p>}
        </section>
      </div>
      {metrics?.missing_license_providers.length ? (
        <details className="execution-calibration data-license-attestation">
          <summary>补充缺失的数据许可凭据（仅私人投研用途）</summary>
          <p>仍缺：{metrics.missing_license_providers.join("、")}。API Key 只证明可访问，不证明有许可。</p>
          <form onSubmit={(event) => void recordLicense(event)}>
            <label><span>数据来源</span><select value={licenseProvider || metrics.missing_license_providers[0]} onChange={(event) => setLicenseProvider(event.target.value)}>{metrics.missing_license_providers.map((provider) => <option key={provider} value={provider}>{provider}</option>)}</select></label>
            <label><span>官方许可条款 HTTPS 地址</span><input type="url" value={licenseUrl} onChange={(event) => setLicenseUrl(event.target.value)} /></label>
            <label><span>条款文件 SHA-256</span><input value={licenseChecksum} onChange={(event) => setLicenseChecksum(event.target.value.toLowerCase())} /></label>
            <label><span>许可到期时间</span><input type="datetime-local" value={licenseExpiry} onChange={(event) => setLicenseExpiry(event.target.value)} /></label>
            <label className="capital-license-confirm"><input type="checkbox" checked={licenseConfirmed} onChange={(event) => setLicenseConfirmed(event.target.checked)} /><span>我已核对上述条款明确允许本人进行私人、非再分发的投资研究。</span></label>
            <button type="submit" className="secondary-button" disabled={working !== null}>{working === "license" ? "保存中…" : "保存不可变许可声明"}</button>
          </form>
        </details>
      ) : null}
      <details className="execution-calibration">
        <summary>录入人工确认的真实成交，用于校准滑点与费用</summary>
        <form onSubmit={(event) => void recordExecution(event)}>
          <label><span>LIVE 信号 ID</span><input value={signalId} onChange={(event) => setSignalId(event.target.value)} /></label>
          <label><span>实际成交时间</span><input type="datetime-local" value={executedAt} onChange={(event) => setExecutedAt(event.target.value)} /></label>
          <label><span>成交股数</span><input inputMode="decimal" value={shares} onChange={(event) => setShares(event.target.value)} /></label>
          <label><span>成交价（美元）</span><input inputMode="decimal" value={fillPrice} onChange={(event) => setFillPrice(event.target.value)} /></label>
          <label><span>费用（美元）</span><input inputMode="decimal" value={fees} onChange={(event) => setFees(event.target.value)} /></label>
          <button type="submit" className="secondary-button" disabled={working !== null}>
            {working === "execution" ? "保存中…" : "保存成交校准样本"}
          </button>
        </form>
        <p>参考价格由系统绑定的 LIVE 信号读取，不能在表单中修改。此处只记账，不发送订单。</p>
        {savedExecution ? <p className="research-success-note">成交样本已不可变保存：{savedExecution}</p> : null}
      </details>
    </div>
  );
}
