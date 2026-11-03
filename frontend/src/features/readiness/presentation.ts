const reasonLabels: Record<string, string> = {
  data_snapshot_missing: "尚无可用的 LIVE 数据快照",
  primary_evidence_stale: "主行情证据已过期或不完整",
  live_mode_required: "当前不是 LIVE 真实数据模式",
  factor_groups_incomplete: "正式策略依赖的因子证据不完整",
  target_weights_incomplete: "正式目标权重尚未完整生成",
  formal_strategy_missing: "尚未绑定已激活的正式策略版本",
  reference_strategy_only: "当前仅绑定参考基线，尚未产生通过固定 Judge 的正式策略",
  formal_backtest_missing: "当前快照还没有绑定正式回测",
  promotion_gates_incomplete: "正式验证门槛尚未全部通过",
  account_snapshot_missing: "账户账本尚未启用或估值不完整",
  execution_profile_missing: "尚未保存手动执行配置",
};

export function readinessReasonLabel(code: string): string {
  return reasonLabels[code] ?? `未识别的就绪阻断：${code}`;
}

export function hasAccountRemediation(reasonCodes: string[]): boolean {
  return reasonCodes.some((code) => (
    code === "account_snapshot_missing" || code === "execution_profile_missing"
  ));
}

export function hasResearchRemediation(reasonCodes: string[]): boolean {
  return reasonCodes.some((code) => (
    code === "formal_strategy_missing"
    || code === "reference_strategy_only"
    || code === "formal_backtest_missing"
    || code === "promotion_gates_incomplete"
    || code === "factor_groups_incomplete"
  ));
}
