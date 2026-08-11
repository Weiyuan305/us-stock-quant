# AI Research History Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a paginated AI research history to `/ai-research`, loading 20 records at a time and reopening persisted TradingAgents reports on demand.

**Architecture:** Extend the existing AI run endpoint with opaque keyset pagination and a small whitelisted report summary. Decode that response into dedicated frontend contracts, then render an append-only history list whose selected report remains independent from the currently monitored run.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2, SQLite, pytest, React 19, TypeScript, Vitest, Testing Library, Vite, Browser plugin.

## Global Constraints

- Default page size is 20; accepted `limit` is 1 through 50.
- Sort by `created_at DESC, id DESC` and paginate with an opaque keyset cursor, never offset.
- Return only `ai_single_stock` tasks.
- History summaries contain only `ticker`, `analysis_date`, `depth`, `analysts`, and `signal`.
- A missing or malformed result file produces `summary: null` without failing the page.
- Do not return complete reports, file paths, raw provider output, environment values, or model credentials from the history endpoint.
- Keep current-run polling, history pagination, and the selected full report as independent UI state.
- Do not add deletion, search, export, cloud synchronization, quant-score writes, target-weight writes, or order submission.
- Reuse Northstar design tokens and maintain a 390px layout without horizontal overflow.

---

## File Structure

- `backend/src/us_stock_quant/application/run_manager.py`: stable run keyset pagination and opaque cursor encoding/decoding.
- `backend/src/us_stock_quant/api/routes/ai_research.py`: history response assembly, safe report-summary extraction, and cursor error mapping.
- `backend/tests/api/test_ai_research_endpoints.py`: endpoint sorting, pagination, summary, corruption, and safety contracts.
- `frontend/src/api/contracts.ts`: dedicated AI history summary, item, and page interfaces.
- `frontend/src/api/client.ts`: strict history decoder and cursor-aware client request.
- `frontend/src/api/client.test.ts`: exact safe decoding, cursor query, and invalid response tests.
- `frontend/src/features/ai-research/AiResearchPage.tsx`: history state, load-more interaction, selection, task synchronization, and retry behavior.
- `frontend/src/features/ai-research/AiResearchPage.test.tsx`: rendered history, pagination, selection, failure, and update tests.
- `frontend/src/styles/ai-research.css`: desktop list, mobile stacking, selected state, and 44px controls.

---

### Task 1: Paginated Safe History API

**Files:**
- Modify: `backend/src/us_stock_quant/application/run_manager.py`
- Modify: `backend/src/us_stock_quant/api/routes/ai_research.py`
- Modify: `backend/tests/api/test_ai_research_endpoints.py`

**Interfaces:**
- Consumes: `RunORM`, `TradingAgentsService.result(result_id)`, existing `ApiError` envelope.
- Produces: `RunManager.list(kind: str, limit: int = 20, cursor: str | None = None) -> tuple[list[dict[str, object]], str | None]` and `GET /api/v1/ai-research/runs?limit=<n>&cursor=<opaque>`.

- [ ] **Step 1: Write failing endpoint tests for page shape and report summary**

Extend `test_recent_runs_restore_the_latest_ai_task_after_a_client_remount` so the expected item includes timestamps and the summary whitelist:

```python
payload = response.json()
assert payload["next_cursor"] is None
assert payload["items"][0] == {
    "id": created.json()["run_id"],
    "kind": "ai_single_stock",
    "state": "succeeded",
    "progress": 1.0,
    "result_id": service.result_id,
    "error": None,
    "created_at": payload["items"][0]["created_at"],
    "updated_at": payload["items"][0]["updated_at"],
    "summary": {
        "ticker": "NVDA",
        "analysis_date": "2026-08-06",
        "depth": 2,
        "analysts": ["market", "news"],
        "signal": "Overweight",
    },
}
```

Add assertions that `complete_report`, `sections`, unknown keys, file paths, and credential-like values do not occur in `json.dumps(payload)`.

- [ ] **Step 2: Write failing pagination and damaged-result tests**

Insert 22 `ai_single_stock` rows plus one non-AI row through the test database. Give two rows the same `created_at` and different IDs. Request `limit=20`, then request the second page with `next_cursor`.

