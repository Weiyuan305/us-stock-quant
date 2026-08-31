import { invoke as tauriInvoke } from "@tauri-apps/api/core";
import type { DesktopInvoke } from "./runtime";

export async function signalFrontendReady(
  invoke: DesktopInvoke = tauriInvoke as DesktopInvoke,
): Promise<void> {
  if (await invoke("frontend_ready") !== true) {
    throw new Error("desktop_frontend_ready_invalid");
  }
}
