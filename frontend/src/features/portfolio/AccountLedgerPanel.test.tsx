import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ApiClient } from "../../api/client";
import { ApiError } from "../../api/client";
import { ApiProvider } from "../../app/ApiProvider";
import { AccountLedgerPanel } from "./AccountLedgerPanel";

const account = {
  id: "account-1",
  name: "我的组合账户",
  currency: "USD" as const,
  portfolio_id: "portfolio-1",
  activated_at: "2026-08-26T00:00:00Z",
  created_at: "2026-08-26T00:00:00Z",
};

const ledger = {
  account_id: "account-1",
  snapshot_id: "ledger-1",
  checksum: "a".repeat(64),
  cash: "9000",
  positions: [{ ticker: "AAPL", quantity: "10", average_cost: "100" }],
  realized_profit: "250",
  fees: "3",
  taxes: "0",
  reversed_transaction_ids: [],
  transaction_count: 2,
};

it("requires explicit activation and then shows immutable account truth", async () => {
  const user = userEvent.setup();
  let activated = false;
  const client = {
    accounts: async () => ({ items: activated ? [account] : [] }),
    createAccount: async () => {
      activated = true;
      return account;
    },
    accountLedger: async () => ledger,
    accountTransactions: async () => ({ items: [] }),
    accountPerformance: async () => ({
      account_id: "account-1",
      state: "insufficient_history",
      cash: "9000",
      realized_profit: "250",
      fees: "3",
      taxes: "0",
      time_weighted_return: null,
      money_weighted_return: null,
      benchmark_return: null,
      snapshot_count: 1,
      limitations: ["daily_valuation_history_insufficient"],
    }),
    executionProfile: async () => {
      throw new ApiError(404, "not_found", "missing");
    },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AccountLedgerPanel portfolioId="portfolio-1" portfolioName="我的组合" /></ApiProvider>);

  expect(await screen.findByText("启用账户流水")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认启用账户流水" })).toBeDisabled();
  await user.click(screen.getByRole("checkbox", { name: /作为期初余额/ }));
  await user.click(screen.getByRole("button", { name: "确认启用账户流水" }));

  expect(await screen.findByText("账户流水与成本基础")).toBeInTheDocument();
  expect(screen.getByText("$9,000.00")).toBeInTheDocument();
  expect(screen.getByText("AAPL · 10 股")).toBeInTheDocument();
  expect(screen.getByText("历史不足，暂不计算收益率")).toBeInTheDocument();
});

it("previews before confirming an import and saves an explicit execution profile", async () => {
  const user = userEvent.setup();
  let confirmed = false;
  let savedMode = "";
  const client = {
    accounts: async () => ({ items: [account] }),
    accountLedger: async () => ledger,
    accountTransactions: async () => ({ items: [] }),
    accountPerformance: async () => ({
      account_id: "account-1", state: "insufficient_history", cash: "9000",
      realized_profit: "250", fees: "3", taxes: "0", time_weighted_return: null,
      money_weighted_return: null, benchmark_return: null, snapshot_count: 1, limitations: [],
    }),
    executionProfile: async () => { throw new ApiError(404, "not_found", "missing"); },
    accountImportPreview: async () => ({
      valid: true, row_count: 1, rows: [{ type: "deposit", amount: "500" }], errors: [], checksum: "b".repeat(64),
    }),
    confirmAccountImport: async () => { confirmed = true; },
    saveExecutionProfile: async (_id: string, input: { share_mode: string }) => {
      savedMode = input.share_mode;
      return {
        id: "profile-1", account_id: "account-1", version: 1,
        share_mode: "fractional" as const, quantity_increment: "0.001",
        minimum_order_notional: "5", cash_buffer_ratio: "0.05",
        rebalance_band_ratio: "0.01", fee_fixed: "0", fee_rate: "0",
        allow_unsettled_sale_proceeds: false, checksum: "c".repeat(64),
        created_at: "2026-08-26T00:00:00Z",
      };
    },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AccountLedgerPanel portfolioId="portfolio-1" portfolioName="我的组合" /></ApiProvider>);
  await screen.findByText("账户流水与成本基础");

  await user.type(screen.getByLabelText("粘贴标准流水 CSV"), "occurred_at,type,amount,idempotency_key\n2026-08-26T00:00:00Z,deposit,500,d1");
  await user.click(screen.getByRole("button", { name: "预览流水" }));
  expect(await screen.findByText("1 行校验通过，等待确认。" )).toBeInTheDocument();
  expect(confirmed).toBe(false);
  await user.click(screen.getByRole("button", { name: "确认写入 1 行" }));
  expect(confirmed).toBe(true);

  await user.selectOptions(screen.getByLabelText("券商股数能力"), "fractional");
  await user.click(screen.getByRole("button", { name: "保存执行配置" }));
  expect(savedMode).toBe("fractional");
  expect(await screen.findByText(/执行配置 v1 已启用/)).toBeInTheDocument();
});

it("lets an actual fill bind to a persisted recommendation and shows the variance", async () => {
  const user = userEvent.setup();
  let appended: Record<string, unknown> | null = null;
  const client = {
    accounts: async () => ({ items: [account] }),
    accountLedger: async () => ledger,
    accountTransactions: async () => ({ items: [] }),
    accountPerformance: async () => ({
      account_id: "account-1", state: "insufficient_history", cash: "9000",
      realized_profit: "250", fees: "3", taxes: "0", time_weighted_return: null,
      money_weighted_return: null, benchmark_return: null, snapshot_count: 1, limitations: [],
    }),
    executionProfile: async () => { throw new ApiError(404, "not_found", "missing"); },
    accountExecutionPlans: async () => ({ items: [{
      id: "plan-1", decision_id: "today-1", checksum: "d".repeat(64),
      created_at: "2026-08-26T00:00:00Z",
      recommendations: [{ ticker: "AAPL", side: "buy" as const, quantity: "2", notional: "200" }],
    }] }),
    accountReconciliation: async () => ({
      account_id: "account-1", bound_trade_count: 1, unbound_trade_count: 0,
      items: [{
        execution_plan_id: "plan-1", decision_id: "today-1", ticker: "AAPL", side: "buy" as const,
        recommended_quantity: "2", recommended_notional: "200", actual_quantity: "1",
        actual_notional: "101", quantity_variance: "-1", notional_variance: "-99",
        transaction_ids: ["tx-1"],
      }],
    }),
    appendAccountTransaction: async (_accountId: string, input: Record<string, unknown>) => {
      appended = input;
      return {};
    },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><AccountLedgerPanel portfolioId="portfolio-1" portfolioName="我的组合" /></ApiProvider>);
  await screen.findByText("账户流水与成本基础");
  expect(screen.getByText("建议 2 股 / $200.00")).toBeInTheDocument();
  expect(screen.getByText("实际 1 股 / $101.00")).toBeInTheDocument();

  await user.selectOptions(screen.getByLabelText("关联今日建议（可选）"), "plan-1|AAPL");
  await user.type(screen.getByLabelText("数量"), "1");
  await user.type(screen.getByLabelText("成交价"), "101");
  await user.click(screen.getByRole("button", { name: "追加流水" }));

  expect(appended).toMatchObject({
    type: "buy", ticker: "AAPL", quantity: "1", price: "101",
    execution_plan_id: "plan-1",
  });
});