```python
first = client.get("/api/v1/ai-research/runs?limit=20").json()
second = client.get(
    "/api/v1/ai-research/runs",
    params={"limit": 20, "cursor": first["next_cursor"]},
).json()
ids = [item["id"] for item in first["items"] + second["items"]]
assert len(first["items"]) == 20
assert len(ids) == 22
assert len(set(ids)) == 22
assert all(item["kind"] == "ai_single_stock" for item in first["items"] + second["items"])
assert second["next_cursor"] is None
```

Add cases for a missing `result.json`, invalid JSON, wrong result ID, malformed summary fields, invalid cursor, `limit=0`, and `limit=51`. Missing or malformed results must return `summary: null`; malformed cursor must return a stable safe error without echoing the cursor.

- [ ] **Step 3: Run backend RED tests**

Run:

```bash
backend/.venv/bin/pytest backend/tests/api/test_ai_research_endpoints.py -q
```

Expected: the new summary, `next_cursor`, cursor validation, and second-page assertions fail because the endpoint still returns the old unpaginated run list.

- [ ] **Step 4: Implement opaque keyset pagination in `RunManager`**

Add URL-safe base64 JSON helpers that encode exactly `created_at` and `id`. Decode with strict object keys, strict string types, `datetime.fromisoformat`, and a nonblank ID. Convert every decode failure to a fixed `ValueError("invalid run cursor")` without preserving the raw exception chain.

Change the method to:

```python
def list(
    self,
    *,
    kind: str,
    limit: int = 20,
    cursor: str | None = None,
) -> tuple[list[dict[str, object]], str | None]:
    cursor_key = self._decode_cursor(cursor) if cursor is not None else None
    statement = select(RunORM).where(RunORM.kind == kind)
    if cursor_key is not None:
        created_at, run_id = cursor_key
        statement = statement.where(
            or_(
                RunORM.created_at < created_at,
                and_(RunORM.created_at == created_at, RunORM.id < run_id),
            )
        )
    rows = session.scalars(
        statement.order_by(RunORM.created_at.desc(), RunORM.id.desc()).limit(limit + 1)
    ).all()
    visible = rows[:limit]
    next_cursor = self._encode_cursor(visible[-1]) if len(rows) > limit else None
    return [self._serialize(run) for run in visible], next_cursor
```

Reject non-integer, boolean, and out-of-range limits before issuing the query.

- [ ] **Step 5: Implement the safe API page and summary extraction**

Accept `cursor: str | None = None` in `recent_runs`. Catch the fixed cursor `ValueError` and raise:

```python
raise ApiError(
    422,
    "invalid_ai_research_cursor",
    "AI research history cursor is invalid.",
) from None
```

For each successful item with a result ID, call `container.ai_research.result(result_id)` and construct a new dict only when all five summary fields have exact expected types and analysts are unique known values. Catch only `AiResearchResultError`, `OSError`, `json.JSONDecodeError`, `TypeError`, and `ValueError` at this summary boundary and return `None`. Never copy the full result object into the list response.

Return:

```python
return {
    "items": [_public_history_item(run, container) for run in runs],
    "next_cursor": next_cursor,
}
```

Sanitize any run error to `code`, `message`, `retryable`, and `details: {}` before returning it.

- [ ] **Step 6: Run backend GREEN and focused regressions**

Run:

```bash
backend/.venv/bin/pytest backend/tests/api/test_ai_research_endpoints.py backend/tests/api/test_async_runs.py -q
backend/.venv/bin/ruff check backend/src/us_stock_quant/application/run_manager.py backend/src/us_stock_quant/api/routes/ai_research.py backend/tests/api/test_ai_research_endpoints.py
backend/.venv/bin/ruff format --check backend/src/us_stock_quant/application/run_manager.py backend/src/us_stock_quant/api/routes/ai_research.py backend/tests/api/test_ai_research_endpoints.py
```

Expected: all selected tests pass; Ruff check and scoped format check report clean.

- [ ] **Step 7: Commit the backend page**

```bash
git add us-stock-quant/backend/src/us_stock_quant/application/run_manager.py \
  us-stock-quant/backend/src/us_stock_quant/api/routes/ai_research.py \
  us-stock-quant/backend/tests/api/test_ai_research_endpoints.py
git commit -m "feat: paginate AI research history"
```

