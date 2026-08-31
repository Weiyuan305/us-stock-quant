import { type MouseEvent, useEffect, useState, useSyncExternalStore } from "react";
import type { DataAuthorityStatusState, ProviderHealth } from "../api/contracts";
import { ProviderHealthPanel } from "../components/ProviderHealthPanel";
import { useApi } from "./ApiProvider";
import { AiResearchPage } from "../features/ai-research/AiResearchPage";
import { MorePage } from "../features/more/MorePage";
import { NewsPage } from "../features/news/NewsPage";
import { ScreeningPage } from "../features/screening/ScreeningPage";
import { PortfolioPage } from "../features/portfolio/PortfolioPage";
import { ResearchPage } from "../features/research/ResearchPage";
import { StockDetailPage } from "../features/stocks/StockDetailPage";
import { TodayPage } from "../features/today/TodayPage";
import { SettingsPage } from "../features/settings/SettingsPage";
import "../styles/tokens.css";
import "../styles/global.css";
import "../styles/market.css";
import "../styles/research.css";
import "../styles/ai-research.css";
import "../styles/news.css";
import "../styles/settings.css";

const desktopDestinations = [
  { to: "/today", label: "今日决策", decisionGroup: true },
  { to: "/screening", label: "筛选股票", stockGroup: true },
  { to: "/portfolio", label: "我的持仓" },
  { to: "/research", label: "策略研究" },
  { to: "/news", label: "新闻事件" },
  { to: "/ai-research", label: "AI 投研" },
] as const;

const mobileDestinations = [
  { to: "/today", label: "决策", decisionGroup: true },
  { to: "/screening", label: "筛选", stockGroup: true },
  { to: "/portfolio", label: "持仓" },
  { to: "/research", label: "研究" },
  { to: "/more", label: "更多", activePaths: ["/more", "/news", "/ai-research"] },
] as const;

const validRoutes = new Set([...(desktopDestinations.map(({ to }) => to)), "/more", "/settings/providers"]);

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

export function usePathname() {
  return useSyncExternalStore(subscribeToLocation, () => window.location.pathname, () => "/today");
}

export function AppLink({ to, className, children, label, activePaths, stockGroup = false, decisionGroup = false }: {
  to: string;
  className?: string;
  children: React.ReactNode;
  label?: string;
  activePaths?: readonly string[];
  stockGroup?: boolean;
  decisionGroup?: boolean;
}) {
  const pathname = usePathname();
  const decisionDetail = pathname.startsWith("/stocks/") && new URLSearchParams(window.location.search).has("decision");
  const active = (activePaths?.includes(pathname) ?? pathname === to) ||
    (stockGroup && pathname.startsWith("/stocks/") && !decisionDetail) ||
    (decisionGroup && decisionDetail);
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
          decisionGroup={"decisionGroup" in destination && destination.decisionGroup}
        >
          {destination.label}
        </AppLink>
      ))}
    </nav>
  );
}

export function App() {
  const api = useApi();
  const pathname = usePathname();
  const [modeState, setModeState] = useState<"idle" | "attention" | "failed">("idle");
  const [authorityState, setAuthorityState] = useState<DataAuthorityStatusState>("bootstrap_in_progress");
  const [providers, setProviders] = useState<ProviderHealth[]>([]);
  const [providerPanelOpen, setProviderPanelOpen] = useState(false);
  api.setMode("live");
  const page = validRoutes.has(pathname) || pathname.startsWith("/stocks/") ? pathname : "/today";
  const stockTicker = pathname.startsWith("/stocks/") ? decodeURIComponent(pathname.slice(8)).toUpperCase() : null;
  const stockDecisionId = stockTicker
    ? new URLSearchParams(window.location.search).get("decision")
    : null;
  const stockExecutionPlanId = stockTicker
    ? new URLSearchParams(window.location.search).get("execution_plan")
    : null;

  useEffect(() => {
    const controller = new AbortController();
    api.dataAuthorityStatus(controller.signal).then(
      (status) => {
        if (!controller.signal.aborted) {
          setAuthorityState(status.state);
          setModeState(["ready", "partial", "using_last_qualified"].includes(status.state) ? "idle" : "attention");
        }
      },
      () => {
        if (!controller.signal.aborted) setModeState("failed");
      },
    );
    return () => controller.abort();
  }, [api]);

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
          <div className={`mode-control mode-${modeState}`}>
            <span className="mode-pill" aria-label="数据模式">真实数据</span>
            {modeState === "attention" && <small>正式数据状态：{authorityState}</small>}
            {modeState === "failed" && <small role="alert">正式数据状态接口连接失败</small>}
          </div>
        </div>
      </header>

      <ProviderHealthPanel
        open={providerPanelOpen}
        providers={providers}
        onClose={() => setProviderPanelOpen(false)}
      />

      {page === "/today" && <TodayPage />}
      {page === "/screening" && <ScreeningPage />}
      {page === "/portfolio" && <PortfolioPage />}
      {page === "/research" && <ResearchPage />}
      {page === "/news" && <NewsPage />}
      {page === "/ai-research" && <AiResearchPage />}
      {page === "/more" && <MorePage />}
      {page === "/settings/providers" && <SettingsPage />}
      {stockTicker && <StockDetailPage key={`${stockTicker}-${stockDecisionId ?? "current"}-${stockExecutionPlanId ?? "latest"}`} ticker={stockTicker} decisionId={stockDecisionId} executionPlanId={stockExecutionPlanId} />}

      <Navigation mobile />
    </div>
  );
}
