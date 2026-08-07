import { useState } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { PositionEditor } from "./PositionEditor";
import { emptyPositionDraft, type PositionDraft, type PositionDraftError } from "./portfolioImport";

function EditorHarness({ initialErrors = {} }: { initialErrors?: Record<string, PositionDraftError> }) {
  const [rows, setRows] = useState<PositionDraft[]>([emptyPositionDraft("row-1")]);
  let nextId = rows.length + 1;
  return (
    <PositionEditor
      rows={rows}
      errors={initialErrors}
      onChange={setRows}
      onAdd={() => setRows((current) => [...current, emptyPositionDraft(`row-${nextId++}`)])}
      onRemove={(id) => setRows((current) => {
        const remaining = current.filter((row) => row.id !== id);
        return remaining.length ? remaining : [emptyPositionDraft("row-empty")];
      })}
    />
  );
}

it("adds, edits, normalizes, and removes manual positions", async () => {
  const user = userEvent.setup();
  render(<EditorHarness />);

  await user.type(screen.getByLabelText("第 1 行股票代码"), "aapl.us");
  await user.type(screen.getByLabelText("第 1 行持有数量"), "1");
  await user.type(screen.getByLabelText("第 1 行平均成本"), "333.37");
  await user.tab();
  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("AAPL");

  await user.click(screen.getByRole("button", { name: "添加一只股票" }));
  expect(screen.getByLabelText("第 2 行股票代码")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "删除第 2 行" }));
  expect(screen.queryByLabelText("第 2 行股票代码")).not.toBeInTheDocument();
});

it("links textual validation errors to each field", () => {
  render(
    <EditorHarness
      initialErrors={{
        "row-1": { ticker: "请输入股票代码", shares: "数量必须大于 0" },
      }}
    />,
  );

  const ticker = screen.getByLabelText("第 1 行股票代码");
  const shares = screen.getByLabelText("第 1 行持有数量");
  expect(ticker).toHaveAttribute("aria-describedby", "row-1-ticker-error");
  expect(shares).toHaveAttribute("aria-describedby", "row-1-shares-error");
  expect(screen.getByText("请输入股票代码")).toBeInTheDocument();
  expect(screen.getByText("数量必须大于 0")).toBeInTheDocument();
});

it("keeps one editable row when the final row is removed", async () => {
  const user = userEvent.setup();
  render(<EditorHarness />);

  await user.click(screen.getByRole("button", { name: "删除第 1 行" }));

  expect(screen.getByLabelText("第 1 行股票代码")).toHaveValue("");
});