---

### Task 2: Strict Frontend History Contract

**Files:**
- Modify: `frontend/src/api/contracts.ts`
- Modify: `frontend/src/api/client.ts`
- Modify: `frontend/src/api/client.test.ts`

**Interfaces:**
- Consumes: Task 1 response fields and the existing `Run`, `AiResearchAnalyst`, `ApiError`, and decoder helpers.
- Produces: `AiResearchHistorySummary`, `AiResearchHistoryItem`, `AiResearchHistoryPage`, and `ApiClient.aiResearchRuns(limit?: number, cursor?: string, signal?: AbortSignal)`.

- [ ] **Step 1: Write failing strict-decoder tests**

Update the AI client fixture to include timestamps, a safe summary, `next_cursor`, and hostile unknown nested fields. Assert the exact output:

```typescript
expect(runs).toEqual({
  items: [{
    id: "run-ai-1",
    kind: "ai_single_stock",
    state: "succeeded",
    progress: 1,
    result_id: "ai-11111111111111111111111111111111",
    error: null,
    created_at: "2026-08-11T01:00:00Z",
    updated_at: "2026-08-11T01:15:00Z",
    summary: {
      ticker: "NVDA",
      analysis_date: "2026-08-06",
      depth: 2,
      analysts: ["market", "news"],
      signal: "Overweight",
    },
  }],
  next_cursor: "opaque-page-2",
});
expect(JSON.stringify(runs)).not.toMatch(/raw_payload|secret|api_key|complete_report/i);
```

Add table-driven failures for unknown analyst, duplicate analyst, non-finite progress, invalid depth, non-string timestamp, wrong kind, non-array items, non-string cursor, and non-object summary.

- [ ] **Step 2: Write a failing cursor-query test**

Call:

```typescript
await client.aiResearchRuns(20, "opaque page/2");
expect(fetcher).toHaveBeenCalledWith(
  "/api/v1/ai-research/runs?limit=20&cursor=opaque%20page%2F2",
  expect.any(Object),
);
```

Also assert `limit=0`, `limit=51`, and a blank cursor fail before `fetcher` runs.

- [ ] **Step 3: Run frontend RED tests**

Run:

```bash
cd frontend && npm test -- --run src/api/client.test.ts
```

Expected: type or assertion failures because the client still returns `{items: Run[]}` and has no summary, cursor, or next-cursor decoder.

- [ ] **Step 4: Add dedicated contracts and strict decoder**

Add to `contracts.ts`:

```typescript
export interface AiResearchHistorySummary {
  ticker: string;
  analysis_date: string;
  depth: number;
  analysts: AiResearchAnalyst[];
  signal: string;
}

export interface AiResearchHistoryItem extends Run {
  kind: "ai_single_stock";
  created_at: string;
  updated_at: string;
  summary: AiResearchHistorySummary | null;
}

export interface AiResearchHistoryPage {
  items: AiResearchHistoryItem[];
  next_cursor: string | null;
}
```

Implement `decodeAiResearchHistorySummary`, `decodeAiResearchHistoryItem`, and `decodeAiResearchHistoryPage`. Reuse `decodeGenericRun`, then construct exact new objects. Require depth to be an integer from 1 through 3, analysts to be unique members of `AI_ANALYSTS`, `kind` to equal `ai_single_stock`, and `next_cursor` to be null or a nonblank string.

- [ ] **Step 5: Implement cursor-aware `aiResearchRuns`**

Use `URLSearchParams` so only an actual cursor is included:

```typescript
async aiResearchRuns(
  limit = 20,
  cursor?: string,
  signal?: AbortSignal,
): Promise<AiResearchHistoryPage> {
  if (!Number.isInteger(limit) || limit < 1 || limit > 50) {
    throw new ApiError(400, "invalid_request", "AI research run limit must be between 1 and 50.");
  }
  if (cursor !== undefined && cursor.trim() === "") {
    throw new ApiError(400, "invalid_request", "AI research history cursor cannot be blank.");
  }
  const query = new URLSearchParams({ limit: String(limit) });
  if (cursor !== undefined) query.set("cursor", cursor);
  return decodeAiResearchHistoryPage(await this.request<unknown>(
    `/api/v1/ai-research/runs?${query.toString()}`,
    { signal },
  ));
}
```

