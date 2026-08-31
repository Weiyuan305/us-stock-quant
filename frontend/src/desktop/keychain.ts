import { invoke as tauriInvoke } from "@tauri-apps/api/core";
import type { DesktopInvoke } from "./runtime";


export interface SaveProviderSecretInput {
  provider_id: string;
  field: string;
  value: string;
}

export interface DeleteProviderSecretInput {
  provider_id: string;
  field: string;
}

export interface SecretReceipt {
  present: boolean;
  suffix: string | null;
  core_restarted: boolean;
}

function decodeReceipt(value: unknown): SecretReceipt {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new Error("desktop_invalid_secret_receipt");
  }
  const receipt = value as Record<string, unknown>;
  if (
    Object.keys(receipt).length !== 3 ||
    !["present", "suffix", "core_restarted"].every((key) => key in receipt) ||
    typeof receipt.present !== "boolean" ||
    typeof receipt.core_restarted !== "boolean" ||
    !(receipt.suffix === null || (
      typeof receipt.suffix === "string" &&
      receipt.suffix.length === 4 &&
      !/\s/.test(receipt.suffix)
    )) ||
    (receipt.present !== (receipt.suffix !== null))
  ) {
    throw new Error("desktop_invalid_secret_receipt");
  }
  return receipt as unknown as SecretReceipt;
}

export async function saveProviderSecret(
  input: SaveProviderSecretInput,
  invoke: DesktopInvoke = tauriInvoke as DesktopInvoke,
): Promise<SecretReceipt> {
  return decodeReceipt(await invoke("save_provider_secret", { input }));
}

export async function deleteProviderSecret(
  input: DeleteProviderSecretInput,
  invoke: DesktopInvoke = tauriInvoke as DesktopInvoke,
): Promise<SecretReceipt> {
  return decodeReceipt(await invoke("delete_provider_secret", { input }));
}
