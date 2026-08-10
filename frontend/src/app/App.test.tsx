import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClient } from "../api/client";
import { ApiProvider } from "./ApiProvider";
import { App } from "./App";

function renderApp(pathname: string) {
  window.history.replaceState({}, "", pathname);
  const client = new ApiClient(
    "",
    vi.fn(() => new Promise<Response>(() => undefined)),
  );
  return render(
    <ApiProvider client={client}>
      <App />
    </ApiProvider>,
  );
}

function activeLabels(navigation: HTMLElement, hidden = false) {
  return within(navigation)
    .getAllByRole("link", { hidden })
    .filter((link) => link.getAttribute("aria-current") === "page")
    .map((link) => link.textContent);
}

afterEach(() => cleanup());

describe("App navigation", () => {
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
