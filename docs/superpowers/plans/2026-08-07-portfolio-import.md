# Portfolio Multi-Method Import Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the raw CSV textarea with manual position editing and spreadsheet paste/file import, while reserving a clearly unavailable local-OCR UI that shares the same confirmation table.

**Architecture:** Pure functions normalize, parse, and validate imported rows without React. Focused React components own the editable confirmation table and each import method; `PortfolioImportPanel` composes them and emits only validated `PortfolioInput` data to the existing page/API flow. Every import method writes to one position-draft state so switching methods never loses work.

**Tech Stack:** React 19, TypeScript 7, Vite 8, Vitest 4, Testing Library, existing CSS design tokens and API client.

## Global Constraints

- Work from `/Users/weiyuan/jinrong/.worktrees/multi-source-realtime-data/us-stock-quant`; run Git staging commands from `/Users/weiyuan/jinrong/.worktrees/multi-source-realtime-data`.
- Do not implement OCR, read screenshot files, call cloud services, or claim that screenshot recognition works.
- CSV/TSV files are read only with the browser `File.text()` API and are never uploaded.
- Preserve the existing `/api/v1/portfolio/import` request contract and portfolio-analysis behavior.
- Preserve the existing raw CSV examples through the new parser.
- A non-empty invalid row blocks submission; do not silently discard it.
- Normalize `.US`, letter case, whitespace, and dot-form U.S. tickers before submission.
- All controls must remain usable at 390px without horizontal page overflow and with 44px minimum touch targets.
- Implement behavior with red-green-refactor TDD and keep the unrelated untracked `backend/tests/application/test_data_coordinator.py` untouched.

---

### Task 1: Pure position normalization, parsing, and validation

**Files:**
- Create: `frontend/src/features/portfolio/portfolioImport.ts`
- Test: `frontend/src/features/portfolio/portfolioImport.test.ts`

**Interfaces:**
- Produces `PositionDraft { id, ticker, shares, costBasis }` with string edit values.
- Produces `PositionDraftError { ticker?, shares?, costBasis? }`.
- Produces `ParseTableResult { rows, errors }`.
- Produces `emptyPositionDraft(id)`, `normalizeTicker(value)`, `validatePositionDraft(row)`, `parsePositionTable(text, nextId)`, and `toPortfolioPositions(rows)`.

- [x] **Step 1: Write failing normalization and validation tests**

```typescript
it.each([
  [" aapl.us ", "AAPL"],
  ["brk.b", "BRK-B"],
  ["MSFT", "MSFT"],
])("normalizes %s", (input, expected) => {
  expect(normalizeTicker(input)).toBe(expected);
});

it("requires a positive quantity and validates an optional positive cost", () => {
  expect(validatePositionDraft({ id: "1", ticker: "AAPL", shares: "0", costBasis: "-1" }))
    .toEqual({ shares: "数量必须大于 0", costBasis: "平均成本必须大于 0" });
});
```

- [x] **Step 2: Run the focused test and verify RED**

Run: `cd frontend && npm test -- --run src/features/portfolio/portfolioImport.test.ts`

Expected: FAIL because `portfolioImport.ts` does not exist.

- [x] **Step 3: Implement exact draft types and validation**

```typescript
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

export function normalizeTicker(value: string): string {
  return value.trim().toUpperCase().replace(/\.US$/, "").replaceAll(".", "-");
}
```

`validatePositionDraft()` returns `股票代码格式无效` unless the normalized code matches `/^[A-Z][A-Z0-9-]{0,15}$/`; it returns `数量必须大于 0` or `平均成本必须大于 0` for non-finite/non-positive numbers. A completely blank row returns required errors for ticker and shares.

- [x] **Step 4: Write failing table parsing tests**

```typescript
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

it("parses headerless CSV and reports the original invalid row", () => {
  const parsed = parsePositionTable("AAPL,1,180\ninvalid\nNVDA,2,200", idFactory());
  expect(parsed.rows).toHaveLength(2);
  expect(parsed.errors).toEqual(["第 2 行：缺少持仓数量"]);
});
```

- [x] **Step 5: Run parsing tests and verify RED**

Run: `cd frontend && npm test -- --run src/features/portfolio/portfolioImport.test.ts`

Expected: FAIL because `parsePositionTable` is not implemented.

- [x] **Step 6: Implement delimiter/header detection and conversion**

Use delimiter priority tab, comma, semicolon based on the first non-empty line. Match normalized lowercase headers against these exact aliases:

```typescript
const HEADER_ALIASES = {
  ticker: ["ticker", "symbol", "代码", "股票代码"],
  shares: ["shares", "quantity", "数量", "持仓数量"],
  costBasis: ["cost_basis", "cost", "成本", "平均成本", "成本价"],
} as const;
```

Without a recognized header, use columns 0, 1, and 2. Trim cells, normalize tickers, retain valid rows, and report each invalid non-empty source row with its 1-based line number. `toPortfolioPositions()` returns numeric `shares`, omits blank `cost_basis`, and throws if any non-empty row is invalid.

- [x] **Step 7: Run tests and typecheck**

Run: `cd frontend && npm test -- --run src/features/portfolio/portfolioImport.test.ts`

Run: `cd frontend && npm run typecheck`

Expected: all focused tests pass and TypeScript reports zero errors.

- [x] **Step 8: Commit**

```bash
git add us-stock-quant/frontend/src/features/portfolio/portfolioImport.ts us-stock-quant/frontend/src/features/portfolio/portfolioImport.test.ts
git commit -m "feat: parse portfolio position tables"
```

### Task 2: Accessible manual position confirmation table

**Files:**
- Create: `frontend/src/features/portfolio/PositionEditor.tsx`
- Test: `frontend/src/features/portfolio/PositionEditor.test.tsx`

**Interfaces:**
- Consumes `PositionDraft[]` and `validatePositionDraft()` from Task 1.
- Produces `PositionEditor({ rows, errors, onChange, onAdd, onRemove, firstErrorRef })`.
- Emits complete replacement rows through `onChange(nextRows)`; it does not call APIs.

- [x] **Step 1: Write failing editor interaction tests**

```typescript
it("adds, edits, normalizes, and removes manual positions", async () => {
  const user = userEvent.setup();
  render(<EditorHarness />);
  await user.type(screen.getByLabelText("第 1 行股票代码"), "aapl.us");
  await user.type(screen.getByLabelText("第 1 行持有数量"), "1");
  await user.type(screen.getByLabelText("第 1 行平均成本"), "333.37");
  await user.tab();
  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("AAPL");
  await user.click(screen.getByRole("button", { name: "添加一只股票" }));
  expect(screen.getByLabelText("第 2 行股票代码")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "删除第 2 行" }));
  expect(screen.queryByLabelText("第 2 行股票代码")).not.toBeInTheDocument();
});
```

- [x] **Step 2: Run test and verify RED**

Run: `cd frontend && npm test -- --run src/features/portfolio/PositionEditor.test.tsx`

Expected: FAIL because `PositionEditor.tsx` does not exist.

- [x] **Step 3: Implement semantic editable rows**

Render a `div` with `role="table"`; each position uses `role="row"` and three labeled inputs plus a delete button. Inputs have `inputMode="decimal"` for numeric fields, use 44px minimum height through CSS classes, normalize ticker on blur, and connect field errors through stable `aria-describedby` IDs. Keep one empty row when the final row is removed.

The public props are:

```typescript
interface PositionEditorProps {
  rows: PositionDraft[];
  errors: Record<string, PositionDraftError>;
  onChange: (rows: PositionDraft[]) => void;
  onAdd: () => void;
  onRemove: (id: string) => void;
  firstErrorRef?: RefObject<HTMLInputElement | null>;
}
```

- [x] **Step 4: Run focused tests and accessibility assertions**

Run: `cd frontend && npm test -- --run src/features/portfolio/PositionEditor.test.tsx`

Expected: tests pass; every error message is linked to its input and every icon-only delete button has an accessible name.

- [x] **Step 5: Commit**

```bash
git add us-stock-quant/frontend/src/features/portfolio/PositionEditor.tsx us-stock-quant/frontend/src/features/portfolio/PositionEditor.test.tsx
git commit -m "feat: add manual position editor"
```

### Task 3: Table import, OCR placeholder, and unified panel

**Files:**
- Create: `frontend/src/features/portfolio/TableImport.tsx`
- Create: `frontend/src/features/portfolio/ScreenshotImportPlaceholder.tsx`
- Create: `frontend/src/features/portfolio/PortfolioImportPanel.tsx`
- Test: `frontend/src/features/portfolio/PortfolioImportPanel.test.tsx`

**Interfaces:**
- Consumes Task 1 parsing and Task 2 editor.
- Produces `PortfolioImportPanel({ initialName, initialPositions, submitting, messages, onSubmit })`.
- Calls `onSubmit({ name, positions })` only after all non-empty drafts validate.

- [x] **Step 1: Write failing tab-state and table-import tests**