- [ ] **Step 6: Run frontend GREEN checks**

Run:

```bash
cd frontend && npm test -- --run src/api/client.test.ts
cd frontend && npm run typecheck
```

Expected: client tests and TypeScript build graph pass without warnings caused by this change.

- [ ] **Step 7: Commit the frontend contract**

```bash
git add us-stock-quant/frontend/src/api/contracts.ts \
  us-stock-quant/frontend/src/api/client.ts \
  us-stock-quant/frontend/src/api/client.test.ts
git commit -m "feat: decode AI research history"
```

---

### Task 3: History List, Load More, and Report Selection

**Files:**
- Modify: `frontend/src/features/ai-research/AiResearchPage.tsx`
- Modify: `frontend/src/features/ai-research/AiResearchPage.test.tsx`
- Modify: `frontend/src/styles/ai-research.css`

**Interfaces:**
- Consumes: `AiResearchHistoryItem`, `AiResearchHistoryPage`, `ApiClient.aiResearchRuns`, `ApiClient.aiResearchResult`, and existing current-run polling.
- Produces: an accessible `投研历史` region with append pagination and on-demand report reopening.

- [ ] **Step 1: Write failing rendered-history and selection tests**

Create two successful history items and render the page. Assert ticker, analysis date, depth, signal, localized state, and “查看报告” are visible. Click the older report and verify the result call and report replacement:

```typescript
await user.click(await screen.findByRole("button", { name: /查看 MSFT 报告/ }));
expect(aiResearchResult).toHaveBeenCalledWith(
  "ai-22222222222222222222222222222222",
  expect.any(AbortSignal),
);
expect(await screen.findByText("Historical MSFT decision")).toBeInTheDocument();
```

Assert the selected row exposes `aria-current="true"` or an equivalent selected-state attribute.

- [ ] **Step 2: Write failing load-more, dedupe, and retry tests**

Have the first call return 20 items and `next_cursor: "page-2"`; have the next call return one duplicate plus an older item and `next_cursor: null`. Click “加载更多” and assert:

```typescript
expect(aiResearchRuns).toHaveBeenNthCalledWith(2, 20, "page-2", expect.any(AbortSignal));
expect(screen.getAllByText("AAPL")).toHaveLength(1);
expect(screen.getByText("MSFT")).toBeInTheDocument();
expect(screen.queryByRole("button", { name: "加载更多" })).not.toBeInTheDocument();
```

Add a rejection on the second call. Verify the first page remains visible, a local alert appears, and retry calls the same cursor again.

- [ ] **Step 3: Write failing task-state synchronization and unavailable-report tests**

Cover queued, running, failed, and succeeded rows. A succeeded row with `summary: null` must display “报告不可读取” and have no report button. Submit a new run and assert its safe optimistic row appears first. When polling succeeds, assert only that row updates while an already loaded older page remains in the DOM.

- [ ] **Step 4: Run component RED tests**

Run:

```bash
cd frontend && npm test -- --run src/features/ai-research/AiResearchPage.test.tsx
```

Expected: failures for the missing history region, load-more control, selection, deduplication, and state synchronization.

- [ ] **Step 5: Implement isolated history state and callbacks**

Add state for `historyItems`, `nextCursor`, `historyLoading`, `historyLoadingMore`, `historyError`, and `selectedResultId`. Implement a stable merge helper outside the component:

```typescript
const HISTORY_STATE_LABELS: Record<AiResearchHistoryItem["state"], string> = {
  queued: "等待执行",
  running: "分析中",
  succeeded: "已完成",
  failed: "失败",
};

function historyStateLabel(item: AiResearchHistoryItem): string {
  if (item.state === "succeeded" && item.summary === null) return "报告不可读取";
  return HISTORY_STATE_LABELS[item.state];
}

function formatHistoryTime(value: string): string {
  return new Intl.DateTimeFormat("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

function mergeHistory(
  current: AiResearchHistoryItem[],
  incoming: AiResearchHistoryItem[],
): AiResearchHistoryItem[] {
  const byId = new Map(current.map((item) => [item.id, item]));
  for (const item of incoming) byId.set(item.id, item);
  return [...byId.values()];
}
```

