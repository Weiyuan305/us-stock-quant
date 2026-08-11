import { useCallback, useEffect, useRef, useState } from "react";
import type {
  NewsEventDetail as NewsEventDetailData,
  NewsEventPage,
  NewsEventSummary,
  NewsSnapshotSummary,
  NewsStatus,
} from "../../api/contracts";
import { useApi } from "../../app/ApiProvider";
import { formatNewsDateTime, NewsEventCard } from "./NewsEventCard";
import { NewsEventDetail } from "./NewsEventDetail";
import { filtersFor, NewsFilters, type NewsFilterKey } from "./NewsFilters";
import { NewsStatusRail, overallSourceLabel } from "./NewsStatusRail";

const importanceOrder: Record<NewsEventSummary["importance"], number> = {
  critical: 0,
  high: 1,
  low_confidence: 2,
  normal: 3,
};

const marketPhaseLabels: Record<NewsStatus["market_phase"], string> = {
  pre_market: "盘前",
  regular: "交易时段",
  after_hours: "盘后",
  closed: "休市",
};

function sortEvents(items: NewsEventSummary[]): NewsEventSummary[] {
  return [...items].sort((left, right) => {
    const importance = importanceOrder[left.importance] - importanceOrder[right.importance];
    if (importance !== 0) return importance;
    return new Date(right.first_seen_at).getTime() - new Date(left.first_seen_at).getTime();
  });
}

function appendUnique(current: NewsEventSummary[], incoming: NewsEventSummary[]): NewsEventSummary[] {
  const byId = new Map(current.map((event) => [event.id, event]));
  incoming.forEach((event) => {
    if (!byId.has(event.id)) byId.set(event.id, event);
  });
  return sortEvents([...byId.values()]);
}

function changingError(error: unknown, fallback: string): string {
  return error instanceof Error && error.message.trim() ? error.message : fallback;
}

function formatAge(seconds: number): string {
  if (seconds >= 86_400) {
    const days = Math.floor(seconds / 86_400);
    const hours = Math.floor((seconds % 86_400) / 3_600);
    return hours > 0 ? `${days} 天 ${hours} 小时` : `${days} 天`;
  }
  if (seconds >= 3_600) {
    const hours = Math.floor(seconds / 3_600);
    const minutes = Math.floor((seconds % 3_600) / 60);
    return minutes > 0 ? `${hours} 小时 ${minutes} 分钟` : `${hours} 小时`;
  }
  return `${Math.max(1, Math.floor(seconds / 60))} 分钟`;
}

