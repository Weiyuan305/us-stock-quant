import { render, screen } from "@testing-library/react";
import { App } from "./App";

it("shows the five primary destinations", () => {
  window.history.replaceState({}, "", "/today");
  render(<App />);

  for (const label of ["今日决策", "筛选股票", "我的持仓", "策略研究", "AI 投研"]) {
    expect(screen.getAllByRole("link", { name: label }).length).toBeGreaterThan(0);
  }
});