```typescript
it("keeps the confirmation table while switching import methods", async () => {
  const user = userEvent.setup();
  render(<PortfolioImportPanel {...props} />);
  await user.type(screen.getByLabelText("第 1 行股票代码"), "AAPL");
  await user.click(screen.getByRole("tab", { name: "粘贴或上传表格" }));
  await user.click(screen.getByRole("tab", { name: "手动填写" }));
  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("AAPL");
});

it("previews a pasted table and submits only after confirmation", async () => {
  const user = userEvent.setup();
  const onSubmit = vi.fn();
  render(<PortfolioImportPanel {...props} onSubmit={onSubmit} />);
  await user.click(screen.getByRole("tab", { name: "粘贴或上传表格" }));
  await user.type(screen.getByLabelText("粘贴持仓表格"), "代码\t数量\t成本\nAAPL.US\t1\t333.37");
  await user.click(screen.getByRole("button", { name: "生成确认表" }));
  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("AAPL");
  expect(onSubmit).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "保存并分析" }));
  expect(onSubmit).toHaveBeenCalledWith({
    name: "我的组合",
    positions: [{ ticker: "AAPL", shares: 1, cost_basis: 333.37 }],
  });
});
```

- [x] **Step 2: Run tests and verify RED**

Run: `cd frontend && npm test -- --run src/features/portfolio/PortfolioImportPanel.test.tsx`

Expected: FAIL because the panel components do not exist.

- [x] **Step 3: Implement TableImport**

Render a paste textarea, “生成确认表” button, hidden file input accepting `.csv,.tsv,text/csv,text/tab-separated-values`, and a visible “选择 CSV/TSV 文件” label. On selection call `await file.text()`, parse it, and emit `onParsed(rows, errors)`. Show the selected filename but never upload it. A new parse replaces draft rows only when at least one valid row exists.

- [x] **Step 4: Implement explicit OCR placeholder**

Render the copy `截图识别将在确定本机 OCR 方案后接入` and `图片不会上传，也不会在本轮被读取或保存`. Show a disabled button named `选择持仓截图（即将支持）`; do not render an `<input type="file" accept="image/*">`.

- [x] **Step 5: Implement PortfolioImportPanel state and submit gate**

Use `role="tablist"` with tabs `手动填写`, `粘贴或上传表格`, and `截图识别`. Keep draft rows outside individual tab panels. Always render `PositionEditor` below the active method as `持仓确认表`. On submit, validate every non-empty row; if any field fails, store keyed errors, focus the first invalid input, and do not call `onSubmit`. Otherwise normalize and emit the existing `PortfolioInput` shape.

- [x] **Step 6: Add file and placeholder tests**

```typescript
it("reads a local TSV file into preview without uploading", async () => {
  const file = new File(["ticker\tshares\tcost_basis\nMSFT\t2\t400"], "positions.tsv");
  await user.upload(screen.getByLabelText("选择 CSV/TSV 文件"), file);
  expect(await screen.findByText("positions.tsv")).toBeInTheDocument();
  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("MSFT");
});

it("shows honest local OCR placeholder without an image picker", async () => {
  await user.click(screen.getByRole("tab", { name: "截图识别" }));
  expect(screen.getByRole("button", { name: "选择持仓截图（即将支持）" })).toBeDisabled();
  expect(document.querySelector('input[accept*="image"]')).toBeNull();
});
```

- [x] **Step 7: Run focused tests and typecheck**

Run: `cd frontend && npm test -- --run src/features/portfolio/PortfolioImportPanel.test.tsx src/features/portfolio/PositionEditor.test.tsx src/features/portfolio/portfolioImport.test.ts`

Run: `cd frontend && npm run typecheck`

Expected: all tests pass and TypeScript reports zero errors.

- [x] **Step 8: Commit**

```bash
git add us-stock-quant/frontend/src/features/portfolio/TableImport.tsx us-stock-quant/frontend/src/features/portfolio/ScreenshotImportPlaceholder.tsx us-stock-quant/frontend/src/features/portfolio/PortfolioImportPanel.tsx us-stock-quant/frontend/src/features/portfolio/PortfolioImportPanel.test.tsx
git commit -m "feat: unify portfolio import methods"
```

### Task 4: Portfolio page integration, styling, and regression verification

**Files:**
- Modify: `frontend/src/features/portfolio/PortfolioPage.tsx`
- Modify: `frontend/src/features/portfolio/PortfolioPage.test.tsx`
- Modify: `frontend/src/styles/research.css`
- Modify: `frontend/e2e/demo-workflow.spec.ts`

