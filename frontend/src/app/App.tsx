import { type MouseEvent, useEffect, useState, useSyncExternalStore } from "react";
import type { DataMode, ProviderHealth } from "../api/contracts";
import { ProviderHealthPanel } from "../components/ProviderHealthPanel";
import { useApi } from "./ApiProvider";
import { AiResearchPage } from "../features/ai-research/AiResearchPage";
import { MorePage } from "../features/more/MorePage";
import { ScreeningPage } from "../features/screening/ScreeningPage";
import { PortfolioPage } from "../features/portfolio/PortfolioPage";
import { ResearchPage } from "../features/research/ResearchPage";
import { StockDetailPage } from "../features/stocks/StockDetailPage";
import { TodayPage } from "../features/today/TodayPage";
import "../styles/tokens.css";
import "../styles/global.css";
import "../styles/market.css";
import "../styles/research.css";
import "../styles/ai-research.css";

const desktopDestinations = [
  { to: "/today", label: "今日决策" },
  { to: "/screening", label: "筛选股票", stockGroup: true },
  { to: "/portfolio", label: "我的持仓" },
  { to: "/research", label: "策略研究" },
  { to: "/news", label: "新闻事件" },
  { to: "/ai-research", label: "AI 投研" },
] as const;

const mobileDestinations = [
  { to: "/today", label: "决策" },
  { to: "/screening", label: "筛选", stockGroup: true },
  { to: "/portfolio", label: "持仓" },
  { to: "/research", label: "研究" },
  { to: "/more", label: "更多", activePaths: ["/more", "/news", "/ai-research"] },
] as const;

const validRoutes = new Set([...(desktopDestinations.map(({ to }) => to)), "/more"]);

const locationSubscribers = new Set<() => void>();

function notifyLocationSubscribers() {
  locationSubscribers.forEach((subscriber) => subscriber());
}

function subscribeToLocation(callback: () => void) {
  const attachListener = locationSubscribers.size === 0;
  locationSubscribers.add(callback);
  if (attachListener) window.addEventListener("popstate", notifyLocationSubscribers);
  let subscribed = true;
  return () => {
    if (!subscribed) return;
    subscribed = false;
    locationSubscribers.delete(callback);
    if (locationSubscribers.size === 0) {
      window.removeEventListener("popstate", notifyLocationSubscribers);
    }
  };
}

function storedMode(): DataMode {
  try {
    return typeof window.localStorage?.getItem === "function" && window.localStorage.getItem("northstar-mode") === "live" ? "live" : "demo";
  } catch { return "demo"; }
}

function storeMode(mode: DataMode) {
  try { window.localStorage?.setItem?.("northstar-mode", mode); } catch { /* storage can be unavailable in private contexts */ }
}

export function usePathname() {
  return useSyncExternalStore(subscribeToLocation, () => window.location.pathname, () => "/today");
}

export function AppLink({ to, className, children, label, activePaths, stockGroup = false }: {
  to: string;
  className?: string;
  children: React.ReactNode;
  label?: string;
  activePaths?: readonly string[];
  stockGroup?: boolean;
}) {
  const pathname = usePathname();
  const active = (activePaths?.includes(pathname) ?? pathname === to) ||
    (stockGroup && pathname.startsWith("/stocks/"));
  const navigate = (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    window.history.pushState({}, "", to);
    window.dispatchEvent(new PopStateEvent("popstate"));
  };

  return (
    <a
      href={to}
      className={[className, active ? "active" : ""].filter(Boolean).join(" ")}
      aria-current={active ? "page" : undefined}
      aria-label={label}
      onClick={navigate}
    >
      {children}
    </a>
  );
}

function Navigation({ mobile = false }: { mobile?: boolean }) {
  const destinations = mobile ? mobileDestinations : desktopDestinations;
  return (
    <nav
      className={mobile ? "mobile-navigation" : "desktop-navigation"}
      aria-label={mobile ? "移动主导航" : "主导航"}
    >
      {destinations.map((destination) => (
        <AppLink
          key={destination.to}
          to={destination.to}
          activePaths={"activePaths" in destination ? destination.activePaths : undefined}
          stockGroup={"stockGroup" in destination && destination.stockGroup}
        >
          {destination.label}
        </AppLink>
      ))}
    </nav>
  );
}

function NewsEntryPage() {
  return (
    <main className="page-shell" id="main-content" aria-labelledby="news-entry-title">
      <p className="eyebrow">NEWS &amp; EVENTS</p>
      <h1 id="news-entry-title">新闻事件</h1>
      <p className="lede">聚合重要市场事件，并保留来源与发生时间。</p>
    </main>
  );
}

export function App() {
  const api = useApi();
  const pathname = usePathname();
  const [mode, setMode] = useState<DataMode>(storedMode);
  const [modeState, setModeState] = useState<"idle" | "refreshing" | "failed">("idle");
  const [providers, setProviders] = useState<ProviderHealth[]>([]);
  const [providerPanelOpen, setProviderPanelOpen] = useState(false);
  api.setMode(mode);
  const page = validRoutes.has(pathname) || pathname.startsWith("/stocks/") ? pathname : "/today";
  const stockTicker = pathname.startsWith("/stocks/") ? decodeURIComponent(pathname.slice(8)).toUpperCase() : null;
  const changeMode = async (next: DataMode) => {
    if (next === mode) return;
    if (next === "live") {
      setModeState("refreshing");
      try {
        await api.refreshData("live");
      } catch {
        setModeState("failed");
        return;
      }
    }
    api.setMode(next);
    storeMode(next);
    setMode(next);
    setModeState("idle");
  };

  useEffect(() => {
    const controller = new AbortController();
    api.providerStatus(controller.signal).then(
      (status) => setProviders(status.providers),
      () => undefined,
    );
    return () => controller.abort();
  }, [api]);

  return (
    <div className="app-frame">
      <a className="skip-link" href="#main-content">跳到主要内容</a>
      <header className="app-header">
        <AppLink className="brand" to="/today" label="Northstar 首页">
          <span className="brand-mark" aria-hidden="true">N</span>
          <span>Northstar</span>
        </AppLink>
        <Navigation />
        <div className="header-data-controls">
          <button
            type="button"
            className="provider-status-button"
            onClick={() => setProviderPanelOpen(true)}
          >
            <span aria-hidden="true" /> 数据源
          </button>
          <label className={`mode-control mode-${modeState}`}>
            <span className="sr-only">数据模式</span>
            <select aria-label="数据模式" value={mode} disabled={modeState === "refreshing"} onChange={(event) => changeMode(event.target.value as DataMode)}>
              <option value="demo">演示数据</option>
              <option value="live">免费行情</option>
            </select>
            {modeState === "refreshing" && <small>首次刷新可能需要数分钟</small>}
            {modeState === "failed" && <small role="alert">免费源暂时不可用，仍保留演示模式</small>}
          </label>
        </div>
      </header>

      <ProviderHealthPanel
        open={providerPanelOpen}
        providers={providers}
        onClose={() => setProviderPanelOpen(false)}
      />

      {page === "/today" && <TodayPage key={mode} />}
      {page === "/screening" && <ScreeningPage key={mode} />}
      {page === "/portfolio" && <PortfolioPage key={mode} />}
      {page === "/research" && <ResearchPage key={mode} />}
      {page === "/news" && <NewsEntryPage />}
      {page === "/ai-research" && <AiResearchPage />}
      {page === "/more" && <MorePage />}
      {stockTicker && <StockDetailPage key={`${mode}-${stockTicker}`} ticker={stockTicker} />}

      <Navigation mobile />
    </div>
  );
}
