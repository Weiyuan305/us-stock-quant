import type { ReactNode } from "react";
import { ApiError } from "../api/client";

export function LoadingState({ label = "正在读取研究数据" }: { label?: string }) {
  return (
    <div className="state-panel loading-state" role="status" aria-live="polite">
      <span className="loading-orbit" aria-hidden="true" />
      <p>{label}…</p>
    </div>
  );
}

export function EmptyState({ title, detail, action }: { title: string; detail: string; action?: ReactNode }) {
  return (
    <section className="state-panel empty-state">
      <span className="state-symbol" aria-hidden="true">○</span>
      <h2>{title}</h2>
      <p>{detail}</p>
      {action}
    </section>
  );
}

export function ErrorState({ error, retry }: { error: unknown; retry?: () => void }) {
  const message = error instanceof ApiError ? error.message : error instanceof Error ? error.message : "未知错误";
  return (
    <section className="state-panel error-state" role="alert">
      <span className="state-symbol" aria-hidden="true">!</span>
      <h2>暂时无法完成</h2>
      <p>{message}</p>
      {retry && <button className="secondary-button" onClick={retry}>重新尝试</button>}
    </section>
  );
}

