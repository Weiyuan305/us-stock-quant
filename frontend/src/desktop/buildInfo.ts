import { invoke as tauriInvoke } from "@tauri-apps/api/core";
import type { DesktopInvoke } from "./runtime";

export const NORTHSTAR_RELEASE_PAGE =
  "https://github.com/Weiyuan305/us-stock-quant/releases";

export interface NorthstarBuildInfo {
  version: string;
  commit: string;
  built_at: string;
  target: "aarch64-apple-darwin";
  release_page_url: typeof NORTHSTAR_RELEASE_PAGE;
}

function decodeBuildInfo(value: unknown): NorthstarBuildInfo {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new Error("desktop_invalid_build_info");
  }
  const item = value as Record<string, unknown>;
  if (
    Object.keys(item).some(
      (key) => !["version", "commit", "built_at", "target", "release_page_url"].includes(key),
    ) ||
    typeof item.version !== "string" ||
    typeof item.commit !== "string" ||
    !/^[0-9a-f]{40}$/.test(item.commit) ||
    typeof item.built_at !== "string" ||
    item.target !== "aarch64-apple-darwin" ||
    item.release_page_url !== NORTHSTAR_RELEASE_PAGE
  ) {
    throw new Error("desktop_invalid_build_info");
  }
  return item as unknown as NorthstarBuildInfo;
}

const invoke = tauriInvoke as DesktopInvoke;

export async function getBuildInfo(command: DesktopInvoke = invoke): Promise<NorthstarBuildInfo> {
  return decodeBuildInfo(await command("get_build_info"));
}

export async function openReleasePage(
  url: string,
  command: DesktopInvoke = invoke,
): Promise<void> {
  if (url !== NORTHSTAR_RELEASE_PAGE) throw new Error("desktop_invalid_release_page");
  await command("open_release_page");
}
