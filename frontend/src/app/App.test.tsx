import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiClient } from "../api/client";
import { ApiProvider } from "./ApiProvider";
import { App, AppLink } from "./App";

function makeClient() {
  return new ApiClient(
    "",
    vi.fn(() => new Promise<Response>(() => undefined)),
  );
}

function renderApp(pathname: string, client = makeClient()) {
  window.history.replaceState({}, "", pathname);
  const view = render(
    <ApiProvider client={client}>
      <App />
    </ApiProvider>,
  );
  return { ...view, client };
}

function activeLabels(navigation: HTMLElement, hidden = false) {
  return within(navigation)
    .getAllByRole("link", { hidden })
    .filter((link) => link.getAttribute("aria-current") === "page")
    .map((link) => link.textContent);
}

const modeStorage = new Map<string, string>();
const originalLocalStorage = window.localStorage;

beforeEach(() => {
  modeStorage.clear();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => modeStorage.get(key) ?? null,
      setItem: (key: string, value: string) => modeStorage.set(key, value),
    },
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: originalLocalStorage,
  });
});

describe("App data mode", () => {
  it("defaults a new browser session to live data", () => {
    const { client } = renderApp("/more");

    expect(screen.getByRole("combobox", { name: "数据模式" })).toHaveValue("live");
    expect(client.getMode()).toBe("live");
  });

  it("migrates the legacy demo default to live data", () => {
    modeStorage.set("northstar-mode", "demo");

    const { client } = renderApp("/more");

    expect(screen.getByRole("combobox", { name: "数据模式" })).toHaveValue("live");
    expect(client.getMode()).toBe("live");
  });

  it("keeps an explicit demo selection session-only", () => {
    const first = renderApp("/more");

    fireEvent.change(screen.getByRole("combobox", { name: "数据模式" }), {
      target: { value: "demo" },
    });

    expect(first.client.getMode()).toBe("demo");
    expect(modeStorage.has("northstar-data-mode-v2")).toBe(false);

    first.unmount();
    const second = renderApp("/more");
    expect(screen.getByRole("combobox", { name: "数据模式" })).toHaveValue("live");
    expect(second.client.getMode()).toBe("live");
  });

  it("falls back to demo when the initial live status is unavailable without persisting the fallback", async () => {
    const client = makeClient();
    vi.spyOn(client, "dataStatus").mockRejectedValue(new Error("live unavailable"));

    renderApp("/more", client);

    await waitFor(() => {
      expect(screen.getByRole("combobox", { name: "数据模式" })).toHaveValue("demo");
    });
    expect(client.getMode()).toBe("demo");
    expect(screen.getByRole("alert")).toHaveTextContent("免费源暂时不可用");
    expect(modeStorage.has("northstar-data-mode-v2")).toBe(false);
  });
});

describe("App navigation", () => {
  it("shares one global popstate listener across AppLink subscribers", () => {
    window.history.replaceState({}, "", "/today");
    const addListener = vi.spyOn(window, "addEventListener");
    const removeListener = vi.spyOn(window, "removeEventListener");
    const view = render(
      <>
        <AppLink to="/today">今日</AppLink>
        <AppLink to="/news">新闻</AppLink>
      </>,
    );

    expect(addListener.mock.calls.filter(([type]) => type === "popstate")).toHaveLength(1);
    fireEvent.click(screen.getByRole("link", { name: "新闻" }));
    expect(screen.getByRole("link", { name: "新闻" })).toHaveAttribute("aria-current", "page");

    view.unmount();
    expect(removeListener.mock.calls.filter(([type]) => type === "popstate")).toHaveLength(1);
    addListener.mockRestore();
    removeListener.mockRestore();
  });

  it("renders exact independent desktop and mobile destination sets", () => {
    renderApp("/today");

    const desktop = screen.getByRole("navigation", { name: "主导航" });
    const mobile = screen.getByLabelText("移动主导航", { selector: "nav" });
    expect(within(desktop).getAllByRole("link").map((link) => link.textContent)).toEqual([
      "今日决策",
      "筛选股票",
      "我的持仓",
      "策略研究",
      "新闻事件",
      "AI 投研",
    ]);
    expect(within(mobile).getAllByRole("link", { hidden: true }).map((link) => link.textContent)).toEqual([
      "决策",
      "筛选",
      "持仓",
      "研究",
      "更多",
    ]);
    expect(within(mobile).queryByRole("link", { name: "新闻事件", hidden: true })).not.toBeInTheDocument();
    expect(within(mobile).queryByRole("link", { name: "AI 投研", hidden: true })).not.toBeInTheDocument();
    expect(within(mobile).queryByRole("link", { name: "更多", hidden: true })).toHaveAttribute("href", "/more");
  });

  it.each([
    ["/news", ["新闻事件"], ["更多"]],
    ["/ai-research", ["AI 投研"], ["更多"]],
    ["/more", [], ["更多"]],
    ["/stocks/aapl", ["筛选股票"], ["筛选"]],
  ])(
    "applies desktop and mobile active rules for %s",
    (pathname, desktopExpected, mobileExpected) => {
      renderApp(pathname);

      expect(activeLabels(screen.getByRole("navigation", { name: "主导航" }))).toEqual(
        desktopExpected,
      );
      expect(
        activeLabels(
          screen.getByLabelText("移动主导航", { selector: "nav" }),
          true,
        ),
      ).toEqual(mobileExpected);
    },
  );

  it("recognizes News and More routes without falling back to Today", () => {
    const first = renderApp("/news");
    expect(screen.getByRole("main", { name: "新闻事件" })).toHaveAttribute("id", "main-content");

    first.unmount();
    renderApp("/more");
    expect(screen.getByRole("main", { name: "更多" })).toHaveAttribute("id", "main-content");
  });
});
