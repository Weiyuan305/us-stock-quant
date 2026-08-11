import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ApiClient } from "../../api/client";
import type {
  NewsEventDetail,
  NewsEventPage,
  NewsEventSummary,
  NewsStatus,
  Run,
} from "../../api/contracts";
import { ApiProvider } from "../../app/ApiProvider";
import newsStyles from "../../styles/news.css?raw";
import { formatNewsDateTime } from "./NewsEventCard";
import { NewsPage } from "./NewsPage";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function localClock(value: string): string {
  const date = new Date(value);
  return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

function localCompactDateTime(value: string): string {
  const date = new Date(value);
  return `${date.getMonth() + 1}/${date.getDate()} ${localClock(value)}`;
}

const criticalEvent: NewsEventSummary = {
  id: "event-critical",
  cluster_id: "cluster-private-value",
  version: 2,
  title: "苹果提交重大事项申报",
  summary: "苹果向 SEC 提交重大事项申报，涉及公司治理调整。",
  event_type: "sec_filing",
  importance: "critical",
  importance_score: 91,
  importance_reasons: [
    { rule: "official_filing", points: 45, reason: "监管披露关联" },
    { rule: "holding", points: 30, reason: "影响当前持仓" },
  ],
  official: true,
  conflicting_sources: true,
  low_confidence: false,
  published_at: "2026-08-07T12:40:00Z",
  event_at: null,
  first_seen_at: "2026-08-07T12:42:00Z",
  last_seen_at: "2026-08-07T12:49:00Z",
  symbols: [
    { ticker: "OTHER", confidence: 0.96, match_basis: "alias", is_holding: false, is_top30: false },
    { ticker: "TOP.30", confidence: 0.95, match_basis: "issuer", is_holding: false, is_top30: true },
    { ticker: "BRK.B", confidence: 0.88, match_basis: "issuer", is_holding: true, is_top30: true },
  ],
  source_count: 3,
  ai: {
    state: "succeeded",
    summary_zh: "AI 摘要不会覆盖已有人工摘要。",
    impact_direction: "uncertain",
    horizon: "weeks",
    created_at: "2026-08-07T12:50:00Z",
  },
};

const highEvent: NewsEventSummary = {
  ...criticalEvent,
  id: "event-high",
  cluster_id: "cluster-high",
  version: 1,
  title: "英伟达公布季度业绩与指引",
  summary: null,
  event_type: "earnings",
  importance: "high",
  importance_score: 70,
  importance_reasons: [{ rule: "earnings", points: 35, reason: "临近财报窗口" }],
  official: false,
  conflicting_sources: false,
  published_at: "2026-08-07T13:20:00Z",
  first_seen_at: "2026-08-07T13:25:00Z",
  last_seen_at: "2026-08-07T13:25:00Z",
  symbols: [{ ticker: "NVDA", confidence: 0.93, match_basis: "issuer", is_holding: false, is_top30: true }],
  source_count: 1,
  ai: {
    state: "succeeded",
    summary_zh: "英伟达公布最新季度业绩及下一季度指引。",
    impact_direction: "mixed",
    horizon: "days",
    created_at: "2026-08-07T13:30:00Z",
  },
};

const normalEvent: NewsEventSummary = {
  ...criticalEvent,
  id: "event-normal",
  cluster_id: "cluster-normal",
  version: 1,
  title: "美联储官员发表公开讲话",
  summary: null,
  event_type: "macro",
  importance: "normal",
  importance_score: 25,
  importance_reasons: [{ rule: "macro", points: 10, reason: "宏观政策动态" }],
  official: false,
  conflicting_sources: false,
  low_confidence: false,
  published_at: "2026-08-07T14:00:00Z",
  first_seen_at: "2026-08-07T14:05:00Z",
  last_seen_at: "2026-08-07T14:05:00Z",
  symbols: [],
  source_count: 2,
  ai: null,
};

const lowConfidenceEvent: NewsEventSummary = {
  ...normalEvent,
  id: "event-review",
  cluster_id: "cluster-review",
  title: "供应链消息仍待确认",
  importance: "low_confidence",
  importance_score: 34,
  low_confidence: true,
  first_seen_at: "2026-08-07T14:10:00Z",
  symbols: [{ ticker: "TSLA", confidence: 0.7, match_basis: "name", is_holding: false, is_top30: false }],
  source_count: 1,
};

const snapshot = {
  mode: "demo" as const,
  universe_id: "universe-safe",
  universe_source: "latest_successful_screening",
  screening_id: "screening-safe",
  market_snapshot_id: "market-safe",
  created_at: "2026-08-07T12:00:00Z",
  universe_count: 120,
  holding_count: 4,
};

const firstPage: NewsEventPage = {
  items: [normalEvent, criticalEvent, lowConfidenceEvent, highEvent],
  next_cursor: "cursor-next",
  snapshot,
};

const healthyStatus: NewsStatus = {
  mode: "demo",
  market_phase: "pre_market",
  generated_at: "2026-08-07T12:50:00Z",
  last_successful_snapshot: snapshot,
  next_fixed_slot: { name: "08:45", scheduled_for: "2026-08-07T12:45:00Z" },
  stale_age_seconds: 600,
  coverage: { universe_count: 120, symbols_checked: 96, symbols_pending: 24 },
  sources: [
    { provider: "sec", configured: true, state: "healthy", last_success_at: "2026-08-07T12:42:00Z", retry_after: null, message: "运行正常" },
    { provider: "finnhub", configured: true, state: "degraded", last_success_at: "2026-08-07T11:40:00Z", retry_after: null, message: "部分可用" },
    { provider: "marketaux", configured: false, state: "unconfigured", last_success_at: null, retry_after: null, message: "尚未配置" },
  ],
  upcoming_earnings: {
    state: "available",
    count: 2,
    items: [
      { id: "earn-1", title: "NVDA 财报", event_type: "earnings", event_at: "2026-08-09T20:00:00Z", symbols: ["NVDA"] },
      { id: "earn-2", title: "AAPL 财报", event_type: "earnings", event_at: "2026-08-10T20:00:00Z", symbols: ["AAPL"] },
    ],
  },
  event_count: 4,
};

const detail: NewsEventDetail = {
  ...criticalEvent,
  sources: [
    {
      id: "provider-internal-id-must-not-render",
      provider: "sec",
      source_name: "美国证券交易委员会",
      url: "https://www.sec.gov/example",
      title: "Apple Inc. 8-K filing",
      excerpt: "监管文件摘要",
      published_at: "2026-08-07T12:40:00Z",
      event_at: null,
      is_official: true,
    },
  ],
  versions: [
    { id: "version-internal-hash-must-not-render", version: 2, title: "苹果提交重大事项申报", event_type: "sec_filing", importance: "critical", importance_score: 91, published_at: "2026-08-07T12:40:00Z", created_at: "2026-08-07T12:49:00Z" },
    { id: "version-old", version: 1, title: "苹果提交申报文件", event_type: "sec_filing", importance: "high", importance_score: 70, published_at: "2026-08-07T12:40:00Z", created_at: "2026-08-07T12:42:00Z" },
  ],
  ai_analysis: {
    id: "analysis-private-id",
    event_id: "event-critical",
    event_version: 2,
    prompt_version: "news-v1",
    model: "research-model",
    state: "succeeded",
    analysis: {
      summary_zh: "该申报涉及公司治理与资本结构。",
      confirmed_facts: ["公司已提交 8-K"],
      impact_direction: "uncertain",
      horizon: "weeks",
      catalysts: ["后续公告"],
      risks: ["资本结构变化"],
      uncertainties: ["具体条款尚未披露"],
      needs_human_review: ["核对附件条款"],
    },
    safe_error: null,
    created_at: "2026-08-07T12:50:00Z",
  },
};

function makeClient(overrides: Partial<ApiClient> = {}) {
  return {
    newsStatus: vi.fn(async () => healthyStatus),
    newsEvents: vi.fn(async () => firstPage),
    newsEvent: vi.fn(async () => detail),
    refreshNews: vi.fn(async () => ({
      id: "run-refresh",
      kind: "news_refresh",
      state: "succeeded",
      progress: 1,
    } satisfies Run)),
    ...overrides,
  } as unknown as ApiClient;
}

function renderNews(client = makeClient()) {
  return render(<ApiProvider client={client}><NewsPage /></ApiProvider>);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  document.body.style.overflow = "";
});

