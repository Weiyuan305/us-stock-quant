import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { RuntimeApiProvider } from "./ApiProvider";

describe("RuntimeApiProvider", () => {
  it("shows a bounded local-core startup state before rendering children", () => {
    render(
      <RuntimeApiProvider createClient={() => new Promise(() => undefined)}>
        <div>product</div>
      </RuntimeApiProvider>,
    );

    expect(screen.getByRole("status")).toHaveTextContent("正在启动本机核心");
    expect(screen.queryByText("product")).not.toBeInTheDocument();
  });

  it("shows a safe recovery action when the Core cannot start", async () => {
    const retry = vi.fn(() => Promise.reject(new Error("private raw failure")));
    render(
      <RuntimeApiProvider createClient={retry}>
        <div>product</div>
      </RuntimeApiProvider>,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("本机核心暂未就绪");
    expect(screen.queryByText(/private raw failure/)).not.toBeInTheDocument();
  });
});
