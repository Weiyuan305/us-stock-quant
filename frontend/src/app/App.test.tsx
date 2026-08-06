import { render, screen } from "@testing-library/react";
import { App } from "./App";

it("shows the four primary destinations", () => {
  window.history.replaceState({}, "", "/today");
  render(<App />);

  for (const label of ["今日决策", "筛选股票", "我的持仓", "策略研究"]) {
    expect(screen.getAllByRole("link", { name: label }).length).toBeGreaterThan(0);
  }
});