describe("NewsPage layout contracts", () => {
  it("keeps one accessible full value while exposing same-day desktop and mobile time variants", async () => {
    const view = renderNews();
    await screen.findByText(criticalEvent.title);

    const snapshotValue = screen.getByText("最近成功快照").closest(".news-operation-item")?.querySelector(".news-operation-time");
    const nextValue = screen.getByText("下次更新").closest(".news-operation-item")?.querySelector(".news-operation-time");
    const fullSnapshot = formatNewsDateTime(snapshot.created_at);
    const fullNext = `${healthyStatus.next_fixed_slot.name} · ${formatNewsDateTime(healthyStatus.next_fixed_slot.scheduled_for)}`;

    expect(snapshotValue).toHaveAccessibleName(fullSnapshot);
    expect(snapshotValue).toHaveAttribute("title", fullSnapshot);
    expect(snapshotValue?.querySelector(".news-operation-time-desktop")).toHaveTextContent(fullSnapshot);
    expect(snapshotValue?.querySelector(".news-operation-time-mobile")).toHaveTextContent(localClock(snapshot.created_at));
    expect(nextValue).toHaveAccessibleName(fullNext);
    expect(nextValue).toHaveAttribute("title", fullNext);
    expect(nextValue?.querySelector(".news-operation-time-desktop")).toHaveTextContent(fullNext);
    expect(nextValue?.querySelector(".news-operation-time-mobile")).toHaveTextContent(`${healthyStatus.next_fixed_slot.name} · ${localClock(healthyStatus.next_fixed_slot.scheduled_for)}`);
    expect(view.container.querySelectorAll(".news-operation-time [aria-hidden=\"true\"]")).toHaveLength(4);
  });

  it("includes local month and day in cross-day compact operational times", async () => {
    const snapshotAt = "2026-08-07T12:00:00Z";
    const nextAt = "2026-08-12T12:15:00Z";
    const crossDayStatus: NewsStatus = {
      ...healthyStatus,
      generated_at: "2026-08-10T12:00:00Z",
      last_successful_snapshot: { ...snapshot, created_at: snapshotAt },
      next_fixed_slot: { name: "09:15", scheduled_for: nextAt },
    };
    renderNews(makeClient({ newsStatus: vi.fn(async () => crossDayStatus) } as Partial<ApiClient>));
    await screen.findByText(criticalEvent.title);

    const snapshotCompact = screen.getByText("最近成功快照").closest(".news-operation-item")?.querySelector(".news-operation-time-mobile");
    const nextCompact = screen.getByText("下次更新").closest(".news-operation-item")?.querySelector(".news-operation-time-mobile");
    expect(snapshotCompact).toHaveTextContent(localCompactDateTime(snapshotAt));
    expect(nextCompact).toHaveTextContent(`09:15 · ${localCompactDateTime(nextAt)}`);
  });

  it("uses one visible in-bounds axis contract for the timeline line and markers", () => {
    const timelineRule = newsStyles.match(/\.news-timeline\s*\{([^}]*)\}/)?.[1] ?? "";
    const lineRule = newsStyles.match(/\.news-timeline::before\s*\{([^}]*)\}/)?.[1] ?? "";
    const markerRule = newsStyles.match(/\.news-timeline-marker\s*\{([^}]*)\}/)?.[1] ?? "";
    const pageRule = newsStyles.match(/\.news-page\s*\{([^}]*)\}/)?.[1] ?? "";

    expect(timelineRule).toContain("--news-timeline-gutter: 32px");
    expect(timelineRule).toContain("--news-timeline-axis: 13px");
    expect(timelineRule).toContain("--news-timeline-marker-size: 13px");
    expect(timelineRule).toContain("padding-left: var(--news-timeline-gutter)");
    expect(lineRule).toContain("left: var(--news-timeline-axis)");
    expect(markerRule).toContain("left: calc(var(--news-timeline-axis) - var(--news-timeline-gutter) - var(--news-timeline-marker-size) / 2)");
    expect(newsStyles).toContain("--news-timeline-gutter: 25px");
    expect(newsStyles).toContain("--news-timeline-axis: 8px");
    expect(pageRule).not.toContain("overflow-x");
  });

  it("renders source health as a non-collapsible desktop section", async () => {
    const view = renderNews();
    await screen.findByText(criticalEvent.title);

    expect(view.container.querySelector("section.news-source-health")).not.toBeNull();
    expect(view.container.querySelector("details.news-source-health")).toBeNull();
  });

  it("renders source health as a collapsed details disclosure on mobile", async () => {
    vi.stubGlobal("matchMedia", vi.fn((query: string) => ({
      matches: query === "(max-width: 760px)",
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })));
    const view = renderNews();
    await screen.findByText(criticalEvent.title);

    const disclosure = view.container.querySelector("details.news-source-health");
    expect(disclosure).not.toBeNull();
    expect(disclosure).not.toHaveAttribute("open");
    expect(view.container.querySelector("section.news-source-health")).toBeNull();
  });
});

