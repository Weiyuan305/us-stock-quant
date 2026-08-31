import { describe, expect, it, vi } from "vitest";
import { signalFrontendReady } from "./ready";

describe("desktop frontend readiness", () => {
  it("accepts only the native ready acknowledgement", async () => {
    const invoke = vi.fn().mockResolvedValue(true);

    await expect(signalFrontendReady(invoke)).resolves.toBeUndefined();
    expect(invoke).toHaveBeenCalledWith("frontend_ready");
  });

  it("rejects malformed native acknowledgements", async () => {
    await expect(signalFrontendReady(vi.fn().mockResolvedValue("true"))).rejects.toThrow(
      "desktop_frontend_ready_invalid",
    );
  });
});
