import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiProvider } from "../../app/ApiProvider";
import { DataAuthorityPanel } from "./DataAuthorityPanel";

const requirement = {
  requirement_id: "massive_bars/us_equity_daily_bars",
  provider: "massive_bars",
  dataset: "us_equity_daily_bars",
  terms_url: "https://massive.com/terms/market_data_terms.pdf",
  permissions: ["live_decision", "historical_backtest", "raw_storage", "derived_storage"] as const,
  required: true,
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

  expect(await screen.findByRole("link", { name: "查看 Massive Bars 官方条款" })).toHaveAttribute(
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

it("shows a saved confirmation when reopened without submitting it again", async () => {
  const confirmDataAuthority = vi.fn();
  const client = {
    dataAuthorityRequirements: async () => ({ items: [{ ...requirement, confirmed_until: "2027-09-04T23:59:59Z" }] }),
    confirmDataAuthority,
  };
  render(<ApiProvider client={client as never}><DataAuthorityPanel /></ApiProvider>);
  expect(await screen.findByText(/已确认 · 有效期至 2027-09-04/)).toBeInTheDocument();
  expect(screen.getByLabelText("到期日")).toHaveValue("2027-09-04");
  expect(screen.getByRole("checkbox", { name: /我已阅读并确认/ })).not.toBeChecked();
  expect(confirmDataAuthority).not.toHaveBeenCalled();
});

it("labels original SEC filing storage as an optional separate permission", async () => {
  const optional = {
    ...requirement,
    requirement_id: "sec_edgar/original_filing",
    provider: "sec_edgar",
    dataset: "original_filing",
    permissions: ["historical_backtest", "raw_storage"],
    required: false,
    document_checksum: null,
    captured_at: null,
    confirmed_until: null,
  };
  const client = { dataAuthorityRequirements: async () => ({ items: [optional] }) };
  render(<ApiProvider client={client as never}><DataAuthorityPanel /></ApiProvider>);

  expect(await screen.findByText("SEC EDGAR 原始申报")).toBeInTheDocument();
  expect(screen.getByText(/未授权前不会采集或保存原始申报/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认此来源授权" })).toBeDisabled();
});

it("explains that FDIC historical reports are separately authorized and not yet a validated factor", async () => {
  const optional = {
    ...requirement,
    requirement_id: "fdic_bankfind/bank_call_reports",
    provider: "fdic_bankfind",
    dataset: "bank_call_reports",
    terms_url: "https://www.fdic.gov/about/website-policies",
    permissions: ["historical_backtest", "raw_storage"],
    required: false,
    document_checksum: null,
    captured_at: null,
    confirmed_until: null,
  };
  const client = { dataAuthorityRequirements: async () => ({ items: [optional] }) };
  render(<ApiProvider client={client as never}><DataAuthorityPanel /></ApiProvider>);

  expect(await screen.findByText("FDIC BankFind 历史季报")).toBeInTheDocument();
  expect(screen.getByText(/不能仅凭季末日期用于点时回测/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /配置 FFIEC PWS 令牌/ })).toHaveAttribute(
    "href", "/settings/providers#ffiec-pws",
  );
  expect(screen.getByRole("link", { name: "查看 FDIC BankFind 历史季报 官方条款" })).toHaveAttribute(
    "href", optional.terms_url,
  );
  expect(screen.getByRole("button", { name: "确认此来源授权" })).toBeDisabled();
});

it("reveals the FDIC card when the user opens its direct link", async () => {
  const optional = {
    ...requirement,
    requirement_id: "fdic_bankfind/bank_call_reports",
    provider: "fdic_bankfind",
    dataset: "bank_call_reports",
    permissions: ["historical_backtest", "raw_storage"],
    required: false,
    confirmed_until: null,
  };
  const scrollIntoView = vi.fn();
  const previous = HTMLElement.prototype.scrollIntoView;
  const previousHash = window.location.hash;
  HTMLElement.prototype.scrollIntoView = scrollIntoView;
  window.history.replaceState(null, "", "#fdic-bankfind");
  try {
    const client = { dataAuthorityRequirements: async () => ({ items: [optional] }) };
    render(<ApiProvider client={client as never}><DataAuthorityPanel /></ApiProvider>);
    const card = (await screen.findByText("FDIC BankFind 历史季报")).closest("article");
    expect(card).toHaveAttribute("id", "fdic-bankfind");
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledWith({ block: "start" }));
  } finally {
    HTMLElement.prototype.scrollIntoView = previous;
    window.history.replaceState(null, "", previousHash || window.location.pathname);
  }
});
