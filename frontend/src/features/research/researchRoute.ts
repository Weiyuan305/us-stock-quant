import { useSyncExternalStore } from "react";

export const RESEARCH_VIEWS = ["overview", "batches", "factors", "backtests", "versions"] as const;
export type ResearchView = (typeof RESEARCH_VIEWS)[number];

const subscribers = new Set<() => void>();
let listening = false;

function emitLocationChange() {
  subscribers.forEach((subscriber) => subscriber());
}

function subscribe(subscriber: () => void) {
  subscribers.add(subscriber);
  if (!listening) {
    window.addEventListener("popstate", emitLocationChange);
    listening = true;
  }
  return () => {
    subscribers.delete(subscriber);
    if (subscribers.size === 0 && listening) {
      window.removeEventListener("popstate", emitLocationChange);
      listening = false;
    }
  };
}

function currentSearch() {
  return window.location.search;
}

export function researchHref(view: ResearchView): string {
  return `/research?view=${view}`;
}

export function useResearchView(): ResearchView {
  const search = useSyncExternalStore(subscribe, currentSearch, () => "?view=overview");
  const value = new URLSearchParams(search).get("view");
  return RESEARCH_VIEWS.includes(value as ResearchView) ? value as ResearchView : "overview";
}

export function navigateResearchView(view: ResearchView): void {
  const href = researchHref(view);
  if (`${window.location.pathname}${window.location.search}` === href) return;
  window.history.pushState({}, "", href);
  window.dispatchEvent(new PopStateEvent("popstate"));
}