function formatCompactNewsDateTime(value: string, reference: string): string {
  const date = new Date(value);
  const referenceDate = new Date(reference);
  const clock = `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  const sameLocalDay = date.getFullYear() === referenceDate.getFullYear()
    && date.getMonth() === referenceDate.getMonth()
    && date.getDate() === referenceDate.getDate();
  return sameLocalDay ? clock : `${date.getMonth() + 1}/${date.getDate()} ${clock}`;
}

function OperationTime({ value, reference, prefix }: { value: string; reference: string; prefix?: string }) {
  const full = `${prefix ? `${prefix} · ` : ""}${formatNewsDateTime(value)}`;
  const compact = `${prefix ? `${prefix} · ` : ""}${formatCompactNewsDateTime(value, reference)}`;
  return (
    <time className="news-operation-time" dateTime={value} aria-label={full} title={full}>
      <span className="news-operation-time-desktop" aria-hidden="true">{full}</span>
      <span className="news-operation-time-mobile" aria-hidden="true">{compact}</span>
    </time>
  );
}

function RefreshIcon() {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <path d="M16 7a7 7 0 1 0 .4 5M16 3v4h-4" />
    </svg>
  );
}

function OperationIcon({ kind }: { kind: "phase" | "snapshot" | "next" | "sources" }) {
  if (kind === "snapshot") {
    return <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M4 6.5h12v9H4zM7 6.5l1-2h4l1 2M10 9a2.2 2.2 0 1 0 0 4.4A2.2 2.2 0 0 0 10 9Z" /></svg>;
  }
  if (kind === "sources") {
    return <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m3 6 7-4 7 4-7 4-7-4Zm0 4 7 4 7-4M3 14l7 4 7-4" /></svg>;
  }
  return <svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7" /><path d="M10 6v4l3 2" /></svg>;
}

function NewsOperationalStrip({
  status,
  statusUnavailable,
  refreshing,
  onRefresh,
}: {
  status: NewsStatus | null;
  statusUnavailable: boolean;
  refreshing: boolean;
  onRefresh: () => void;
}) {
  const stale = status?.stale_age_seconds !== null && status?.stale_age_seconds !== undefined && status.stale_age_seconds >= 7_200;
  return (
    <section className="news-operational-strip" aria-label="新闻运行状态">
      <div className="news-operation-item">
        <span className="news-operation-icon"><OperationIcon kind="phase" /></span>
        <div><small>市场阶段</small><strong>{status ? marketPhaseLabels[status.market_phase] : "暂不可用"}</strong></div>
      </div>
      <div className="news-operation-item">
        <span className="news-operation-icon"><OperationIcon kind="snapshot" /></span>
        <div>
          <small>最近成功快照</small>
          {status?.last_successful_snapshot?.created_at
            ? <OperationTime value={status.last_successful_snapshot.created_at} reference={status.generated_at} />
            : <strong>暂无成功快照</strong>}
          {stale ? <span className="news-stale-label">快照已陈旧 · {formatAge(status.stale_age_seconds!)}</span> : null}
        </div>
      </div>
      <div className="news-operation-item">
        <span className="news-operation-icon"><OperationIcon kind="next" /></span>
        <div>
          <small>下次更新</small>
          {status
            ? <OperationTime value={status.next_fixed_slot.scheduled_for} reference={status.generated_at} prefix={status.next_fixed_slot.name} />
            : <strong>暂不可用</strong>}
        </div>
      </div>
      <div className="news-operation-item">
        <span className="news-operation-icon"><OperationIcon kind="sources" /></span>
        <div><small>来源状态</small><strong>{statusUnavailable ? "不可用" : status ? overallSourceLabel(status.sources) : "检查中"}</strong></div>
      </div>
      <button type="button" className="news-refresh-button" disabled={refreshing} onClick={onRefresh}>
        <RefreshIcon />
        {refreshing ? "刷新中…" : "手动刷新"}
      </button>
    </section>
  );
}

function NewsListState({ children }: { children: React.ReactNode }) {
  return <div className="news-list-state">{children}</div>;
}

export function NewsPage() {
  const api = useApi();
  const [activeFilter, setActiveFilter] = useState<NewsFilterKey>("attention");
  const [loadedFilter, setLoadedFilter] = useState<NewsFilterKey | null>(null);
  const [events, setEvents] = useState<NewsEventSummary[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [hasListSuccess, setHasListSuccess] = useState(false);
  const [listLoading, setListLoading] = useState(true);
  const [listReloading, setListReloading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [paginationLoading, setPaginationLoading] = useState(false);
  const [paginationError, setPaginationError] = useState<string | null>(null);
  const [status, setStatus] = useState<NewsStatus | null>(null);
  const [snapshot, setSnapshot] = useState<NewsSnapshotSummary | null>(null);
  const [statusLoading, setStatusLoading] = useState(true);
  const [statusError, setStatusError] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [selectedEvent, setSelectedEvent] = useState<NewsEventSummary | null>(null);
  const [eventDetail, setEventDetail] = useState<NewsEventDetailData | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const hasListSuccessRef = useRef(false);
  const activeFilterRef = useRef(activeFilter);
  const listControllerRef = useRef<AbortController | null>(null);
  const statusControllerRef = useRef<AbortController | null>(null);
  const detailControllerRef = useRef<AbortController | null>(null);
  const listSequenceRef = useRef(0);
  const statusSequenceRef = useRef(0);
  const detailSequenceRef = useRef(0);
  const activatingButtonRef = useRef<HTMLButtonElement | null>(null);

  activeFilterRef.current = activeFilter;

  const loadStatus = useCallback(async () => {
    statusControllerRef.current?.abort();
    const controller = new AbortController();
    const sequence = ++statusSequenceRef.current;
    statusControllerRef.current = controller;
    setStatusLoading(true);
    setStatusError(false);
    try {
      const nextStatus = await api.newsStatus(controller.signal);
      if (!controller.signal.aborted && sequence === statusSequenceRef.current && mountedRef.current) {
        setStatus(nextStatus);
      }
    } catch {
      if (!controller.signal.aborted && sequence === statusSequenceRef.current && mountedRef.current) {
        setStatus(null);
        setStatusError(true);
      }
    } finally {
      if (!controller.signal.aborted && sequence === statusSequenceRef.current && mountedRef.current) {
        setStatusLoading(false);
      }
    }
  }, [api]);

  const loadFirstPage = useCallback(async (filter: NewsFilterKey) => {
    listControllerRef.current?.abort();
    setPaginationLoading(false);
    const controller = new AbortController();
    const sequence = ++listSequenceRef.current;
    listControllerRef.current = controller;
    if (hasListSuccessRef.current) setListReloading(true);
    else setListLoading(true);
    setListError(null);
    setPaginationError(null);
    try {
      const page = await api.newsEvents(filtersFor(filter), controller.signal);
      if (!controller.signal.aborted && sequence === listSequenceRef.current && mountedRef.current) {
        setEvents(sortEvents(page.items));
        setSnapshot(page.snapshot);
        setNextCursor(page.next_cursor);
        setLoadedFilter(filter);
        setHasListSuccess(true);
        hasListSuccessRef.current = true;
      }
    } catch (error) {
      if (!controller.signal.aborted && sequence === listSequenceRef.current && mountedRef.current) {
        setListError(hasListSuccessRef.current ? changingError(error, "筛选结果暂时无法更新") : "新闻列表暂不可用");
      }
    } finally {
      if (!controller.signal.aborted && sequence === listSequenceRef.current && mountedRef.current) {
        setListLoading(false);
        setListReloading(false);
      }
    }
  }, [api]);

  useEffect(() => {
    mountedRef.current = true;
    void loadStatus();
    return () => {
      mountedRef.current = false;
      statusControllerRef.current?.abort();
      listControllerRef.current?.abort();
      detailControllerRef.current?.abort();
    };
  }, [loadStatus]);

  useEffect(() => {
    void loadFirstPage(activeFilter);
    return () => listControllerRef.current?.abort();
  }, [activeFilter, loadFirstPage]);

  const handleFilter = (filter: NewsFilterKey) => {
    if (filter !== activeFilter) setActiveFilter(filter);
  };

  const handleLoadMore = async () => {
    if (!nextCursor || paginationLoading) return;
    listControllerRef.current?.abort();
    const controller = new AbortController();
    const sequence = ++listSequenceRef.current;
    listControllerRef.current = controller;
    setPaginationLoading(true);
    setPaginationError(null);
    try {
      const page: NewsEventPage = await api.newsEvents({
        ...filtersFor(activeFilterRef.current),
        cursor: nextCursor,
      }, controller.signal);
      if (!controller.signal.aborted && sequence === listSequenceRef.current && mountedRef.current) {
        setEvents((current) => appendUnique(current, page.items));
        setSnapshot(page.snapshot);
        setNextCursor(page.next_cursor);
      }
    } catch (error) {
      if (!controller.signal.aborted && sequence === listSequenceRef.current && mountedRef.current) {
        setPaginationError(changingError(error, "暂时无法加载更多事件"));
      }
    } finally {
      if (!controller.signal.aborted && sequence === listSequenceRef.current && mountedRef.current) {
        setPaginationLoading(false);
      }
    }
  };

  const handleRefresh = async () => {
    if (refreshing) return;
    setRefreshing(true);
    setRefreshError(null);
    try {
      await api.refreshNews();
      if (!mountedRef.current) return;
      await Promise.allSettled([loadStatus(), loadFirstPage(activeFilterRef.current)]);
    } catch (error) {
      if (mountedRef.current) setRefreshError(changingError(error, "手动刷新未完成"));
    } finally {
      if (mountedRef.current) setRefreshing(false);
    }
  };

  const handleOpenDetail = (event: NewsEventSummary, button: HTMLButtonElement) => {
    detailControllerRef.current?.abort();
    const controller = new AbortController();
    const sequence = ++detailSequenceRef.current;
    detailControllerRef.current = controller;
    activatingButtonRef.current = button;
    setSelectedEvent(event);
    setEventDetail(null);
    setDetailError(null);
    setDetailLoading(true);
    api.newsEvent(event.id, controller.signal).then(
      (detail) => {
        if (!controller.signal.aborted && sequence === detailSequenceRef.current && mountedRef.current) {
          setEventDetail(detail);
          setDetailLoading(false);
        }
      },
      (error: unknown) => {
        if (!controller.signal.aborted && sequence === detailSequenceRef.current && mountedRef.current) {
          setDetailError(changingError(error, "暂时无法载入事件详情"));
          setDetailLoading(false);
        }
      },
    );
  };

  const handleCloseDetail = useCallback(() => {
    detailControllerRef.current?.abort();
    detailSequenceRef.current += 1;
    setSelectedEvent(null);
    setEventDetail(null);
    setDetailError(null);
    setDetailLoading(false);
    activatingButtonRef.current?.focus();
  }, []);

  const totalFailure = !hasListSuccess && !listLoading && Boolean(listError) && statusError && !statusLoading;
  const noUniverse = Boolean(status && (status.coverage.universe_count === 0 || status.last_successful_snapshot === null));
  const coverageGap = Boolean(status && !noUniverse && status.coverage.symbols_pending > 0);

  return (
    <main className="page-shell news-page" id="main-content" aria-label="新闻事件">
      <header className="news-page-heading">
        <h1>新闻与事件</h1>
      </header>

      <NewsOperationalStrip
        status={status}
        statusUnavailable={statusError}
        refreshing={refreshing}
        onRefresh={() => void handleRefresh()}
      />
      {refreshError ? <p className="news-inline-error" role="alert">{refreshError}</p> : null}

      <NewsFilters active={activeFilter} reloading={listReloading} onSelect={handleFilter} />
      {listReloading ? <span className="sr-only" aria-live="polite">正在更新新闻列表</span> : null}
      {listError && hasListSuccess ? <p className="news-inline-error" role="alert">{listError}</p> : null}

      {totalFailure ? (
        <section className="news-total-failure" role="alert">
          <h2>暂时无法载入新闻与来源状态</h2>
          <p>请稍后重试，现有数据不会被覆盖。</p>
          <button type="button" onClick={() => {
            void loadStatus();
            void loadFirstPage(activeFilterRef.current);
          }}>重试</button>
        </section>
      ) : (
        <div className="news-layout">
          <section className="news-timeline" aria-label="事件时间线" aria-busy={listLoading || listReloading}>
            {listLoading && !hasListSuccess ? (
              <NewsListState><span className="loading-orbit" aria-hidden="true" /><p>正在载入新闻与来源状态…</p></NewsListState>
            ) : null}
            {!listLoading && !hasListSuccess && listError ? (
              <NewsListState><h2>新闻列表暂不可用</h2><p>来源状态仍会独立显示。</p></NewsListState>
            ) : null}
            {hasListSuccess && events.length === 0 ? (
              <NewsListState>
                <h2>{noUniverse ? "需要先生成筛股股票池" : "没有符合当前筛选的新闻事件"}</h2>
                <p>{noUniverse ? "新闻中心需要一份成功的筛股股票池才能确认覆盖范围。" : status ? `已检查 ${status.coverage.symbols_checked}/${status.coverage.universe_count}，没有新闻也是有效结果。` : "已完成当前筛选检查。"}</p>
              </NewsListState>
            ) : null}
            {coverageGap ? <p className="news-coverage-warning">覆盖仍有缺口：还有 {status!.coverage.symbols_pending} 只股票待检查。</p> : null}
            {events.map((event) => <NewsEventCard key={event.id} event={event} onOpen={handleOpenDetail} />)}
            {nextCursor && hasListSuccess && loadedFilter === activeFilter ? (
              <button type="button" className="news-load-more" disabled={paginationLoading} onClick={() => void handleLoadMore()}>
                {paginationLoading ? "加载中…" : "加载更多"}
                <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m3 6 5 5 5-5" /></svg>
              </button>
            ) : null}
            {paginationError ? <p className="news-inline-error" role="alert">{paginationError}</p> : null}
          </section>

          <NewsStatusRail
            events={events}
            snapshot={snapshot}
            status={status}
            statusUnavailable={statusError}
          />
        </div>
      )}

      {selectedEvent ? (
        <NewsEventDetail
          selected={selectedEvent}
          detail={eventDetail}
          loading={detailLoading}
          error={detailError}
          onClose={handleCloseDetail}
        />
      ) : null}
    </main>
  );
}
