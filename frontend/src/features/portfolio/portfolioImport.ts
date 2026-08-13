import type { PortfolioInput } from "../../api/contracts";

export interface PositionDraft {
  id: string;
  ticker: string;
  shares: string;
  costBasis: string;
}

export interface PositionDraftError {
  ticker?: string;
  shares?: string;
  costBasis?: string;
}

export interface ParseTableResult {
  rows: PositionDraft[];
  errors: string[];
}

type IdFactory = () => string;
type ColumnName = "ticker" | "shares" | "costBasis";
const CASH_BALANCE_PATTERN = /^(?:0|[1-9]\d*)(?:\.\d{1,2})?$/;
const MAX_CASH_BALANCE_USD = 1_000_000_000_000;

const HEADER_ALIASES: Record<ColumnName, readonly string[]> = {
  ticker: ["ticker", "symbol", "代码", "股票代码"],
  shares: ["shares", "quantity", "数量", "持仓数量"],
  costBasis: ["cost_basis", "cost", "成本", "平均成本", "成本价"],
};

export function emptyPositionDraft(id: string): PositionDraft {
  return { id, ticker: "", shares: "", costBasis: "" };
}

export function normalizeTicker(value: string): string {
  return value.trim().toUpperCase().replace(/\.US$/, "").replaceAll(".", "-");
}

export function parseCashBalance(value: string): { value: number | null; error: string | null } {
  const trimmed = value.trim();
  if (!trimmed) return { value: null, error: null };
  if (!CASH_BALANCE_PATTERN.test(trimmed)) {
    return { value: null, error: "请输入最多两位小数的非负美元金额" };
  }
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) {
    return { value: null, error: "请输入最多两位小数的非负美元金额" };
  }
  if (parsed > MAX_CASH_BALANCE_USD) {
    return { value: null, error: "可用现金不能超过 1 万亿美元" };
  }
  return { value: parsed, error: null };
}

function positiveNumber(value: string): boolean {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0;
}

export function validatePositionDraft(row: PositionDraft): PositionDraftError {
  const ticker = normalizeTicker(row.ticker);
  const errors: PositionDraftError = {};
  if (!ticker) errors.ticker = "请输入股票代码";
  else if (!/^[A-Z][A-Z0-9-]{0,15}$/.test(ticker)) errors.ticker = "股票代码格式无效";
  if (!row.shares.trim()) errors.shares = "请输入持有数量";
  else if (!positiveNumber(row.shares)) errors.shares = "数量必须大于 0";
  if (row.costBasis.trim() && !positiveNumber(row.costBasis)) {
    errors.costBasis = "平均成本必须大于 0";
  }
  return errors;
}

function detectDelimiter(line: string): string {
  const candidates = ["\t", ",", ";"];
  return candidates.reduce((best, candidate) =>
    line.split(candidate).length > line.split(best).length ? candidate : best,
  );
}

function splitLine(line: string, delimiter: string): string[] {
  const cells: string[] = [];
  let current = "";
  let quoted = false;
  for (let index = 0; index < line.length; index += 1) {
    const character = line[index];
    if (character === '"') {
      if (quoted && line[index + 1] === '"') {
        current += '"';
        index += 1;
      } else {
        quoted = !quoted;
      }
    } else if (character === delimiter && !quoted) {
      cells.push(current.trim());
      current = "";
    } else {
      current += character;
    }
  }
  cells.push(current.trim());
  return cells;
}

function normalizedHeader(value: string): string {
  return value.trim().toLowerCase().replaceAll(" ", "_");
}

function headerIndex(cells: string[], column: ColumnName): number {
  const aliases = HEADER_ALIASES[column];
  return cells.findIndex((cell) => aliases.includes(normalizedHeader(cell)));
}

function isEmpty(row: PositionDraft): boolean {
  return !row.ticker.trim() && !row.shares.trim() && !row.costBasis.trim();
}

function errorSummary(row: PositionDraft, errors: PositionDraftError): string {
  if (!row.ticker.trim()) return "缺少股票代码";
  if (!row.shares.trim()) return "缺少持仓数量";
  return errors.ticker ?? errors.shares ?? errors.costBasis ?? "格式无效";
}

export function parsePositionTable(text: string, nextId: IdFactory): ParseTableResult {
  const sourceLines = text.split(/\r?\n/);
  const firstLine = sourceLines.find((line) => line.trim());
  if (!firstLine) return { rows: [], errors: [] };
  const delimiter = detectDelimiter(firstLine);
  const firstCells = splitLine(firstLine, delimiter);
  const indices = {
    ticker: headerIndex(firstCells, "ticker"),
    shares: headerIndex(firstCells, "shares"),
    costBasis: headerIndex(firstCells, "costBasis"),
  };
  const hasHeader = indices.ticker >= 0 && indices.shares >= 0;
  const columns = hasHeader ? indices : { ticker: 0, shares: 1, costBasis: 2 };
  const firstSourceIndex = sourceLines.indexOf(firstLine);
  const rows: PositionDraft[] = [];
  const errors: string[] = [];

  sourceLines.forEach((line, index) => {
    if (!line.trim() || (hasHeader && index === firstSourceIndex)) return;
    const cells = splitLine(line, delimiter);
    const row: PositionDraft = {
      id: nextId(),
      ticker: normalizeTicker(cells[columns.ticker] ?? ""),
      shares: cells[columns.shares] ?? "",
      costBasis: columns.costBasis >= 0 ? (cells[columns.costBasis] ?? "") : "",
    };
    if (isEmpty(row)) return;
    const validation = validatePositionDraft(row);
    if (Object.keys(validation).length) {
      errors.push(`第 ${index + 1} 行：${errorSummary(row, validation)}`);
      return;
    }
    rows.push(row);
  });
  return { rows, errors };
}

export function toPortfolioPositions(rows: PositionDraft[]): PortfolioInput["positions"] {
  const nonEmpty = rows.filter((row) => !isEmpty(row));
  if (nonEmpty.some((row) => Object.keys(validatePositionDraft(row)).length > 0)) {
    throw new Error("持仓表仍有未完成或无效的行");
  }
  return nonEmpty.map((row) => ({
    ticker: normalizeTicker(row.ticker),
    shares: Number(row.shares),
    ...(row.costBasis.trim() ? { cost_basis: Number(row.costBasis) } : {}),
  }));
}
