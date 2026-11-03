import type { ProviderConnectionResult, ProviderId } from "../../../api/contracts";

export const providerPurpose: Record<ProviderId, string> = {
  alpaca: "IEX 盘中报价、正式日线、公司行动与公司新闻",
  twelve_data: "十年历史日线与独立价格核验",
  finnhub: "持仓与候选股的溢出报价和公司新闻",
  massive: "历史日线与公司行动双源核验",
  sec: "SEC 申报与点时基本面",
  marketaux: "公司新闻补充来源",
  alpha_vantage: "公司新闻与基本面补充来源",
  openai_compatible: "手动触发的新闻分析与 Agent 投研",
  nasdaq_trader: "美股上市代码主表",
  us_treasury: "无风险利率",
  wikimedia_sp500: "S&P 500 历史成分证据",
  gdelt: "全球新闻补充来源",
  yahoo: "公开公司新闻补充来源",
  federal_reserve: "美联储公开信息",
  openfda: "FDA 公开事件",
  ffiec_pws: "Call Report 官方 REST 接口；连通不代表历史报表具备点时资格",
};

export function providerErrorCopy(result: ProviderConnectionResult): string | null {
  if (result.error === null) return null;
  return {
    credential_missing: "凭据未配置，请保存后重新测试。",
    authentication_failed: "认证失败，请重新生成并保存凭据。",
    entitlement_missing: "当前账户没有该能力权限，请查看官方套餐说明。",
    rate_limited: result.error.retry_at
      ? `已达到额度限制，可在 ${new Date(result.error.retry_at).toLocaleString("zh-CN")} 后重试。`
      : "已达到额度限制，请稍后重试。",
    network_unavailable: "当前网络无法连接官方来源，可稍后重试。",
    schema_changed: "官方响应结构已变化，需要更新 Northstar。",
    internal_failure: "本机探测未完成，请查看安全诊断。",
  }[result.error.code];
}
