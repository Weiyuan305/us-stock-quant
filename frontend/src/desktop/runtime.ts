import { invoke as tauriInvoke } from "@tauri-apps/api/core";
import { ApiClient } from "../api/client";

export type DesktopInvoke = (
  command: string,
  arguments_?: Record<string, unknown>,
) => Promise<unknown>;

interface ApiResponse {
  status: number;
  headers: Record<string, string>;
  body: string;
}

interface RuntimeClientOptions {
  isTauri?: boolean;
  invoke?: DesktopInvoke;
  fetcher?: typeof globalThis.fetch;
}

function isTauriRuntime(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

function decodeApiResponse(value: unknown): ApiResponse {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new Error("desktop_invalid_response");
  }
  const item = value as Record<string, unknown>;
  if (
    Object.keys(item).some((key) => !["status", "headers", "body"].includes(key)) ||
    !Number.isInteger(item.status) ||
    typeof item.status !== "number" ||
    item.status < 100 ||
    item.status > 599 ||
    typeof item.body !== "string" ||
    typeof item.headers !== "object" ||
    item.headers === null ||
    Array.isArray(item.headers)
  ) {
    throw new Error("desktop_invalid_response");
  }
  const headers = Object.fromEntries(
    Object.entries(item.headers as Record<string, unknown>).map(([key, header]) => {
      if (typeof header !== "string") throw new Error("desktop_invalid_response");
      return [key, header];
    }),
  );
  return { status: item.status, headers, body: item.body };
}

function desktopFetcher(invoke: DesktopInvoke): typeof globalThis.fetch {
  return (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const path = typeof input === "string" ? input : input.toString();
    if (!path.startsWith("/api/v1/") || path.includes("://")) {
      throw new Error("desktop_invalid_api_path");
    }
    if (/[?&]mode=demo(?:&|$)/.test(path)) {
      throw new Error("desktop_live_only");
    }
    if (init.signal?.aborted) throw new DOMException("Aborted", "AbortError");
    const method = (init.method ?? "GET").toUpperCase();
    if (!["GET", "POST", "PUT", "DELETE"].includes(method)) {
      throw new Error("desktop_invalid_api_method");
    }
    if (init.body !== undefined && typeof init.body !== "string") {
      throw new Error("desktop_invalid_api_body");
    }
    const response = decodeApiResponse(await invoke("api_request", {
      method,
      path,
      body: init.body ?? null,
    }));
    return new Response(response.body, {
      status: response.status,
      headers: response.headers,
    });
  }) as typeof globalThis.fetch;
}

export async function createRuntimeApiClient(
  options: RuntimeClientOptions = {},
): Promise<ApiClient> {
  if (!(options.isTauri ?? isTauriRuntime())) {
    return new ApiClient("", options.fetcher ?? globalThis.fetch.bind(globalThis));
  }
  const invoke = options.invoke ?? (tauriInvoke as DesktopInvoke);
  await invoke("runtime_connection");
  return new ApiClient("", desktopFetcher(invoke));
}
