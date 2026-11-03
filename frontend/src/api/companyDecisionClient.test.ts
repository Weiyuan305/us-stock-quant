import { describe, expect, it, vi } from "vitest";
import { ApiClient } from "./client";

function response(payload: unknown): Response {
  return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });
}

const current = {
  authority: null,
  decision_readiness: null,
  execution_plan: null,
  company: { ticker: "AAPL", name: "Apple", sector: "Technology", current_holding: false },
  official_decision: null,
  portfolio_impact: null,
  price_and_factors: {
    session: "2026-08-20", source: "latest_adjusted_close", price: 220,
    rank: 1, score: 92, coverage: 0.75, positive_drivers: ["盈利质量"], risk_driver: "估值",
    factor_contributions: [],
  },
  strategy_evidence: {
    strategy_version_id: null, capital_evidence_checksum: null,
    capital_evidence_state: "unavailable", state: "unavailable",
  },
  news_evidence: { state: "unavailable" },
  ai_research_evidence: { state: "unavailable" },
  history: [],
  data_health: { state: "decision_unavailable", limitations: ["current_personalized_decision_unavailable"] },
};

const official = {
  ticker: "AAPL", company_name: "Apple", action: "reduce", side: "sell",
  reason_code: "target_rebalance", reason: "降低集中度", rank: 1, score: 92,
  coverage: 0.75, current_holding: true, sector: "Technology", current_shares: 10,
  target_shares: 8, share_delta: -2, current_price: 220, current_value: 2200,
  target_value: 1760, dollar_delta: -440, current_weight: 0.14, target_weight: 0.1,
  weight_delta: -0.04, cost_basis: 180, unrealized_return: 0.22, risk_share: 0.17,
  price_session: "2026-08-20", price_source: "latest_adjusted_close",
  positive_drivers: ["盈利质量"], risk_driver: "集中度", factor_contributions: [], overlay_state: "base",
  evidence: {
    snapshot_id: "snapshot-1", strategy_version_id: "strategy-1",
    capital_evidence_checksum: "c".repeat(64), news_state: "available", ai_state: "partial",
  },
};

describe("company decision client boundary", () => {
  it("reads current LIVE decisions through the strict public route", async () => {
    const fetcher = vi.fn().mockResolvedValue(response(current));
    const result = await new ApiClient("", fetcher).currentCompanyDecision("AAPL");

    expect(result.official_decision).toBeNull();
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/stocks/AAPL/decision?mode=live",
      expect.objectContaining({ signal: undefined }),
    );
  });

  it("rejects unknown nested fields before sensitive payloads reach the UI", async () => {
    const fetcher = vi.fn().mockResolvedValue(response({
      ...current,
      data_health: { ...current.data_health, raw_payload: { api_key: "must-not-survive" } },
    }));

    await expect(new ApiClient("", fetcher).currentCompanyDecision("AAPL")).rejects.toMatchObject({
      code: "invalid_response",
    });
  });

  it("rejects a self-conflicting official action and side", async () => {
    const fetcher = vi.fn().mockResolvedValue(response({
      ...current,
      official_decision: { ...official, side: "buy" },
    }));

    await expect(new ApiClient("", fetcher).companyDecision("decision-1", "AAPL")).rejects.toMatchObject({
      code: "invalid_response",
    });
  });

  it("rejects out-of-range persisted factor evidence", async () => {
    const fetcher = vi.fn().mockResolvedValue(response({
      ...current,
      price_and_factors: {
        ...current.price_and_factors,
        factor_details: {
          group_scores: { momentum: 101, quality: null, value: 50, risk: 60 },
          reason_codes: [],
        },
      },
    }));

    await expect(new ApiClient("", fetcher).currentCompanyDecision("AAPL")).rejects.toMatchObject({
      code: "invalid_response",
    });
  });

  it("rejects duplicate factor limitation codes", async () => {
    const fetcher = vi.fn().mockResolvedValue(response({
      ...current,
      price_and_factors: {
        ...current.price_and_factors,
        factor_details: {
          group_scores: { momentum: 70, quality: null, value: 50, risk: 60 },
          reason_codes: ["low_factor_coverage", "low_factor_coverage"],
        },
      },
    }));

    await expect(new ApiClient("", fetcher).currentCompanyDecision("AAPL")).rejects.toMatchObject({
      code: "invalid_response",
    });
  });
});