The first-page effect requests engine status and history independently. It sets history state, then passes the first item to the existing monitor. `loadMore` uses the current cursor, appends with `mergeHistory`, and leaves the cursor unchanged on failure. Use an `AbortController` for each history request and abort on unmount:

```typescript
const loadMore = useCallback(async () => {
  const cursor = nextCursor;
  if (cursor === null || historyLoadingMore) return;
  const controller = new AbortController();
  historyRequest.current?.abort();
  historyRequest.current = controller;
  setHistoryLoadingMore(true);
  setHistoryError(null);
  try {
    const page = await api.aiResearchRuns(20, cursor, controller.signal);
    if (controller.signal.aborted) return;
    setHistoryItems((current) => mergeHistory(current, page.items));
    setNextCursor(page.next_cursor);
  } catch (error) {
    if (!controller.signal.aborted) {
      setHistoryError(error instanceof Error ? error.message : "无法加载更多投研历史");
    }
  } finally {
    if (!controller.signal.aborted) setHistoryLoadingMore(false);
  }
}, [api, historyLoadingMore, nextCursor]);
```

Keep full-report selection independent from `activeMonitor`:

```typescript
const openHistoryReport = useCallback(async (item: AiResearchHistoryItem) => {
  if (item.state !== "succeeded" || item.summary === null || !item.result_id) return;
  const controller = new AbortController();
  reportRequest.current?.abort();
  reportRequest.current = controller;
  setReportError(null);
  setSelectedResultId(item.result_id);
  try {
    const loaded = await api.aiResearchResult(item.result_id, controller.signal);
    if (!controller.signal.aborted) setResult(loaded);
  } catch (error) {
    if (!controller.signal.aborted) {
      setReportError(error instanceof Error ? error.message : "无法读取历史报告");
    }
  }
}, [api]);
```

Update a matching history row whenever `monitorRun` receives a newer `Run`. When a result loads, construct its five-field summary and update that row without replacing older pages. Add a safe optimistic item at submit time with current timestamps and `summary: null`.

- [ ] **Step 6: Render the accessible history region**

Render after `.ai-workspace` and before `AiResearchReport`:

```tsx
<section className="ai-history" aria-labelledby="ai-history-heading">
  <header className="ai-history-heading">
    <div>
      <p className="section-kicker">02 · RESEARCH HISTORY</p>
      <h2 id="ai-history-heading">投研历史</h2>
    </div>
    <p>本机保存 · 每次加载 20 条</p>
  </header>
  <div className="ai-history-list" role="list">
    {historyItems.map((item) => (
      <article
        className="ai-history-row"
        role="listitem"
        key={item.id}
        aria-current={result?.result_id === item.result_id ? "true" : undefined}
      >
        <div className="ai-history-symbol">
          <strong>{item.summary?.ticker ?? "未生成报告"}</strong>
          <span>{item.summary?.signal ?? historyStateLabel(item)}</span>
        </div>
        <div className="ai-history-meta">
          <time dateTime={item.summary?.analysis_date ?? item.created_at}>
            {item.summary?.analysis_date ?? formatHistoryTime(item.created_at)}
          </time>
          <span>{item.summary ? `深度 ${item.summary.depth}` : "—"}</span>
        </div>
        <span className={`ai-history-state state-${item.state}`}>
          {historyStateLabel(item)}
        </span>
        {item.state === "succeeded" && item.summary !== null && item.result_id ? (
          <button
            type="button"
            onClick={() => void openHistoryReport(item)}
            aria-label={`查看 ${item.summary.ticker} 报告`}
          >
            查看报告
          </button>
        ) : null}
      </article>
    ))}
  </div>
  {nextCursor !== null ? (
    <button type="button" className="ai-history-more" onClick={loadMore}>
      {historyLoadingMore ? "正在加载…" : "加载更多"}
    </button>
  ) : null}
</section>
```

Use explicit Chinese state labels: `等待执行`, `分析中`, `已完成`, `失败`, and `报告不可读取`. Give each report button an accessible name `查看 <ticker> 报告`. Number the complete report section kicker as `03 · PORTFOLIO DECISION` after inserting history.

