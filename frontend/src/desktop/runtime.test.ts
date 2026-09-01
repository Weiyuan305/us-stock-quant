import { describe, expect, it, vi } from "vitest";
import { createRuntimeApiClient } from "./runtime";

describe("desktop runtime transport", () => {
  it("uses Tauri IPC without exposing a desktop token to JavaScript", async () => {
    const invoke = vi.fn().mockResolvedValue({
      status: 200,
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ status: "ok", service: "us-stock-quant", api_version: "v1" }),
    });
    const api = await createRuntimeApiClient({ isTauri: true, invoke });

    await api.health();

    expect(invoke).toHaveBeenCalledWith("api_request", expect.objectContaining({
      method: "GET",
      path: "/api/v1/health",
    }));
    expect(JSON.stringify(invoke.mock.calls)).not.toContain("X-Northstar-Session");
    expect(JSON.stringify(invoke.mock.calls).toLowerCase()).not.toContain("token");
  });

  it("keeps browser development on the existing fetch path", async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      status: "ok",
      service: "us-stock-quant",
      api_version: "v1",
    }), { status: 200 }));
    const invoke = vi.fn();
    const api = await createRuntimeApiClient({ isTauri: false, invoke, fetcher });

    await api.health();

    expect(fetcher).toHaveBeenCalledWith("/api/v1/health", expect.any(Object));
    expect(invoke).not.toHaveBeenCalled();
  });

  it("rejects demo requests before desktop IPC", async () => {
    const invoke = vi.fn();
    const api = await createRuntimeApiClient({ isTauri: true, invoke });
    api.setMode("demo");

    await expect(api.latestScreening()).rejects.toThrow(/desktop_live_only/);
    expect(invoke).toHaveBeenCalledTimes(1);
    expect(invoke).toHaveBeenCalledWith("runtime_connection");
  });
});