**Interfaces:**
- Consumes `PortfolioImportPanel` from Task 3 and the existing API client.
- Preserves existing portfolio analysis rendering and API payload.
- Removes the raw `parsePortfolioCsv()` export after its regression cases move to `portfolioImport.test.ts`.

- [x] **Step 1: Rewrite the page test first and verify RED**

Replace CSV textarea interaction with manual editor interaction:

```typescript
await user.type(await screen.findByLabelText("第 1 行股票代码"), "AAPL");
await user.type(screen.getByLabelText("第 1 行持有数量"), "12");
await user.type(screen.getByLabelText("第 1 行平均成本"), "188.5");
await user.click(screen.getByRole("button", { name: "保存并分析" }));
expect(imported).toEqual({
  name: "我的组合",
  positions: [{ ticker: "AAPL", shares: 12, cost_basis: 188.5 }],
});
```

Run: `cd frontend && npm test -- --run src/features/portfolio/PortfolioPage.test.tsx`

Expected: FAIL because the old page still renders `CSV 持仓` and `检查并分析`.

- [x] **Step 2: Integrate the panel without changing diagnostics**

Move import state, parsing, and validation out of `PortfolioPage`. Convert an existing default portfolio into `initialPositions`, pass API messages through the panel, and keep the existing `importPortfolio()` then `portfolioAnalysis()` sequence. Keep `PortfolioDiagnostics` unchanged except formatting imposed by the TypeScript formatter.

- [x] **Step 3: Implement responsive Apple-style CSS**

Add scoped classes for:

- three-button segmented tab control;
- compact method explanation surface;
- position editor header and rows;
- inline field messages;
- dashed local-file zone and disabled OCR zone.

At `max-width: 680px`, position rows become cards with one full-width ticker field, two equal numeric fields, and a 44px delete control. Set `min-width: 0` on grid children and never use a fixed table width.

- [x] **Step 4: Update E2E workflow**

Change the portfolio step to fill one manual row and click `保存并分析`. Add a 390x844 assertion:

```typescript
expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
```

- [x] **Step 5: Run the full frontend quality gate**

Run: `cd frontend && npm test -- --run`

Run: `cd frontend && npm run typecheck`

Run: `cd frontend && npm run build`

Expected: all tests pass, TypeScript reports zero errors, and Vite production build succeeds.

- [x] **Step 6: Run browser E2E if the configured Playwright server is available**

Run: `cd frontend && npm run e2e`

Expected: existing desktop workflow and the updated manual-import workflow pass. If browser binaries are unavailable, report the exact skipped command rather than claiming a pass.

- [x] **Step 7: Verify scope and commit**

Run: `git diff --check`

Run: `git status --short`

Expected: no whitespace errors; the pre-existing untracked backend coordinator test remains unmodified and unstaged.

```bash
git add us-stock-quant/frontend/src/features/portfolio/PortfolioPage.tsx us-stock-quant/frontend/src/features/portfolio/PortfolioPage.test.tsx us-stock-quant/frontend/src/styles/research.css us-stock-quant/frontend/e2e/demo-workflow.spec.ts
git commit -m "feat: add elegant portfolio import flow"
```

### Task 5: Completion evidence

**Files:**
- Modify: `docs/superpowers/plans/2026-08-07-portfolio-import.md`

**Interfaces:**
- Consumes all four implementation tasks.
- Produces checked plan evidence and a clean feature commit range.

- [x] **Step 1: Re-run focused acceptance tests**

Run: `cd frontend && npm test -- --run src/features/portfolio/portfolioImport.test.ts src/features/portfolio/PositionEditor.test.tsx src/features/portfolio/PortfolioImportPanel.test.tsx src/features/portfolio/PortfolioPage.test.tsx`

Expected: all import and portfolio tests pass.

- [x] **Step 2: Re-run static verification**

Run: `cd frontend && npm run typecheck`

Run: `cd frontend && npm run build`

Run: `git diff --check`

Expected: all commands exit zero.

- [x] **Step 3: Mark completed checkboxes and commit only the plan**

Change each completed `- [ ]` in this plan to `- [x]`, then run:

```bash
git add us-stock-quant/docs/superpowers/plans/2026-08-07-portfolio-import.md
git commit -m "docs: mark portfolio import plan complete"
```

- [x] **Step 4: Report delivery**

Report the three visible import methods, which two are functional, the OCR privacy boundary, frontend test/build results, E2E result, and commit range. State explicitly that no screenshot was read by the product and no brokerage connection was added.
