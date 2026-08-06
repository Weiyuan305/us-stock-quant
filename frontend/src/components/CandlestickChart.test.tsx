import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { PriceBar } from "../api/contracts";
import { aggregateBars, CandlestickChart } from "./CandlestickChart";

const bars: PriceBar[] = Array.from({ length: 70 }, (_, index) => ({
  session: new Date(Date.UTC(2026, 0, index + 1)).toISOString().slice(0, 10),
  open: 100 + index,
  high: 104 + index,
  low: 98 + index,
  close: 102 + index,
  adjusted_close: 102 + index,
  volume: 1_000 + index * 10,
}));

it("aggregates daily bars into weekly and monthly OHLCV", () => {
  const weekly = aggregateBars(bars, "week");
  const monthly = aggregateBars(bars, "month");

  expect(weekly.length).toBeLessThan(bars.length);
  expect(monthly.length).toBeLessThan(weekly.length);
  expect(weekly[0].open).toBe(bars[0].open);
  expect(weekly[0].high).toBe(Math.max(...bars.slice(0, weekly[0].sourceCount).map((bar) => bar.high)));
  expect(weekly[0].volume).toBe(bars.slice(0, weekly[0].sourceCount).reduce((sum, bar) => sum + bar.volume, 0));
});

it("renders numerical candles moving averages volume and an accessible fallback", async () => {
  const user = userEvent.setup();
  render(<CandlestickChart bars={bars} ticker="AAPL" />);

  expect(screen.getAllByTestId("candle")).toHaveLength(70);
  expect(screen.getAllByTestId("volume-bar")).toHaveLength(70);
  expect(screen.getByTestId("ma20-path")).toHaveAttribute("d", expect.stringContaining("L"));
  expect(screen.getByTestId("ma60-path")).toHaveAttribute("d", expect.stringContaining("L"));
  expect(screen.getByRole("button", { name: "日线" })).toHaveAttribute("aria-pressed", "true");

  await user.click(screen.getByRole("button", { name: "周线" }));
  expect(screen.getAllByTestId("candle").length).toBeLessThan(70);
  expect(screen.getByText("查看价格数据表")).toBeInTheDocument();
});