describe("NewsPage data ownership", () => {
  it("starts status and list concurrently with separate signals and aborts both on unmount", () => {
    const statusRequest = deferred<NewsStatus>();
    const listRequest = deferred<NewsEventPage>();
    const newsStatus = vi.fn((_signal?: AbortSignal) => statusRequest.promise);
    const newsEvents = vi.fn((_filters: object, _signal?: AbortSignal) => listRequest.promise);
    const view = renderNews(makeClient({ newsStatus, newsEvents } as Partial<ApiClient>));

    expect(newsStatus).toHaveBeenCalledTimes(1);
    expect(newsEvents).toHaveBeenCalledTimes(1);
    const statusSignal = newsStatus.mock.calls[0][0];
    const listSignal = newsEvents.mock.calls[0][1];
    expect(statusSignal).toBeInstanceOf(AbortSignal);
    expect(listSignal).toBeInstanceOf(AbortSignal);
    expect(statusSignal).not.toBe(listSignal);
    expect(screen.getByRole("heading", { name: "新闻与事件" })).toBeVisible();
    expect(screen.getByText("正在载入新闻与来源状态…")).toBeVisible();

    view.unmount();
    expect(statusSignal?.aborted).toBe(true);
    expect(listSignal?.aborted).toBe(true);
  });

  it("renders importance-first stable ordering with exact audit cues, reasons, and absolute times", async () => {
    renderNews();

    const cards = await screen.findAllByTestId("news-event-card");
    expect(cards.map((card) => within(card).getByRole("heading").textContent)).toEqual([
      criticalEvent.title,
      highEvent.title,
      lowConfidenceEvent.title,
      normalEvent.title,
    ]);
    expect(cards[0]).toHaveTextContent("重大");
    expect(cards[0]).toHaveTextContent("官方");
    expect(cards[0]).toHaveTextContent("跨来源确认");
    expect(cards[0]).toHaveTextContent("来源冲突");
    expect(cards[0]).toHaveTextContent("监管披露关联");
    expect(cards[2]).toHaveTextContent("待复核");
    const formatter = new Intl.DateTimeFormat("zh-CN", {
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
    });
    expect(cards[0]).toHaveTextContent(`发布时间 ${formatter.format(new Date(criticalEvent.published_at))}`);
    expect(cards[0]).toHaveTextContent(`首次发现 ${formatter.format(new Date(criticalEvent.first_seen_at))}`);
    expect(cards[1]).toHaveTextContent("英伟达公布最新季度业绩及下一季度指引。");
    expect(cards[0]).not.toHaveTextContent("AI 摘要不会覆盖已有人工摘要。");
  });

  it("maps all six filters exactly", async () => {
    const user = userEvent.setup();
    const newsEvents = vi.fn(async (_filters: object, _signal?: AbortSignal) => firstPage);
    renderNews(makeClient({ newsEvents } as Partial<ApiClient>));
    await screen.findAllByTestId("news-event-card");

    expect(newsEvents.mock.calls[0][0]).toEqual({ importance: ["critical", "high", "low_confidence"] });
    const cases = [
      ["持仓", { scope: "holdings" }],
      ["候选股", { scope: "top30" }],
      ["官方公告", { official_only: true }],
      ["财报", { event_type: ["earnings"] }],
      ["全部事件", {}],
      ["需要关注", { importance: ["critical", "high", "low_confidence"] }],
    ] as const;
    for (const [index, [label, filters]] of cases.entries()) {
      await user.click(screen.getByRole("button", { name: label }));
      await waitFor(() => expect(newsEvents).toHaveBeenCalledTimes(index + 2));
      expect(newsEvents.mock.calls.at(-1)?.[0]).toEqual(filters);
    }
  });

  it("keeps the last successful list during reload and ignores an aborted stale filter response", async () => {
    const user = userEvent.setup();
    const holding = deferred<NewsEventPage>();
    const all = deferred<NewsEventPage>();
    const newsEvents = vi.fn((filters: Record<string, unknown>, signal?: AbortSignal) => {
      if (filters.scope === "holdings") return holding.promise;
      if (Object.keys(filters).length === 0) return all.promise;
      return Promise.resolve(firstPage);
    });
    renderNews(makeClient({ newsEvents } as Partial<ApiClient>));
    expect(await screen.findByText(criticalEvent.title)).toBeVisible();

    await user.click(screen.getByRole("button", { name: "持仓" }));
    expect(screen.getByText(criticalEvent.title)).toBeVisible();
    expect(screen.getByRole("group", { name: "新闻筛选" })).toHaveAttribute("aria-busy", "true");
    const holdingSignal = newsEvents.mock.calls.at(-1)?.[1];

    await user.click(screen.getByRole("button", { name: "全部事件" }));
    expect(holdingSignal?.aborted).toBe(true);
    await act(async () => holding.resolve({ ...firstPage, items: [{ ...highEvent, title: "过期持仓响应" }] }));
    expect(screen.queryByText("过期持仓响应")).not.toBeInTheDocument();
    await act(async () => all.resolve({ ...firstPage, items: [{ ...normalEvent, title: "最新全部事件" }] }));
    expect(await screen.findByText("最新全部事件")).toBeVisible();
  });

  it("keeps the last successful list and prevents mismatched pagination after a filter reload fails", async () => {
    const user = userEvent.setup();
    const newsEvents = vi.fn((filters: Record<string, unknown>) => {
      if (filters.scope === "holdings") return Promise.reject(new Error("持仓筛选暂不可用"));
      return Promise.resolve(firstPage);
    });
    renderNews(makeClient({ newsEvents } as Partial<ApiClient>));
    expect(await screen.findByText(criticalEvent.title)).toBeVisible();

    await user.click(screen.getByRole("button", { name: "持仓" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("持仓筛选暂不可用");
    expect(screen.getByText(criticalEvent.title)).toBeVisible();
    expect(screen.queryByRole("button", { name: "加载更多" })).not.toBeInTheDocument();
  });
});

describe("NewsPage explicit states", () => {
  it("distinguishes valid empty coverage, pending coverage, no universe, partial, and stale states", async () => {
    renderNews(makeClient({
      newsEvents: vi.fn(async () => ({ ...firstPage, items: [], next_cursor: null })),
      newsStatus: vi.fn(async () => ({
        ...healthyStatus,
        coverage: { universe_count: 120, symbols_checked: 120, symbols_pending: 0 },
        event_count: 0,
        sources: healthyStatus.sources.map((source) => ({ ...source, configured: true, state: "healthy" as const })),
      })),
    } as Partial<ApiClient>));
    expect(await screen.findByText("没有符合当前筛选的新闻事件")).toBeVisible();
    expect(screen.getAllByText(/已检查 120\/120/)).toHaveLength(2);
    expect(screen.queryByText(/覆盖仍有缺口/)).not.toBeInTheDocument();

    cleanup();
    renderNews(makeClient({
      newsEvents: vi.fn(async () => ({ ...firstPage, items: [], next_cursor: null })),
      newsStatus: vi.fn(async () => ({ ...healthyStatus, coverage: { universe_count: 120, symbols_checked: 90, symbols_pending: 30 } })),
    } as Partial<ApiClient>));
    expect(await screen.findByText(/覆盖仍有缺口/)).toBeVisible();

    cleanup();
    renderNews(makeClient({
      newsEvents: vi.fn(async () => ({ ...firstPage, items: [], next_cursor: null, snapshot: { ...snapshot, universe_id: null, universe_count: 0 } })),
      newsStatus: vi.fn(async () => ({ ...healthyStatus, last_successful_snapshot: null, coverage: { universe_count: 0, symbols_checked: 0, symbols_pending: 0 } })),
    } as Partial<ApiClient>));
    expect(await screen.findByText("需要先生成筛股股票池")).toBeVisible();

    cleanup();
    renderNews(makeClient({ newsStatus: vi.fn(async () => ({ ...healthyStatus, stale_age_seconds: 7_500 })) } as Partial<ApiClient>));
    expect(await screen.findByText(/快照已陈旧/)).toBeVisible();
    expect(screen.getByText(/2 小时 5 分钟/)).toBeVisible();
    expect((await screen.findAllByText("部分可用")).length).toBeGreaterThan(0);
    expect(screen.getByText("尚未配置")).toBeVisible();
  });

  it("keeps either successful side and renders a safe retryable total failure", async () => {
    renderNews(makeClient({ newsStatus: vi.fn(async () => { throw new Error("status private raw details"); }) } as Partial<ApiClient>));
    expect(await screen.findByText(criticalEvent.title)).toBeVisible();
    expect(screen.getByText("来源与覆盖状态暂不可用")).toBeVisible();
    expect(screen.queryByText(/status private raw details/)).not.toBeInTheDocument();

    cleanup();
    renderNews(makeClient({ newsEvents: vi.fn(async () => { throw new Error("list private raw details"); }) } as Partial<ApiClient>));
    expect(await screen.findByText("来源健康")).toBeVisible();
    expect(screen.getByText("新闻列表暂不可用")).toBeVisible();

    cleanup();
    const client = makeClient({
      newsStatus: vi.fn(async () => { throw new Error("status secret hash"); }),
      newsEvents: vi.fn(async () => { throw new Error("list provider payload"); }),
    } as Partial<ApiClient>);
    renderNews(client);
    expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法载入新闻与来源状态");
    expect(screen.queryByText(/secret hash|provider payload/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(client.newsStatus).toHaveBeenCalledTimes(2);
    expect(client.newsEvents).toHaveBeenCalledTimes(2);
  });
});

describe("NewsPage rail, pagination, and refresh", () => {
  it("derives unique loaded affected symbols and uses real upcoming, coverage, and source fixtures", async () => {
    renderNews();
    expect(await screen.findByText("持仓受影响")).toBeVisible();
    expect(screen.getByText("1", { selector: ".news-rail-value" })).toBeVisible();
    expect(screen.getByText(/当前加载新闻涉及 1 只 · 已跟踪持仓 4 只/)).toBeVisible();
    expect(screen.getByText("Top 30 受影响")).toBeVisible();
    expect(screen.getByText(/当前已加载事件 · 3 只股票/)).toBeVisible();
    expect(screen.getByText("临近财报")).toBeVisible();
    expect(screen.getByText(/2 个待发生事件/)).toBeVisible();
    expect(screen.getByText(/已检查 96\/120/)).toBeVisible();
    expect(screen.getByText("sec")).toBeVisible();
    expect(screen.getByText("finnhub")).toBeVisible();
    expect(screen.getByText("marketaux")).toBeVisible();
  });

  it("shows the current list snapshot holding count instead of an older status snapshot", async () => {
    renderNews(makeClient({
      newsStatus: vi.fn(async () => ({
        ...healthyStatus,
        last_successful_snapshot: { ...snapshot, holding_count: 1 },
      })),
    } as Partial<ApiClient>));

    expect(await screen.findByText(/已跟踪持仓 4 只/)).toBeVisible();
    expect(screen.queryByText(/已跟踪持仓 1 只/)).not.toBeInTheDocument();
  });

  it("labels all configured unavailable providers as unavailable", async () => {
    const view = renderNews(makeClient({
      newsStatus: vi.fn(async () => ({
        ...healthyStatus,
        sources: [
          { ...healthyStatus.sources[0], state: "unavailable" as const },
          { ...healthyStatus.sources[1], state: "unavailable" as const },
          healthyStatus.sources[2],
        ],
      })),
    } as Partial<ApiClient>));
    await screen.findByText(criticalEvent.title);

    expect(view.container.querySelector(".news-source-overall")).toHaveTextContent("不可用");
  });

  it("labels mixed healthy and unavailable configured providers as partially available", async () => {
    const view = renderNews(makeClient({
      newsStatus: vi.fn(async () => ({
        ...healthyStatus,
        sources: [
          healthyStatus.sources[0],
          { ...healthyStatus.sources[1], state: "unavailable" as const },
          healthyStatus.sources[2],
        ],
      })),
    } as Partial<ApiClient>));
    await screen.findByText(criticalEvent.title);

    expect(view.container.querySelector(".news-source-overall")).toHaveTextContent("部分可用");
  });

  it("shows the precise safe source failure and its automatic retry time", async () => {
    renderNews(makeClient({
      newsStatus: vi.fn(async () => ({
        ...healthyStatus,
        sources: [
          {
            ...healthyStatus.sources[0],
            state: "degraded" as const,
            message: "来源触发限流，系统将自动重试。",
            retry_after: "2026-08-07T13:05:00Z",
          },
        ],
      })),
    } as Partial<ApiClient>));

    expect(await screen.findByText("来源触发限流，系统将自动重试。")).toBeVisible();
    expect(screen.getByText(/下次重试.*2026/)).toBeVisible();
  });

  it("passes cursor, appends unique events, re-sorts, and preserves data on pagination failure", async () => {
    const user = userEvent.setup();
    const newsEvents = vi.fn()
      .mockResolvedValueOnce(firstPage)
      .mockResolvedValueOnce({
        ...firstPage,
        items: [criticalEvent, { ...highEvent, id: "event-new-critical", title: "新增重大事件", importance: "critical", first_seen_at: "2026-08-07T15:00:00Z" }],
        next_cursor: "cursor-final",
      })
      .mockRejectedValueOnce(new Error("safe pagination failure"));
    renderNews(makeClient({ newsEvents } as Partial<ApiClient>));
    await screen.findByText(criticalEvent.title);

    await user.click(screen.getByRole("button", { name: "加载更多" }));
    await screen.findByText("新增重大事件");
    expect(newsEvents.mock.calls[1][0]).toEqual({
      importance: ["critical", "high", "low_confidence"],
      cursor: "cursor-next",
    });
    const cards = screen.getAllByTestId("news-event-card");
    expect(cards).toHaveLength(5);
    expect(within(cards[0]).getByRole("heading")).toHaveTextContent("新增重大事件");

    await user.click(screen.getByRole("button", { name: "加载更多" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("safe pagination failure");
    expect(screen.getAllByTestId("news-event-card")).toHaveLength(5);
  });

  it("releases pagination loading when a filter first-page request takes ownership", async () => {
    const user = userEvent.setup();
    const pagination = deferred<NewsEventPage>();
    const newsEvents = vi.fn()
      .mockResolvedValueOnce(firstPage)
      .mockImplementationOnce((_filters: object, _signal?: AbortSignal) => pagination.promise)
      .mockResolvedValueOnce(firstPage);
    renderNews(makeClient({ newsEvents } as Partial<ApiClient>));
    await screen.findByText(criticalEvent.title);

    await user.click(screen.getByRole("button", { name: "加载更多" }));
    const paginationSignal = newsEvents.mock.calls[1][1] as AbortSignal;
    expect(screen.getByRole("button", { name: "加载中…" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "持仓" }));
    await waitFor(() => expect(newsEvents).toHaveBeenCalledTimes(3));

    expect(paginationSignal.aborted).toBe(true);
    expect(await screen.findByRole("button", { name: "加载更多" })).toBeEnabled();
  });

  it("releases pagination loading when refresh reloads the current first page", async () => {
    const user = userEvent.setup();
    const pagination = deferred<NewsEventPage>();
    const newsEvents = vi.fn()
      .mockResolvedValueOnce(firstPage)
      .mockImplementationOnce((_filters: object, _signal?: AbortSignal) => pagination.promise)
      .mockResolvedValueOnce(firstPage);
    renderNews(makeClient({ newsEvents } as Partial<ApiClient>));
    await screen.findByText(criticalEvent.title);

    await user.click(screen.getByRole("button", { name: "加载更多" }));
    const paginationSignal = newsEvents.mock.calls[1][1] as AbortSignal;
    expect(screen.getByRole("button", { name: "加载中…" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "手动刷新" }));
    await waitFor(() => expect(newsEvents).toHaveBeenCalledTimes(3));

    expect(paginationSignal.aborted).toBe(true);
    expect(await screen.findByRole("button", { name: "加载更多" })).toBeEnabled();
  });

  it("runs manual refresh once, disables it, then reloads status and the current first page without claiming full success", async () => {
    const user = userEvent.setup();
    const refresh = deferred<Run>();
    const degradedStatus = {
      ...healthyStatus,
      sources: healthyStatus.sources.map((source, index) => index === 0 ? { ...source, state: "degraded" as const, message: "刷新后仍部分可用" } : source),
    };
    const newsStatus = vi.fn().mockResolvedValueOnce(healthyStatus).mockResolvedValueOnce(degradedStatus);
    const newsEvents = vi.fn(async () => firstPage);
    const refreshNews = vi.fn(() => refresh.promise);
    renderNews(makeClient({ newsStatus, newsEvents, refreshNews } as Partial<ApiClient>));
    await screen.findByText(criticalEvent.title);

    const refreshButton = screen.getByRole("button", { name: "手动刷新" });
    await user.click(refreshButton);
    expect(refreshNews).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "刷新中…" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "刷新中…" }));
    expect(refreshNews).toHaveBeenCalledTimes(1);

    await act(async () => refresh.resolve({ id: "run-refresh", kind: "news_refresh", state: "succeeded", progress: 1 }));
    await waitFor(() => expect(newsStatus).toHaveBeenCalledTimes(2));
    expect(newsEvents).toHaveBeenCalledTimes(2);
    expect(screen.getByText("刷新后仍部分可用")).toBeVisible();
    expect(screen.queryByText("刷新成功")).not.toBeInTheDocument();
  });

  it("does not mix stale rail data with an unavailable status after refresh", async () => {
    const user = userEvent.setup();
    const newsStatus = vi.fn()
      .mockResolvedValueOnce(healthyStatus)
      .mockRejectedValueOnce(new Error("status refresh unavailable"));
    renderNews(makeClient({ newsStatus } as Partial<ApiClient>));
    expect(await screen.findByText(/已检查 96\/120/)).toBeVisible();
    expect(screen.getByText(/2 个待发生事件/)).toBeVisible();
    expect(screen.getByText("sec")).toBeVisible();

    await user.click(screen.getByRole("button", { name: "手动刷新" }));

    expect(await screen.findByText("覆盖状态暂不可用")).toBeVisible();
    expect(screen.getByText("来源与覆盖状态暂不可用")).toBeVisible();
    expect(screen.queryByText(/已检查 96\/120/)).not.toBeInTheDocument();
    expect(screen.queryByText(/2 个待发生事件/)).not.toBeInTheDocument();
    expect(screen.queryByText("sec")).not.toBeInTheDocument();
  });
});

describe("NewsPage event detail", () => {
  it("fetches only after activation, aborts close/selection, and renders exact auditable detail", async () => {
    const user = userEvent.setup();
    const firstDetail = deferred<NewsEventDetail>();
    const newsEvent = vi.fn((id: string, _signal?: AbortSignal) => id === criticalEvent.id ? firstDetail.promise : Promise.resolve({ ...detail, ...highEvent, sources: detail.sources, versions: detail.versions }));
    renderNews(makeClient({ newsEvent } as Partial<ApiClient>));
    await screen.findByText(criticalEvent.title);
    expect(newsEvent).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: `查看事件详情：${criticalEvent.title}` }));
    expect(newsEvent).toHaveBeenCalledTimes(1);
    const firstSignal = newsEvent.mock.calls[0][1];
    expect(await screen.findByRole("dialog")).toHaveTextContent("正在载入事件详情…");
    await user.click(screen.getByRole("button", { name: "关闭事件详情" }));
    expect(firstSignal?.aborted).toBe(true);

    await user.click(screen.getByRole("button", { name: `查看事件详情：${criticalEvent.title}` }));
    const secondSignal = newsEvent.mock.calls[1][1];
    await user.click(screen.getByRole("button", { name: `查看事件详情：${highEvent.title}` }));
    expect(secondSignal?.aborted).toBe(true);
    expect(newsEvent).toHaveBeenLastCalledWith(highEvent.id, expect.any(AbortSignal));

    await user.click(screen.getByRole("button", { name: "关闭事件详情" }));
    await user.click(screen.getByRole("button", { name: `查看事件详情：${criticalEvent.title}` }));
    await act(async () => firstDetail.resolve(detail));
    const dialog = await screen.findByRole("dialog", { name: criticalEvent.title });
    expect(within(dialog).getByRole("heading", { name: "重要性依据" })).toBeVisible();
    expect(within(dialog).getByRole("heading", { name: "关联股票" })).toBeVisible();
    expect(within(dialog).getByRole("heading", { name: "原始来源" })).toBeVisible();
    expect(within(dialog).getByRole("heading", { name: "事件版本" })).toBeVisible();
    expect(within(dialog).getByRole("heading", { name: "AI 分析" })).toBeVisible();
    expect(within(dialog).getByText("核对附件条款")).toBeVisible();
    expect(within(dialog).getByRole("link", { name: /美国证券交易委员会/ })).toHaveAttribute("href", "https://www.sec.gov/example");
    expect(within(dialog).getByRole("link", { name: /美国证券交易委员会/ })).toHaveAttribute("target", "_blank");
    expect(within(dialog).getByRole("link", { name: /美国证券交易委员会/ })).toHaveAttribute("rel", "noreferrer");
    expect(dialog).not.toHaveTextContent("provider-internal-id-must-not-render");
    expect(dialog).not.toHaveTextContent("version-internal-hash-must-not-render");
    expect(dialog).not.toHaveTextContent("cluster-private-value");
  });

  it("renders safe AI failure labels and selects holding, top30, then other handoff precedence", async () => {
    const user = userEvent.setup();
    const newsEvent = vi.fn(async (id: string) => id === criticalEvent.id ? detail : {
      ...detail,
      ...highEvent,
      symbols: [
        { ticker: "OTHER/ONE", confidence: 0.9, match_basis: "issuer", is_holding: false, is_top30: false },
        { ticker: "TOP-30", confidence: 0.9, match_basis: "issuer", is_holding: false, is_top30: true },
      ],
      ai_analysis: {
        ...detail.ai_analysis!,
        state: "failed" as const,
        analysis: null,
        safe_error: { code: "ai_rate_limited" as const, retryable: true },
      },
    });
    renderNews(makeClient({ newsEvent } as Partial<ApiClient>));
    await user.click(await screen.findByRole("button", { name: `查看事件详情：${criticalEvent.title}` }));
    expect(await screen.findByRole("link", { name: /用 AI 深度分析/ })).toHaveAttribute("href", "/ai-research?symbol=BRK.B");

    await user.click(screen.getByRole("button", { name: "关闭事件详情" }));
    await user.click(screen.getByRole("button", { name: `查看事件详情：${highEvent.title}` }));
    expect(await screen.findByRole("link", { name: /用 AI 深度分析/ })).toHaveAttribute("href", "/ai-research?symbol=TOP-30");
    expect(screen.getByText("AI 请求达到频率限制，请稍后重试。")).toBeVisible();

    await user.click(screen.getByRole("button", { name: "关闭事件详情" }));
    const belowThreshold = { ...detail, symbols: detail.symbols.map((symbol) => ({ ...symbol, confidence: 0.74 })) };
    newsEvent.mockResolvedValueOnce(belowThreshold);
    await user.click(screen.getByRole("button", { name: `查看事件详情：${criticalEvent.title}` }));
    await screen.findByRole("dialog");
    expect(screen.queryByRole("link", { name: /用 AI 深度分析/ })).not.toBeInTheDocument();
  });

  it("closes on Escape and restores body overflow and activating-button focus", async () => {
    const user = userEvent.setup();
    renderNews();
    const activatingButton = await screen.findByRole("button", { name: `查看事件详情：${criticalEvent.title}` });
    activatingButton.focus();
    await user.click(activatingButton);
    expect(await screen.findByRole("dialog")).toBeVisible();
    expect(document.body.style.overflow).toBe("hidden");
    expect(screen.getByRole("button", { name: "关闭事件详情" })).toHaveFocus();

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(document.body.style.overflow).toBe("");
    expect(activatingButton).toHaveFocus();
  });
});
