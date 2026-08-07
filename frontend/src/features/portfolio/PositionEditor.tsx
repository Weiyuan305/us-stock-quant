import type { RefObject } from "react";
import { normalizeTicker, type PositionDraft, type PositionDraftError } from "./portfolioImport";

interface PositionEditorProps {
  rows: PositionDraft[];
  errors: Record<string, PositionDraftError>;
  onChange: (rows: PositionDraft[]) => void;
  onAdd: () => void;
  onRemove: (id: string) => void;
  firstErrorRef?: RefObject<HTMLInputElement | null>;
}

type DraftField = "ticker" | "shares" | "costBasis";

export function PositionEditor({
  rows,
  errors,
  onChange,
  onAdd,
  onRemove,
  firstErrorRef,
}: PositionEditorProps) {
  const firstError = rows.flatMap((row) =>
    (["ticker", "shares", "costBasis"] as DraftField[])
      .filter((field) => errors[row.id]?.[field])
      .map((field) => `${row.id}:${field}`),
  )[0];

  const update = (id: string, field: DraftField, value: string) => {
    onChange(rows.map((row) => (row.id === id ? { ...row, [field]: value } : row)));
  };

  return (
    <div className="position-editor" role="table" aria-label="持仓确认表">
      <div className="position-editor-head" role="row">
        <span role="columnheader">股票代码</span>
        <span role="columnheader">持有数量</span>
        <span role="columnheader">平均成本（美元）</span>
        <span role="columnheader" className="visually-hidden">操作</span>
      </div>
      <div className="position-editor-body" role="rowgroup">
        {rows.map((row, index) => {
          const rowErrors = errors[row.id] ?? {};
          const rowNumber = index + 1;
          const field = (
            name: DraftField,
            label: string,
            options?: { inputMode?: "decimal"; placeholder?: string },
          ) => {
            const error = rowErrors[name];
            const errorId = `${row.id}-${name}-error`;
            const errorKey = `${row.id}:${name}`;
            return (
              <label className={`position-field ${error ? "has-error" : ""}`}>
                <span>{label}</span>
                <input
                  ref={firstError === errorKey ? firstErrorRef : undefined}
                  value={row[name]}
                  inputMode={options?.inputMode}
                  placeholder={options?.placeholder}
                  aria-label={`第 ${rowNumber} 行${label}`}
                  aria-invalid={Boolean(error)}
                  aria-describedby={error ? errorId : undefined}
                  onChange={(event) => update(row.id, name, event.target.value)}
                  onBlur={name === "ticker"
                    ? () => update(row.id, name, normalizeTicker(row.ticker))
                    : undefined}
                />
                {error && <small id={errorId}>{error}</small>}
              </label>
            );
          };
          return (
            <div className="position-editor-row" role="row" key={row.id}>
              {field("ticker", "股票代码", { placeholder: "AAPL" })}
              {field("shares", "持有数量", { inputMode: "decimal", placeholder: "10" })}
              {field("costBasis", "平均成本", { inputMode: "decimal", placeholder: "可留空" })}
              <button
                className="position-remove-button"
                type="button"
                aria-label={`删除第 ${rowNumber} 行`}
                onClick={() => onRemove(row.id)}
              >
                <span aria-hidden="true">−</span>
              </button>
            </div>
          );
        })}
      </div>
      <button className="position-add-button" type="button" onClick={onAdd}>
        <span aria-hidden="true">＋</span>
        添加一只股票
      </button>
    </div>
  );
}
