import { useCallback, useEffect, useMemo, useState } from "react";
import { useApi } from "../app/ApiProvider";
import type { ApiClient } from "./client";
import type { MarketAlert, QuoteEvent, RealtimeQuote } from "./contracts";
import { createRuntimeQuoteStream, type QuoteStreamLike } from "./quoteStream";

export type QuoteConnectionState =
  | "connecting"
  | "connected"
  | "reconnecting"
  | "disconnected"
  | "unconfigured"
  | "error";

interface UseQuotesOptions {
  client?: ApiClient;
  streamFactory?: () => QuoteStreamLike;
}

export interface UseQuotesResult {
  quotes: Record<string, RealtimeQuote>;
  connectionState: QuoteConnectionState;
  alerts: MarketAlert[];
  error: unknown;
  retry: () => void;
}

const defaultStreamFactory = () => createRuntimeQuoteStream();

function quoteMap(items: RealtimeQuote[]): Record<string, RealtimeQuote> {
  return Object.fromEntries(items.map((item) => [item.ticker, item]));
}

export function useQuotes(
  symbols: string[],
  options: UseQuotesOptions = {},
): UseQuotesResult {
  const contextClient = useApi();
  const client = options.client ?? contextClient;
  const streamFactory = options.streamFactory ?? defaultStreamFactory;
  const symbolKey = symbols
    .map((item) => item.trim().toUpperCase().replace(".", "-"))
    .filter(Boolean)
    .join(",");
  const normalizedSymbols = useMemo(
    () => Array.from(new Set(symbolKey.split(",").filter(Boolean))),
    [symbolKey],
  );
  const [quotes, setQuotes] = useState<Record<string, RealtimeQuote>>({});
  const [alerts, setAlerts] = useState<MarketAlert[]>([]);
  const [connectionState, setConnectionState] =
    useState<QuoteConnectionState>("connecting");
  const [error, setError] = useState<unknown>(null);
  const [version, setVersion] = useState(0);
  const retry = useCallback(() => setVersion((value) => value + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    let stream: QuoteStreamLike | null = null;
    let unsubscribe: (() => void) | null = null;
    setConnectionState("connecting");
    setError(null);
    const markOffline = () =>
      setConnectionState((current) =>
        current === "unconfigured" ? current : "reconnecting",
      );
    const markOnline = () =>
      setConnectionState((current) =>
        current === "unconfigured" ? current : "connecting",
      );
    window.addEventListener("offline", markOffline);
    window.addEventListener("online", markOnline);

    Promise.all([
      client.providerStatus(controller.signal),
      client.quotes(normalizedSymbols, controller.signal),
      client.alerts(true, controller.signal),
    ]).then(
      ([status, snapshot, alertResponse]) => {
        if (controller.signal.aborted) return;
        setQuotes(quoteMap(snapshot.quotes));
        setAlerts(alertResponse.alerts);
        const realtimeProviders = status.providers.filter(
          (item) =>
            item.configured
            && (item.role === "realtime_quotes" || item.role === "realtime_quote_overflow"),
        );
        if (realtimeProviders.length === 0) {
          setConnectionState("unconfigured");
          return;
        }
        const providerStates = new Map(
          realtimeProviders.map((item) => [
            item.provider,
            item.state === "healthy" ? "connected" : item.state,
          ]),
        );
        const updateConnectionState = () => {
          const states = realtimeProviders.map(
            (provider) => providerStates.get(provider.provider) ?? "pending",
          );
          if (states.includes("connected")) {
            setConnectionState("connected");
          } else if (states.includes("connecting")) {
            setConnectionState("connecting");
          } else if (states.every((state) => state === "authentication" || state === "license")) {
            setConnectionState("error");
          } else if (states.some((state) => state === "disconnected" || state === "network")) {
            setConnectionState("reconnecting");
          } else {
            setConnectionState("connected");
          }
        };
        stream = streamFactory();
        unsubscribe = stream.subscribe((event: QuoteEvent) => {
          if (event.type === "snapshot") {
            setQuotes((current) => ({ ...current, ...quoteMap(event.quotes) }));
            setConnectionState("connected");
          } else if (event.type === "quote") {
            setQuotes((current) => ({ ...current, [event.quote.ticker]: event.quote }));
            providerStates.set(event.quote.provider, "connected");
            setConnectionState("connected");
          } else if (event.type === "alert") {
            setAlerts((current) => [
              event.alert,
              ...current.filter((item) => item.id !== event.alert.id),
            ]);
          } else if (event.type === "provider_status") {
            providerStates.set(event.provider, event.state);
            updateConnectionState();
          }
        });
        stream.connect();
      },
      (reason) => {
        if (!controller.signal.aborted) {
          setError(reason);
          setConnectionState("error");
        }
      },
    );

    return () => {
      window.removeEventListener("offline", markOffline);
      window.removeEventListener("online", markOnline);
      controller.abort();
      unsubscribe?.();
      stream?.close();
    };
  }, [client, normalizedSymbols, streamFactory, version]);

  return { quotes, connectionState, alerts, error, retry };
}
