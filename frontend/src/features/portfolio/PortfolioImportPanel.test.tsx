import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { PortfolioImportPanel } from "./PortfolioImportPanel";

const props = {
  initialName: "我的组合",
  initialPositions: [],
  submitting: false,
  messages: [],
  onSubmit: vi.fn(),
};

it("keeps the confirmation table while switching import methods", async () => {
  const user = userEvent.setup();
  render(<PortfolioImportPanel {...props} />);

  await user.type(screen.getByLabelText("第 1 行股票代码"), "AAPL");
  await user.click(screen.getByRole("tab", { name: "粘贴或上传表格" }));
  await user.click(screen.getByRole("tab", { name: "手动填写" }));

  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("AAPL");
});

it("previews a pasted table and submits only after confirmation", async () => {
  const user = userEvent.setup();
  const onSubmit = vi.fn();
  render(<PortfolioImportPanel {...props} onSubmit={onSubmit} />);

  await user.click(screen.getByRole("tab", { name: "粘贴或上传表格" }));
  await user.type(
    screen.getByLabelText("粘贴持仓表格"),
    "代码\t数量\t成本\nAAPL.US\t1\t333.37",
  );
  await user.click(screen.getByRole("button", { name: "生成确认表" }));

  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("AAPL");
  expect(onSubmit).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "保存并分析" }));
  expect(onSubmit).toHaveBeenCalledWith({
    name: "我的组合",
    positions: [{ ticker: "AAPL", shares: 1, cost_basis: 333.37 }],
  });
});

it("reads a local TSV file into preview without uploading", async () => {
  const user = userEvent.setup();
  render(<PortfolioImportPanel {...props} />);
  await user.click(screen.getByRole("tab", { name: "粘贴或上传表格" }));
  const file = new File(["ticker\tshares\tcost_basis\nMSFT\t2\t400"], "positions.tsv", {
    type: "text/tab-separated-values",
  });
  Object.defineProperty(file, "text", {
    value: async () => "ticker\tshares\tcost_basis\nMSFT\t2\t400",
  });

  await user.upload(screen.getByLabelText("选择 CSV/TSV 文件"), file);

  expect(await screen.findByText("positions.tsv")).toBeInTheDocument();
  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("MSFT");
});

it("shows honest local OCR placeholder without an image picker", async () => {
  const user = userEvent.setup();
  render(<PortfolioImportPanel {...props} />);

  await user.click(screen.getByRole("tab", { name: "截图识别" }));

  expect(screen.getByRole("button", { name: "选择持仓截图（即将支持）" })).toBeDisabled();
  expect(screen.getByText(/图片不会上传/)).toBeInTheDocument();
  expect(document.querySelector('input[accept*="image"]')).toBeNull();
});

it("blocks an invalid non-empty row and focuses its first error", async () => {
  const user = userEvent.setup();
  const onSubmit = vi.fn();
  render(<PortfolioImportPanel {...props} onSubmit={onSubmit} />);
  const ticker = screen.getByLabelText("第 1 行股票代码");
  await user.type(ticker, "AAPL");

  await user.click(screen.getByRole("button", { name: "保存并分析" }));

  expect(onSubmit).not.toHaveBeenCalled();
  expect(screen.getByText("请输入持有数量")).toBeInTheDocument();
  expect(screen.getByLabelText("第 1 行持有数量")).toHaveFocus();
});

it("hydrates the confirmation table from an existing portfolio", () => {
  render(
    <PortfolioImportPanel
      {...props}
      initialName="长期组合"
      initialPositions={[{ ticker: "NVDA", shares: 3, cost_basis: 207.26 }]}
    />,
  );

  expect(screen.getByLabelText("组合名称")).toHaveValue("长期组合");
  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("NVDA");
  expect(screen.getByLabelText("第 1 行持有数量")).toHaveValue("3");
  expect(screen.getByLabelText("第 1 行平均成本")).toHaveValue("207.26");
});
