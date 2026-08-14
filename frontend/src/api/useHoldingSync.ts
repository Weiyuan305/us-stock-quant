import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../app/ApiProvider";
import type { ApiClient } from "./client";
import type { PortfolioHoldingSync } from "./contracts";

interface HoldingSyncOptions {
  client?: ApiClient;
  pollIntervalMs?: number;
}

export interface HoldingSyncResult {
  status: PortfolioHoldingSync | null;
  loading: boolean;
  retrying: boolean;
  error: unknown;
  reload: () => void;
  retry: () => Promise<void>;
}

const TERMINAL_STATES = new Set(["ready", "partial", "failed"]);

export function useHoldingSync(
  portfolioId: string | null,
  options: HoldingSyncOptions = {},
): HoldingSyncResult {
  const contextClient = useApi();
  const client = options.client ?? contextClient;
  const pollIntervalMs = options.pollIntervalMs ?? 1_000;
  const requestSequence = useRef(0);
  const [status, setStatus] = useState<PortfolioHoldingSync | null>(null);
  const [loading, setLoading] = useState(Boolean(portfolioId));
  const [retrying, setRetrying] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((current) => current + 1), []);

  useEffect(() => {
    const sequence = ++requestSequence.current;
    const controller = new AbortController();
    let timer: number | null = null;
    setStatus(null);
    setError(null);
    setLoading(Boolean(portfolioId));

    if (!portfolioId) {
      return () => controller.abort();
    }

    const poll = async () => {
      try {
        const next = await client.holdingSync(portfolioId, controller.signal);
        if (controller.signal.aborted || requestSequence.current !== sequence) return;
        setStatus(next);
        setLoading(false);
        if (!next.items.every((item) => TERMINAL_STATES.has(item.state))) {
          timer = window.setTimeout(poll, pollIntervalMs);
        }
      } catch (reason) {
        if (controller.signal.aborted || requestSequence.current !== sequence) return;
        setError(reason);
        setLoading(false);
      }
    };
    void poll();

    return () => {
      controller.abort();
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [client, pollIntervalMs, portfolioId, version]);

  const retry = useCallback(async () => {
    if (!portfolioId) return;
    setRetrying(true);
    setError(null);
    try {
      await client.retryHoldingSync(portfolioId);
      setVersion((current) => current + 1);
    } catch (reason) {
      setError(reason);
    } finally {
      setRetrying(false);
    }
  }, [client, portfolioId]);

  return { status, loading, retrying, error, reload, retry };
}
