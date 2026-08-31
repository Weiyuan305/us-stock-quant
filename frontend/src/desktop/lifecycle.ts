import { invoke as tauriInvoke } from "@tauri-apps/api/core";
import type { DesktopInvoke } from "./runtime";

export interface AutostartStatus { enabled: boolean }
export interface LocalDataReceipt { directories_removed: number; keychain_items_removed: number }

function decodeAutostart(value: unknown): AutostartStatus {
  if (typeof value !== "object" || value === null || Array.isArray(value)
    || Object.keys(value).length !== 1 || !("enabled" in value)
    || typeof (value as { enabled?: unknown }).enabled !== "boolean") {
    throw new Error("desktop_invalid_autostart_status");
  }
  return value as AutostartStatus;
}

const invoke = tauriInvoke as DesktopInvoke;

export async function autostartStatus(command: DesktopInvoke = invoke): Promise<AutostartStatus> {
  return decodeAutostart(await command("autostart_status"));
}

export async function setAutostart(enabled: boolean, command: DesktopInvoke = invoke): Promise<AutostartStatus> {
  return decodeAutostart(await command("set_autostart", { enabled }));
}

export async function refreshNow(command: DesktopInvoke = invoke): Promise<void> {
  await command("refresh_now");
}

export async function showLogs(command: DesktopInvoke = invoke): Promise<void> {
  await command("show_logs");
}

export async function quitNorthstar(command: DesktopInvoke = invoke): Promise<void> {
  await command("quit_northstar");
}

export async function deleteAllLocalData(
  confirmation: string,
  command: DesktopInvoke = invoke,
): Promise<LocalDataReceipt> {
  const value = await command("delete_all_local_data", { confirmation });
  if (typeof value !== "object" || value === null || Array.isArray(value)
    || typeof (value as { directories_removed?: unknown }).directories_removed !== "number"
    || typeof (value as { keychain_items_removed?: unknown }).keychain_items_removed !== "number") {
    throw new Error("desktop_invalid_delete_receipt");
  }
  return value as LocalDataReceipt;
}
