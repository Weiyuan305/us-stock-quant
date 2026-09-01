import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiProvider } from "../../app/ApiProvider";
import { DataAuthorityPanel } from "./DataAuthorityPanel";

const requirement = {
  requirement_id: "twelve_data_bars/us_equity_daily_bars",
  provider: "twelve_data_bars",
  dataset: "us_equity_daily_bars",
  terms_url: "https://twelvedata.com/terms",
  permissions: ["live_decision", "historical_backtest", "raw_storage", "derived_storage"] as const,
  document_checksum: "a".repeat(64),
  captured_at: "2026-08-28T12:00:00Z",
};

it("never prechecks authority and confirms only after an explicit choice", async () => {
  const confirmed: unknown[] = [];
  const client = {
    dataAuthorityRequirements: async () => ({ items: [requirement] }),
    refreshDataAuthorityRequirements: async () => ({ items: [requirement] }),
    confirmDataAuthority: async (input: unknown) => {
      confirmed.push(input);
      return {};
    },
  };
  render(
    <ApiProvider client={client as never}>
      <DataAuthorityPanel />
    </ApiProvider>,
  );

  expect(await screen.findByRole("link", { name: "查看 Twelve Data Bars 官方条款" })).toHaveAttribute(
    "href",
    requirement.terms_url,
  );
  expect(screen.getByText("aaaaaaaaaaaa…")).toBeInTheDocument();
  const checkbox = screen.getByRole("checkbox", { name: /我已阅读并确认/ });
  const confirm = screen.getByRole("button", { name: "确认此来源授权" });
  expect(checkbox).not.toBeChecked();
  expect(confirm).toBeDisabled();

  await userEvent.click(checkbox);
  await userEvent.click(confirm);

  expect(confirmed).toHaveLength(1);
  expect(confirmed[0]).toMatchObject({
    requirement_id: requirement.requirement_id,
    document_checksum: requirement.document_checksum,
    confirmed: true,
  });
});
