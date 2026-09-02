import { useCallback, useEffect, useState } from "react";
import { ApiError } from "../../api/client";
import type {
  AccountImportPreview,
  AccountLedger,
  AccountPerformance,
  AccountExecutionPlanSummary,
  AccountReconciliation,
  AccountTransaction,
  AccountTransactionType,
  ExecutionProfile,
  InvestmentAccount,
} from "../../api/contracts";
import { useApi } from "../../app/ApiProvider";
import { AccountPerformancePanel } from "./AccountPerformancePanel";

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const transactionLabels: Record<AccountTransactionType, string> = {
  opening_cash: "期初现金", opening_position: "期初持仓", buy: "买入", sell: "卖出",
  deposit: "入金", withdrawal: "出金", dividend: "股息", fee: "费用", refund: "退款", tax: "税费",
  split_adjustment: "拆股调整", reversal: "冲正",
};
const manualTransactionTypes: AccountTransactionType[] = [
  "buy", "sell", "deposit", "withdrawal", "dividend", "fee", "refund", "tax", "split_adjustment",
];

interface AuthorityState {
  ledger: AccountLedger;
  transactions: AccountTransaction[];
  performance: AccountPerformance;
  profile: ExecutionProfile | null;
  profileVersions: ExecutionProfile[];
  executionPlans: AccountExecutionPlanSummary[];
  reconciliation: AccountReconciliation;
}

