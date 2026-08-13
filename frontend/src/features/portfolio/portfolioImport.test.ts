import {
  normalizeTicker,
  parseCashBalance,
  parsePositionTable,
  toPortfolioPositions,
  validatePositionDraft,
  type PositionDraft,
} from "./portfolioImport";

it.each([
  ["", { value: null, error: null }],
  ["  ", { value: null, error: null }],
  ["0", { value: 0, error: null }],
  ["1250.50", { value: 1250.5, error: null }],
])("parses portfolio cash %s without conflating blank and zero", (input, expected) => {
  expect(parseCashBalance(input)).toEqual(expected);
});

it.each(["-1", "1.001", "cash", "01", "NaN", "Infinity"])(
  "rejects malformed portfolio cash %s",
  (input) => {
    expect(parseCashBalance(input)).toEqual({
      value: null,
      error: "请输入最多两位小数的非负美元金额",
    });
  },
);

it("rejects portfolio cash above one trillion dollars", () => {
  expect(parseCashBalance("1000000000000.01")).toEqual({
    value: null,
    error: "可用现金不能超过 1 万亿美元",
  });
});

function idFactory() {
  let value = 0;
  return () => `row-${++value}`;
}

it.each([
  [" aapl.us ", "AAPL"],
  ["brk.b", "BRK-B"],
  ["MSFT", "MSFT"],
])("normalizes %s", (input, expected) => {
  expect(normalizeTicker(input)).toBe(expected);
});

it("requires a positive quantity and validates an optional positive cost", () => {
  expect(
    validatePositionDraft({ id: "1", ticker: "AAPL", shares: "0", costBasis: "-1" }),
  ).toEqual({ shares: "数量必须大于 0", costBasis: "平均成本必须大于 0" });
  expect(
    validatePositionDraft({ id: "2", ticker: "?", shares: "1", costBasis: "" }),
  ).toEqual({ ticker: "股票代码格式无效" });
});

it("parses Numbers tabs with Chinese headers", () => {
  const parsed = parsePositionTable(
    "股票代码\t持仓数量\t平均成本\nAAPL.US\t1\t333.37\nMSFT\t2\t400",
    idFactory(),
  );

  expect(parsed.rows.map(({ ticker, shares, costBasis }) => ({ ticker, shares, costBasis })))
    .toEqual([
      { ticker: "AAPL", shares: "1", costBasis: "333.37" },
      { ticker: "MSFT", shares: "2", costBasis: "400" },
    ]);
  expect(parsed.errors).toEqual([]);
});

it("parses English CSV headers in a different column order", () => {
  const parsed = parsePositionTable(
    "cost_basis,ticker,shares\n188.5,AAPL,12\n,MSFT,5",
    idFactory(),
  );

  expect(parsed.rows.map(({ id: _, ...row }) => row)).toEqual([
    { ticker: "AAPL", shares: "12", costBasis: "188.5" },
    { ticker: "MSFT", shares: "5", costBasis: "" },
  ]);
});

it("parses headerless CSV and reports the original invalid row", () => {
  const parsed = parsePositionTable("AAPL,1,180\ninvalid\nNVDA,2,200", idFactory());

  expect(parsed.rows).toHaveLength(2);
  expect(parsed.errors).toEqual(["第 2 行：缺少持仓数量"]);
});

it("converts only valid drafts to the existing API contract", () => {
  const rows: PositionDraft[] = [
    { id: "1", ticker: "aapl.us", shares: "1", costBasis: "333.37" },
    { id: "2", ticker: "MSFT", shares: "2.5", costBasis: "" },
  ];

  expect(toPortfolioPositions(rows)).toEqual([
    { ticker: "AAPL", shares: 1, cost_basis: 333.37 },
    { ticker: "MSFT", shares: 2.5 },
  ]);
});

it("refuses to silently discard a non-empty invalid draft", () => {
  expect(() =>
    toPortfolioPositions([{ id: "1", ticker: "AAPL", shares: "", costBasis: "200" }]),
  ).toThrow("持仓表仍有未完成或无效的行");
});
