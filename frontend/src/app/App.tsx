import { type MouseEvent, useSyncExternalStore } from "react";
import { ScreeningPage } from "../features/screening/ScreeningPage";
import { StockDetailPage } from "../features/stocks/StockDetailPage";
import { TodayPage } from "../features/today/TodayPage";
import "../styles/tokens.css";
import "../styles/global.css";
import "../styles/market.css";

const destinations = [
  { to: "/today", label: "今日决策", short: "决策" },
  { to: "/screening", label: "筛选股票", short: "筛选" },
  { to: "/portfolio", label: "我的持仓", short: "持仓" },
  { to: "/research", label: "策略研究", short: "研究" },
] as const;

function PlaceholderPage({ title, eyebrow }: { title: string; eyebrow: string }) {
  return (
    <main className="page-shell" id="main-content">
      <p className="eyebrow">{eyebrow}</p>
      <h1>{title}</h1>
      <p className="lede">本地优先的美股研究工作台正在准备数据。</p>
    </main>
  );
}

function subscribeToLocation(callback: () => void) {
  window.addEventListener("popstate", callback);
  return () => window.removeEventListener("popstate", callback);
}

export function usePathname() {
  return useSyncExternalStore(subscribeToLocation, () => window.location.pathname, () => "/today");
}

export function AppLink({ to, className, children, label }: {
  to: string;
  className?: string;
  children: React.ReactNode;
  label?: string;
}) {
  const pathname = usePathname();
  const active = pathname === to || (to === "/screening" && pathname.startsWith("/stocks/"));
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
  return (
    <nav className={mobile ? "mobile-navigation" : "desktop-navigation"} aria-label="主导航">
      {destinations.map((destination) => (
        <AppLink key={destination.to} to={destination.to} label={destination.label}>
          {mobile ? destination.short : destination.label}
        </AppLink>
      ))}
    </nav>
  );
}

export function App() {
  const pathname = usePathname();
  const page = destinations.some(({ to }) => to === pathname) || pathname.startsWith("/stocks/") ? pathname : "/today";
  const stockTicker = pathname.startsWith("/stocks/") ? decodeURIComponent(pathname.slice(8)).toUpperCase() : null;

  return (
    <div className="app-frame">
      <a className="skip-link" href="#main-content">跳到主要内容</a>
      <header className="app-header">
        <AppLink className="brand" to="/today" label="Northstar 首页">
          <span className="brand-mark" aria-hidden="true">N</span>
          <span>Northstar</span>
        </AppLink>
        <Navigation />
        <span className="mode-pill">演示模式</span>
      </header>

      {page === "/today" && <TodayPage />}
      {page === "/screening" && <ScreeningPage />}
      {page === "/portfolio" && <PlaceholderPage eyebrow="PORTFOLIO" title="我的持仓" />}
      {page === "/research" && <PlaceholderPage eyebrow="RESEARCH" title="策略研究" />}
      {stockTicker && <StockDetailPage ticker={stockTicker} />}

      <Navigation mobile />
    </div>
  );
}
