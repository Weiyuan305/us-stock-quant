import type { QuoteEvent } from "./contracts";

export interface SocketLike {
  onopen: (() => void) | null;
  onmessage: ((event: { data: string }) => void) | null;
  onclose: ((event: { code: number }) => void) | null;
  onerror: (() => void) | null;
  close(): void;
}

export interface QuoteStreamLike {
  connect(): void;
  close(): void;
  subscribe(listener: (event: QuoteEvent) => void): () => void;
}

type SocketFactory = (url: string) => SocketLike;

const reconnectDelays = [1_000, 2_000, 4_000, 8_000, 16_000, 30_000];

function socketUrl(path: string): string {
  if (/^wss?:\/\//.test(path)) return path;
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}${path.startsWith("/") ? path : `/${path}`}`;
}

function decodeEvent(data: string): QuoteEvent | null {
  try {
    const value: unknown = JSON.parse(data);
    if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
    const event = value as Record<string, unknown>;
    if (
      event.type !== "snapshot" &&
      event.type !== "quote" &&
      event.type !== "provider_status" &&
      event.type !== "alert" &&
      event.type !== "heartbeat"
    ) {
      return null;
    }
    return event as QuoteEvent;
  } catch {
    return null;
  }
}

export class QuoteStream implements QuoteStreamLike {
  private socket: SocketLike | null = null;
  private reconnectTimer: number | null = null;
  private reconnectAttempt = 0;
  private explicitlyClosed = true;
  private readonly listeners = new Set<(event: QuoteEvent) => void>();

  constructor(
    private readonly path = "/api/v1/quotes/stream",
    private readonly socketFactory: SocketFactory = (url) =>
      new WebSocket(url) as unknown as SocketLike,
  ) {}

  subscribe(listener: (event: QuoteEvent) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  connect(): void {
    this.explicitlyClosed = false;
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    const socket = this.socketFactory(socketUrl(this.path));
    this.socket = socket;
    socket.onopen = () => {
      this.reconnectAttempt = 0;
    };
    socket.onmessage = (message) => {
      const event = decodeEvent(message.data);
      if (event !== null) this.listeners.forEach((listener) => listener(event));
    };
    socket.onerror = () => undefined;
    socket.onclose = (event) => {
      if (this.socket === socket) this.socket = null;
      if (this.explicitlyClosed || event.code === 1000) return;
      this.listeners.forEach((listener) =>
        listener({ type: "provider_status", provider: "alpaca", state: "disconnected" }),
      );
      const delay = reconnectDelays[
        Math.min(this.reconnectAttempt, reconnectDelays.length - 1)
      ];
      this.reconnectAttempt += 1;
      this.reconnectTimer = window.setTimeout(() => this.connect(), delay);
    };
  }

  close(): void {
    this.explicitlyClosed = true;
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    const socket = this.socket;
    this.socket = null;
    socket?.close();
  }
}
