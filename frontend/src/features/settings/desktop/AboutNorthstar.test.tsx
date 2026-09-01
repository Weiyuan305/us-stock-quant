import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import {
  AboutNorthstar,
  type NorthstarBuildInfoClient,
} from "./AboutNorthstar";

it("shows immutable build identity and opens only the controlled release page", async () => {
  const desktop: NorthstarBuildInfoClient = {
    getBuildInfo: vi.fn().mockResolvedValue({
      version: "0.2.0",
      commit: "a".repeat(40),
      built_at: "2026-08-31T10:44:44+00:00",
      target: "aarch64-apple-darwin",
      release_page_url: "https://github.com/Weiyuan305/us-stock-quant/releases",
    }),
    openReleasePage: vi.fn().mockResolvedValue(undefined),
  };

  render(<AboutNorthstar desktop={desktop} />);

  expect(await screen.findByText("0.2.0")).toBeVisible();
  expect(screen.getByText("aarch64-apple-darwin")).toBeVisible();
  expect(screen.getByText("aaaaaaaaaaaa")).toBeVisible();
  expect(screen.getByText(/不会静默下载或安装/)).toBeVisible();

  await userEvent.click(screen.getByRole("button", { name: "打开私有版本页" }));

  expect(desktop.openReleasePage).toHaveBeenCalledWith(
    "https://github.com/Weiyuan305/us-stock-quant/releases",
  );
});

it("does not render guessed build metadata when the desktop command fails", async () => {
  const desktop: NorthstarBuildInfoClient = {
    getBuildInfo: vi.fn().mockRejectedValue(new Error("failed")),
    openReleasePage: vi.fn(),
  };

  render(<AboutNorthstar desktop={desktop} />);

  expect(await screen.findByRole("alert")).toHaveTextContent("无法读取此安装包的版本信息");
  expect(screen.queryByRole("button", { name: "打开私有版本页" })).not.toBeInTheDocument();
});
