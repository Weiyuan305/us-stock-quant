import { useState, type ChangeEvent } from "react";
import { parsePositionTable, type PositionDraft } from "./portfolioImport";

interface TableImportProps {
  nextId: () => string;
  onParsed: (rows: PositionDraft[], errors: string[]) => void;
}

export function TableImport({ nextId, onParsed }: TableImportProps) {
  const [value, setValue] = useState("");
  const [filename, setFilename] = useState<string | null>(null);

  const parse = (source: string) => {
    const result = parsePositionTable(source, nextId);
    onParsed(result.rows, result.errors);
  };

  const selectFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setFilename(file.name);
    const source = await file.text();
    setValue(source);
    parse(source);
  };

  return (
    <div className="table-import-method">
      <div>
        <strong>从 Excel、Numbers 或券商表格粘贴</strong>
        <p>支持中文或英文字段，也支持没有表头的“代码、数量、成本”三列。</p>
      </div>
      <label className="table-paste-field">
        <span>粘贴持仓表格</span>
        <textarea
          value={value}
          rows={5}
          spellCheck={false}
          placeholder={"股票代码\t持仓数量\t平均成本\nAAPL\t1\t333.37"}
          onChange={(event) => setValue(event.target.value)}
        />
      </label>
      <div className="table-import-actions">
        <button type="button" className="secondary-button" onClick={() => parse(value)}>
          生成确认表
        </button>
        <label className="file-picker-button">
          选择 CSV/TSV 文件
          <input
            type="file"
            accept=".csv,.tsv,text/csv,text/tab-separated-values"
            aria-label="选择 CSV/TSV 文件"
            onChange={selectFile}
          />
        </label>
        {filename && <span className="selected-filename">{filename}</span>}
      </div>
    </div>
  );
}
