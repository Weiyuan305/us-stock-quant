import { describe, expect, it, vi } from "vitest";
import { deleteProviderSecret, saveProviderSecret } from "./keychain";


describe("desktop provider Keychain client", () => {
  it("saves a secret and returns only non-secret metadata", async () => {
    const invoke = vi.fn().mockResolvedValue({
      present: true,
      suffix: "1234",
      core_restarted: true,
    });
    const marker = "abcd-1234";

    const result = await saveProviderSecret(
      { provider_id: "twelve_data", field: "api_key", value: marker },
      invoke,
    );

    expect(invoke).toHaveBeenCalledWith("save_provider_secret", {
      input: { provider_id: "twelve_data", field: "api_key", value: marker },
    });
    expect(result).toEqual({ present: true, suffix: "1234", core_restarted: true });
    expect(JSON.stringify(result)).not.toContain(marker);
  });

  it("deletes without exposing a read-secret operation", async () => {
    const invoke = vi.fn().mockResolvedValue({
      present: false,
      suffix: null,
      core_restarted: true,
    });

    await expect(deleteProviderSecret(
      { provider_id: "twelve_data", field: "api_key" },
      invoke,
    )).resolves.toEqual({ present: false, suffix: null, core_restarted: true });
    expect(invoke).toHaveBeenCalledWith("delete_provider_secret", {
      input: { provider_id: "twelve_data", field: "api_key" },
    });
  });

  it("rejects malformed native receipts", async () => {
    const invoke = vi.fn().mockResolvedValue({ present: true, suffix: "full-secret", core_restarted: true });
    await expect(saveProviderSecret(
      { provider_id: "twelve_data", field: "api_key", value: "abcd-1234" },
      invoke,
    )).rejects.toThrow("desktop_invalid_secret_receipt");
  });
});
