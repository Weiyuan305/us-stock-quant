import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { MorePage } from "./MorePage";

it("renders exactly two semantic navigation rows for News and AI research", () => {
  render(<MorePage />);

  const main = screen.getByRole("main", { name: "更多" });
  expect(main).toHaveAttribute("id", "main-content");
  expect(within(main).getByRole("heading", { name: "更多" })).toBeInTheDocument();
  const links = within(main).getAllByRole("link");
  expect(links).toHaveLength(2);
  expect(links[0]).toHaveAttribute("href", "/news");
  expect(links[0]).toHaveTextContent("新闻事件");
  expect(links[0]).toHaveTextContent("查看影响持仓与候选股的重要新闻和时间线。");
  expect(links[1]).toHaveAttribute("href", "/ai-research");
  expect(links[1]).toHaveTextContent("AI 投研");
  expect(links[1]).toHaveTextContent("使用多智能体框架分析单只股票的多维证据。");
  expect(within(main).queryByText(/Automation|自动化/)).not.toBeInTheDocument();
});
