import type { NewsEventFilters } from "../../api/contracts";

export type NewsFilterKey = "attention" | "holdings" | "top30" | "official" | "earnings" | "all";

export const newsFilterOptions: ReadonlyArray<{
  key: NewsFilterKey;
  label: string;
  filters: NewsEventFilters;
}> = [
  { key: "attention", label: "需要关注", filters: { importance: ["critical", "high", "low_confidence"] } },
  { key: "holdings", label: "持仓", filters: { scope: "holdings" } },
  { key: "top30", label: "候选股", filters: { scope: "top30" } },
  { key: "official", label: "官方公告", filters: { official_only: true } },
  { key: "earnings", label: "财报", filters: { event_type: ["earnings"] } },
  { key: "all", label: "全部事件", filters: {} },
];

export function filtersFor(key: NewsFilterKey): NewsEventFilters {
  return newsFilterOptions.find((option) => option.key === key)?.filters ?? {};
}

export function NewsFilters({
  active,
  reloading,
  onSelect,
}: {
  active: NewsFilterKey;
  reloading: boolean;
  onSelect: (filter: NewsFilterKey) => void;
}) {
  return (
    <div className="news-filters" role="group" aria-label="新闻筛选" aria-busy={reloading}>
      {newsFilterOptions.map((option) => (
        <button
          key={option.key}
          type="button"
          className={active === option.key ? "is-active" : undefined}
          aria-pressed={active === option.key}
          onClick={() => onSelect(option.key)}
        >
          {option.label}
        </button>
      ))}
      {reloading ? <span className="news-filter-progress" aria-live="polite">正在更新筛选结果…</span> : null}
    </div>
  );
}