- [ ] **Step 7: Add responsive Northstar styling**

Style `.ai-history` with the same surface, line, and radius tokens as the form. Use a five-column desktop grid and a two-row mobile layout at `max-width: 640px`. Set the load-more and report buttons to at least 44px high. Add `min-width: 0`, `overflow-wrap: anywhere`, and mobile grid rules so the section does not overflow 390px.

Use a subtle accent border/background for `[aria-current="true"]`. Do not add gradients, new badges unrelated to state, or decorative charts.

- [ ] **Step 8: Run component GREEN and frontend regression checks**

Run:

```bash
cd frontend && npm test -- --run src/features/ai-research/AiResearchPage.test.tsx src/api/client.test.ts src/components/components.test.tsx
cd frontend && npm test -- --run
cd frontend && npm run typecheck
cd frontend && npm run build
```

Expected: focused and full frontend tests, typecheck, and production build pass with no React act warnings introduced by this task.

- [ ] **Step 9: Commit the history experience**

```bash
git add us-stock-quant/frontend/src/features/ai-research/AiResearchPage.tsx \
  us-stock-quant/frontend/src/features/ai-research/AiResearchPage.test.tsx \
  us-stock-quant/frontend/src/styles/ai-research.css
git commit -m "feat: add AI research history"
```

---

### Task 4: Full Verification, Browser QA, and Repository Sync

**Files:**
- Verify all Task 1 through Task 3 files.
- Do not create committed screenshots, traces, temporary scripts, or QA reports.

**Interfaces:**
- Consumes: completed history API and rendered AI history experience.
- Produces: verified local main commits and the equivalent standalone `us-stock-quant/main` history.

- [ ] **Step 1: Run full automated gates**

Run:

```bash
make verify
node scripts/verify-no-secret.mjs
git diff --check -- us-stock-quant
```

Expected: backend and frontend tests pass, the explicit live provider smoke remains the only allowed skip, Ruff passes, TypeScript passes, the production build passes, the secret scanner reports no provider secrets, and diff check is clean.

- [ ] **Step 2: Verify the real desktop flow with the Browser plugin**

The flow under test is: `/ai-research` loads -> 20 or fewer recent local tasks render -> a successful older record opens its complete report -> a page reload restores the history and selected latest report.

At the normal desktop viewport verify:

- URL and title identify Northstar AI 投研;
- the DOM is nonblank and has no framework overlay;
- console warning/error logs contain no relevant app failure;
- history rows show real local records and no secret/raw fields;
- clicking a successful row changes the visible report;
- load-more appears only when `next_cursor` is non-null;
- a screenshot shows aligned rows, readable states, and a clear selected record.

- [ ] **Step 3: Verify the 390px mobile flow**

Use the Browser viewport capability at 390px width. Verify history metadata stacks without horizontal overflow, report and load-more controls remain at least 44px high, the mobile navigation remains usable, and selecting a history item opens the report below the list. Reset the viewport override after the check.

- [ ] **Step 4: Inspect scope and commit any verification-only repair**

If Browser QA reveals a defect, add a failing component test before the smallest repair, then rerun Tasks 3 and 4 gates. Stage only files named in this plan. Confirm with:

```bash
git status --short -- us-stock-quant
git diff --cached --name-only
git diff --cached --check
```

- [ ] **Step 5: Create and verify the standalone subtree commit**

From `/Users/weiyuan/jinrong`:

```bash
git subtree split --prefix=us-stock-quant -b codex/us-stock-quant-sync-ai-history
git fetch us-stock main
git merge-base --is-ancestor us-stock/main codex/us-stock-quant-sync-ai-history
git diff --name-status us-stock/main..codex/us-stock-quant-sync-ai-history
```

Expected: the remote main is an ancestor and the diff contains only the approved design, plan, backend history, frontend contract, page, style, and test files.

- [ ] **Step 6: Push and clean the exact temporary branch**

```bash
git push us-stock codex/us-stock-quant-sync-ai-history:main
git branch -D codex/us-stock-quant-sync-ai-history
```

Expected: GitHub `Weiyuan305/us-stock-quant` main advances successfully; the temporary local split branch is removed; `git status --short -- us-stock-quant` is empty.