export function AccountLedgerPanel({ portfolioId, portfolioName }: { portfolioId: string | null; portfolioName: string }) {
  const api = useApi();
  const [account, setAccount] = useState<InvestmentAccount | null>(null);
  const [authority, setAuthority] = useState<AuthorityState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activationConfirmed, setActivationConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [transactionType, setTransactionType] = useState<AccountTransactionType>("deposit");
  const [ticker, setTicker] = useState("");
  const [quantity, setQuantity] = useState("");
  const [price, setPrice] = useState("");
  const [amount, setAmount] = useState("");
  const [importContent, setImportContent] = useState("");
  const [preview, setPreview] = useState<AccountImportPreview | null>(null);
  const [shareMode, setShareMode] = useState<"whole" | "fractional">("whole");
  const [quantityIncrement, setQuantityIncrement] = useState("1");
  const [minimumNotional, setMinimumNotional] = useState("5");
  const [cashBuffer, setCashBuffer] = useState("0.05");
  const [rebalanceBand, setRebalanceBand] = useState("0.01");
  const [feeFixed, setFeeFixed] = useState("0");
  const [feeRate, setFeeRate] = useState("0");
  const [singleTradeRisk, setSingleTradeRisk] = useState("0.02");
  const [dailyLossHalt, setDailyLossHalt] = useState("0.05");
  const [executionBinding, setExecutionBinding] = useState("");

  const loadAuthority = useCallback(async (nextAccount: InvestmentAccount, signal?: AbortSignal) => {
    const [ledger, transactions, performance, profile, profileVersions, executionPlans, reconciliation] = await Promise.all([
      api.accountLedger(nextAccount.id, signal),
      api.accountTransactions(nextAccount.id, signal),
      api.accountPerformance(nextAccount.id, signal),
      api.executionProfile(nextAccount.id, signal).catch((requestError) => {
        if (requestError instanceof ApiError && requestError.status === 404) return null;
        throw requestError;
      }),
      typeof api.executionProfiles === "function"
        ? api.executionProfiles(nextAccount.id, signal)
        : Promise.resolve({ items: [] }),
      typeof api.accountExecutionPlans === "function"
        ? api.accountExecutionPlans(nextAccount.id, signal)
        : Promise.resolve({ items: [] }),
      typeof api.accountReconciliation === "function"
        ? api.accountReconciliation(nextAccount.id, signal)
        : Promise.resolve({ account_id: nextAccount.id, bound_trade_count: 0, unbound_trade_count: 0, items: [] }),
    ]);
    if (profile) {
      setShareMode(profile.share_mode);
      setQuantityIncrement(profile.quantity_increment);
      setMinimumNotional(profile.minimum_order_notional);
      setCashBuffer(profile.cash_buffer_ratio);
      setRebalanceBand(profile.rebalance_band_ratio);
      setFeeFixed(profile.fee_fixed);
      setFeeRate(profile.fee_rate);
      setSingleTradeRisk(profile.single_trade_risk_ratio);
      setDailyLossHalt(profile.daily_loss_halt_ratio);
    }
    setAuthority({ ledger, transactions: transactions.items, performance, profile, profileVersions: profileVersions.items, executionPlans: executionPlans.items, reconciliation });
  }, [api]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    if (typeof api.accounts !== "function") {
      setLoading(false);
      return () => controller.abort();
    }
    api.accounts(controller.signal).then(async ({ items }) => {
      const matched = items.find((item) => item.portfolio_id === portfolioId) ?? null;
      if (controller.signal.aborted) return;
      setAccount(matched);
      if (matched) await loadAuthority(matched, controller.signal);
    }).catch((requestError) => {
      if (!controller.signal.aborted) setError(requestError instanceof Error ? requestError.message : "账户流水读取失败");
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [api, loadAuthority, portfolioId]);

  const refresh = async () => {
    if (account) await loadAuthority(account);
  };

  const activate = async () => {
    if (!portfolioId || !activationConfirmed) return;
    setBusy(true);
    setError(null);
    try {
      const created = await api.createAccount({
        name: `${portfolioName}账户`,
        portfolio_id: portfolioId,
        activate_legacy: true,
      });
      setAccount(created);
      await loadAuthority(created);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "账户启用失败");
    } finally {
      setBusy(false);
    }
  };

  const addTransaction = async () => {
    if (!account) return;
    setBusy(true);
    setError(null);
    try {
      await api.appendAccountTransaction(account.id, {
        type: transactionType,
        occurred_at: new Date().toISOString(),
        idempotency_key: `manual:${Date.now()}`,
        ticker: ticker.trim() || null,
        quantity: quantity.trim() || null,
        price: price.trim() || null,
        amount: amount.trim() || null,
        execution_plan_id: executionBinding ? executionBinding.split("|")[0] : null,
      });
      setTicker(""); setQuantity(""); setPrice(""); setAmount("");
      setExecutionBinding("");
      await refresh();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "流水写入失败");
    } finally {
      setBusy(false);
    }
  };

  const previewImport = async () => {
    if (!account) return;
    setBusy(true);
    setError(null);
    try {
      setPreview(await api.accountImportPreview(account.id, "paste", importContent));
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "流水预览失败");
    } finally {
      setBusy(false);
    }
  };

  const confirmImport = async () => {
    if (!account || !preview?.valid) return;
    setBusy(true);
    try {
      await api.confirmAccountImport(account.id, "paste", importContent, preview.checksum);
      setPreview(null); setImportContent("");
      await refresh();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "流水导入失败");
    } finally {
      setBusy(false);
    }
  };

  const saveProfile = async () => {
    if (!account) return;
    setBusy(true);
    setError(null);
    try {
      const profile = await api.saveExecutionProfile(account.id, {
        share_mode: shareMode,
        quantity_increment: quantityIncrement,
        minimum_order_notional: minimumNotional,
        cash_buffer_ratio: cashBuffer,
        rebalance_band_ratio: rebalanceBand,
        fee_fixed: feeFixed,
        fee_rate: feeRate,
        allow_unsettled_sale_proceeds: false,
        single_trade_risk_ratio: singleTradeRisk,
        daily_loss_halt_ratio: dailyLossHalt,
      });
      setAuthority((current) => current ? {
        ...current,
        profile,
        profileVersions: current.profileVersions.some((item) => item.id === profile.id)
          ? current.profileVersions
          : [profile, ...current.profileVersions],
      } : current);
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "执行配置保存失败");
    } finally {
      setBusy(false);
    }
  };

  if (!portfolioId) return null;
  if (loading) return <section className="priority-section account-ledger-panel"><p>正在读取账户流水…</p></section>;
  if (!account) return (
    <section className="priority-section account-ledger-panel account-activation" aria-labelledby="account-activation-heading">
      <div className="section-heading"><div><p className="section-kicker">ACCOUNT TRUTH</p><h2 id="account-activation-heading">启用账户流水</h2></div><p>把可编辑持仓升级为可重放、可审计的真实账户记录。</p></div>
      <label><input type="checkbox" checked={activationConfirmed} onChange={(event) => setActivationConfirmed(event.target.checked)} /> 我确认将当前现金与持仓作为期初余额，不伪造历史成交。</label>
      <button className="primary-button" type="button" disabled={!activationConfirmed || busy} onClick={activate}>确认启用账户流水</button>
      {error ? <p role="alert">{error}</p> : null}
    </section>
  );
  if (!authority) return <section className="priority-section account-ledger-panel"><p role="alert">{error ?? "账户权威暂不可用"}</p></section>;
  const executionOptions = authority.executionPlans.flatMap((plan) => plan.recommendations
    .filter((item) => (item.side === "buy" || item.side === "sell") && item.quantity !== null && Number(item.quantity) > 0)
    .map((item) => ({ plan, recommendation: item, value: `${plan.id}|${item.ticker}` })));

  return (
    <section className="priority-section account-ledger-panel" aria-labelledby="account-ledger-heading">
      <div className="section-heading"><div><p className="section-kicker">ACCOUNT TRUTH · APPEND ONLY</p><h2 id="account-ledger-heading">账户流水与成本基础</h2></div><p>只能追加或冲正，不能删除和改写历史。</p></div>
      <div className="account-ledger-metrics">
        <div><span>结算现金</span><strong>{usd.format(Number(authority.ledger.cash))}</strong></div>
        <div><span>FIFO 已实现盈亏</span><strong>{usd.format(Number(authority.ledger.realized_profit))}</strong></div>
        <div><span>累计费用</span><strong>{usd.format(Number(authority.ledger.fees))}</strong></div>
        <div><span>累计税费</span><strong>{usd.format(Number(authority.ledger.taxes))}</strong></div>
      </div>
      <div className="account-position-truth">
        {authority.ledger.positions.length ? authority.ledger.positions.map((position) => (
          <article key={position.ticker}><strong>{position.ticker} · {position.quantity} 股</strong><span>FIFO 平均成本 {usd.format(Number(position.average_cost))}</span></article>
        )) : <p>当前没有持仓。</p>}
      </div>
      <AccountPerformancePanel performance={authority.performance} />

      <div className="account-workspace-grid">
        <section aria-labelledby="manual-transaction-heading">
          <h3 id="manual-transaction-heading">追加一笔真实流水</h3>
          <label>关联今日建议（可选）<select value={executionBinding} onChange={(event) => {
            const selected = executionOptions.find((item) => item.value === event.target.value);
            setExecutionBinding(event.target.value);
            if (selected && (selected.recommendation.side === "buy" || selected.recommendation.side === "sell")) {
              setTransactionType(selected.recommendation.side);
              setTicker(selected.recommendation.ticker);
            }
          }}><option value="">不关联</option>{executionOptions.map(({ plan, recommendation, value }) => <option key={value} value={value}>{plan.decision_id} · {recommendation.side === "sell" ? transactionLabels.sell : transactionLabels.buy} {recommendation.ticker} {recommendation.quantity} 股</option>)}</select></label>
          <label>流水类型<select value={transactionType} onChange={(event) => { setTransactionType(event.target.value as AccountTransactionType); setExecutionBinding(""); }}>{manualTransactionTypes.map((value) => <option key={value} value={value}>{transactionLabels[value]}</option>)}</select></label>
          <label>股票代码<input value={ticker} onChange={(event) => setTicker(event.target.value.toUpperCase())} /></label>
          <label>数量<input inputMode="decimal" value={quantity} onChange={(event) => setQuantity(event.target.value)} /></label>
          <label>成交价<input inputMode="decimal" value={price} onChange={(event) => setPrice(event.target.value)} /></label>
          <label>现金金额<input inputMode="decimal" value={amount} onChange={(event) => setAmount(event.target.value)} /></label>
          <button type="button" disabled={busy} onClick={addTransaction}>追加流水</button>
        </section>

        <section aria-labelledby="account-import-heading">
          <h3 id="account-import-heading">批量导入与校验</h3>
          <label>粘贴标准流水 CSV<textarea value={importContent} onChange={(event) => { setImportContent(event.target.value); setPreview(null); }} /></label>
          <button type="button" disabled={busy || !importContent.trim()} onClick={previewImport}>预览流水</button>
          {preview ? <div className={preview.valid ? "import-preview-valid" : "import-preview-errors"}>{preview.valid ? <p>{preview.row_count} 行校验通过，等待确认。</p> : preview.errors.map((item) => <p key={`${item.row}-${item.message}`}>第 {item.row} 行：{item.message}</p>)}{preview.valid ? <button type="button" disabled={busy} onClick={confirmImport}>确认写入 {preview.row_count} 行</button> : null}</div> : null}
        </section>

        <section aria-labelledby="execution-profile-heading">
          <h3 id="execution-profile-heading">手动执行配置</h3>
          <p>保存前不会生成精确可执行股数。</p>
          <label>券商股数能力<select value={shareMode} onChange={(event) => { const mode = event.target.value as "whole" | "fractional"; setShareMode(mode); setQuantityIncrement(mode === "whole" ? "1" : "0.001"); }}><option value="whole">仅整股</option><option value="fractional">支持碎股</option></select></label>
          <label>股数最小步长<input value={quantityIncrement} onChange={(event) => setQuantityIncrement(event.target.value)} /></label>
          <label>最小订单金额<input value={minimumNotional} onChange={(event) => setMinimumNotional(event.target.value)} /></label>
          <label>现金缓冲比例<input value={cashBuffer} onChange={(event) => setCashBuffer(event.target.value)} /></label>
          <label>不交易带宽<input value={rebalanceBand} onChange={(event) => setRebalanceBand(event.target.value)} /></label>
          <label>每笔固定费用<input value={feeFixed} onChange={(event) => setFeeFixed(event.target.value)} /></label>
          <label>按金额费用率<input value={feeRate} onChange={(event) => setFeeRate(event.target.value)} /></label>
          <label>单笔最大风险比例<input value={singleTradeRisk} onChange={(event) => setSingleTradeRisk(event.target.value)} /><small>默认 0.02（账户权益的 2%），只允许更保守的值。</small></label>
          <label>当日亏损停手机制<input value={dailyLossHalt} onChange={(event) => setDailyLossHalt(event.target.value)} /><small>默认 0.05（5%）；达到后只保留减仓建议。</small></label>
          <button type="button" disabled={busy} onClick={saveProfile}>保存执行配置</button>
          {authority.profile ? <p>执行配置 v{authority.profile.version} 已启用 · 共 {authority.profileVersions.length || 1} 个不可变版本</p> : <p>尚未配置；今日决策只显示研究目标。</p>}
        </section>
      </div>

      <div className="account-transaction-history">
        <h3>不可变流水历史</h3>
        {authority.transactions.length ? authority.transactions.slice().reverse().map((transaction) => (
          <article key={transaction.id}><span>#{transaction.sequence} · {transactionLabels[transaction.type]}</span><strong>{transaction.ticker ?? "USD"} {transaction.quantity ?? transaction.amount ?? ""}</strong><time dateTime={transaction.occurred_at}>{transaction.occurred_at.slice(0, 10)}</time>{transaction.type !== "reversal" && !authority.ledger.reversed_transaction_ids.includes(transaction.id) ? <button type="button" onClick={async () => { if (window.confirm("确认以冲正流水撤销这条记录？原记录会永久保留。")) { await api.reverseAccountTransaction(account.id, transaction.id); await refresh(); } }}>冲正</button> : null}</article>
        )) : <p>暂无流水。</p>}
      </div>
      <div className="account-reconciliation" aria-label="建议与实际成交核对">
        <h3>建议与实际成交核对</h3>
        <p>已关联 {authority.reconciliation.bound_trade_count} 笔，未关联 {authority.reconciliation.unbound_trade_count} 笔。系统只做核对，不会下单。</p>
        {authority.reconciliation.items.map((item) => <article key={`${item.execution_plan_id}-${item.ticker}-${item.side}`}>
          <strong>{item.ticker} · {transactionLabels[item.side]}</strong>
          <span>建议 {item.recommended_quantity} 股 / {usd.format(Number(item.recommended_notional))}</span>
          <span>实际 {item.actual_quantity} 股 / {usd.format(Number(item.actual_notional))}</span>
          <small>数量偏差 {item.quantity_variance} 股 · 金额偏差 {usd.format(Number(item.notional_variance))}</small>
        </article>)}
      </div>
      {authority.executionPlans[0] ? <div className="account-reconciliation" aria-label="最近执行建议风险证据">
        <h3>最近执行建议风险证据</h3>
        {authority.executionPlans[0].recommendations.filter((item) => item.side === "buy").map((item) => <article key={item.ticker}>
          <strong>{item.ticker} · 买入 {item.quantity ?? "不可用"} 股</strong>
          <span>金额 {item.notional === null ? "不可用" : usd.format(Number(item.notional))}</span>
          <span>风险退出 {item.risk_exit === null ? "不可用" : usd.format(Number(item.risk_exit))}</span>
          <small>计划最大亏损 {item.planned_max_loss === null ? "不可用" : usd.format(Number(item.planned_max_loss))} · 2% 风险预算 {item.risk_budget === null ? "不可用" : usd.format(Number(item.risk_budget))} · Kelly {item.kelly_cap === null ? "未成熟" : `${(Number(item.kelly_cap) * 100).toFixed(1)}%`}</small>
        </article>)}
      </div> : null}
      {error ? <p role="alert">{error}</p> : null}
    </section>
  );
}
