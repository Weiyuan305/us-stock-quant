import { useRef, useState } from "react";
import type { PortfolioInput } from "../../api/contracts";
import { PositionEditor } from "./PositionEditor";
import { ScreenshotImportPlaceholder } from "./ScreenshotImportPlaceholder";
import { TableImport } from "./TableImport";
import {
  emptyPositionDraft,
  parseCashBalance,
  toPortfolioPositions,
  validatePositionDraft,
  type PositionDraft,
  type PositionDraftError,
} from "./portfolioImport";

type ImportMethod = "manual" | "table" | "screenshot";

interface PortfolioImportPanelProps {
  initialName: string;
  initialPositions: PortfolioInput["positions"];
  initialCashBalance: number | null;
  submitting: boolean;
  messages: string[];
  onSubmit: (input: PortfolioInput) => void | Promise<void>;
}

const METHODS: Array<{ id: ImportMethod; label: string }> = [
  { id: "manual", label: "手动填写" },
  { id: "table", label: "粘贴或上传表格" },
  { id: "screenshot", label: "截图识别" },
];

export function PortfolioImportPanel({
  initialName,
  initialPositions,
  initialCashBalance,
  submitting,
  messages,
  onSubmit,
}: PortfolioImportPanelProps) {
  const nextValue = useRef(0);
  const nextId = () => `position-${++nextValue.current}`;
  const [method, setMethod] = useState<ImportMethod>("manual");
  const [name, setName] = useState(initialName);
  const [cashBalance, setCashBalance] = useState(
    initialCashBalance === null ? "" : String(initialCashBalance),
  );
  const [cashError, setCashError] = useState<string | null>(null);
  const [rows, setRows] = useState<PositionDraft[]>(() =>
    initialPositions.length
      ? initialPositions.map((position) => ({
          id: nextId(),
          ticker: position.ticker,
          shares: String(position.shares),
          costBasis: position.cost_basis == null ? "" : String(position.cost_basis),
        }))
      : [emptyPositionDraft(nextId())],
  );
  const [errors, setErrors] = useState<Record<string, PositionDraftError>>({});
  const [importMessages, setImportMessages] = useState<string[]>([]);
  const firstErrorRef = useRef<HTMLInputElement>(null);
  const cashErrorRef = useRef<HTMLInputElement>(null);

  const replaceRows = (nextRows: PositionDraft[]) => {
    setRows(nextRows);
    setErrors({});
  };

  const submit = async () => {
    const parsedCash = parseCashBalance(cashBalance);
    if (parsedCash.error) {
      setCashError(parsedCash.error);
      setImportMessages([]);
      setTimeout(() => cashErrorRef.current?.focus(), 0);
      return;
    }
    const nonEmpty = rows.filter((row) => row.ticker.trim() || row.shares.trim() || row.costBasis.trim());
    if (!nonEmpty.length) {
      const first = rows[0] ?? emptyPositionDraft(nextId());
      if (!rows.length) setRows([first]);
      setErrors({ [first.id]: validatePositionDraft(first) });
      setImportMessages(["请至少填写一笔有效持仓。"]);
      setTimeout(() => firstErrorRef.current?.focus(), 0);
      return;
    }
    const nextErrors = Object.fromEntries(
      nonEmpty
        .map((row) => [row.id, validatePositionDraft(row)] as const)
        .filter(([, value]) => Object.keys(value).length),
    );
    if (Object.keys(nextErrors).length) {
      setErrors(nextErrors);
      setImportMessages(["请先补全或修正标记的持仓。"]);
      setTimeout(() => firstErrorRef.current?.focus(), 0);
      return;
    }
    setErrors({});
    setImportMessages([]);
    setCashError(null);
    await onSubmit({
      name: name.trim() || "我的组合",
      cash_balance_usd: parsedCash.value,
      positions: toPortfolioPositions(nonEmpty),
    });
  };

  return (
    <section className="priority-section import-card" aria-labelledby="import-heading">
      <div className="section-heading">
        <div><p className="section-kicker">01 · IMPORT</p><h2 id="import-heading">导入并检查持仓</h2></div>
        <p>选择最顺手的方式，最后都在同一张表里确认。</p>
      </div>
      <div className="portfolio-basics">
        <label className="portfolio-name-field">
          <span>组合名称</span>
          <input value={name} onChange={(event) => setName(event.target.value)} />
        </label>
        <div className={`portfolio-cash-field${cashError ? " has-error" : ""}`}>
          <label htmlFor="portfolio-cash-balance">可用美元现金（USD）</label>
          <input
            id="portfolio-cash-balance"
            ref={cashErrorRef}
            inputMode="decimal"
            value={cashBalance}
            aria-invalid={cashError ? "true" : undefined}
            aria-describedby={cashError ? "portfolio-cash-help portfolio-cash-error" : "portfolio-cash-help"}
            onChange={(event) => {
              setCashBalance(event.target.value);
              if (cashError) setCashError(null);
            }}
          />
          <small id="portfolio-cash-help">仅填写尚未投资的现金，不要填写账户总资产；可以留空。</small>
          {cashError && <small id="portfolio-cash-error" role="alert">{cashError}</small>}
        </div>
      </div>
      <div className="import-method-tabs" role="tablist" aria-label="持仓导入方式">
        {METHODS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-label={item.label}
            aria-selected={method === item.id}
            onClick={() => setMethod(item.id)}
          >
            {item.label}{item.id === "screenshot" && <small>即将支持</small>}
          </button>
        ))}
      </div>
      <div className="import-method-panel" role="tabpanel">
        {method === "manual" && (
          <div className="manual-import-copy">
            <strong>直接填写持仓</strong>
            <p>只需填写股票代码和数量，平均成本可以留空。</p>
          </div>
        )}
        {method === "table" && (
          <TableImport
            nextId={nextId}
            onParsed={(parsedRows, parseErrors) => {
              if (parsedRows.length) replaceRows(parsedRows);
              setImportMessages(parseErrors.length ? parseErrors : parsedRows.length ? [] : ["没有识别到有效持仓。"]);
            }}
          />
        )}
        {method === "screenshot" && <ScreenshotImportPlaceholder />}
      </div>
      <div className="confirmation-heading">
        <div><strong>持仓确认表</strong><span>{rows.length} 行</span></div>
        <p>保存前可继续修改，系统不会自动下单。</p>
      </div>
      <PositionEditor
        rows={rows}
        errors={errors}
        onChange={replaceRows}
        onAdd={() => replaceRows([...rows, emptyPositionDraft(nextId())])}
        onRemove={(id) => {
          const remaining = rows.filter((row) => row.id !== id);
          replaceRows(remaining.length ? remaining : [emptyPositionDraft(nextId())]);
        }}
        firstErrorRef={firstErrorRef}
      />
      {[...importMessages, ...messages].length > 0 && (
        <div className="validation-stack" role="status">
          {[...importMessages, ...messages].map((message, index) => <p key={`${index}-${message}`}>{message}</p>)}
        </div>
      )}
      <button className="primary-button" type="button" disabled={submitting} onClick={submit}>
        {submitting ? "正在保存…" : "保存并分析"}
      </button>
    </section>
  );
}
