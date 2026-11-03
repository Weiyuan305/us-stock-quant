import { openUrl } from "@tauri-apps/plugin-opener";
import type { ReactNode } from "react";

function validatedHttpsUrl(value: string): string | null {
  try {
    const parsed = new URL(value);
    return parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

export function OfficialExternalLink({
  href,
  children,
  className,
  onAttempt,
  onFailure,
}: {
  href: string;
  children: ReactNode;
  className?: string;
  onAttempt?: () => void;
  onFailure: () => void;
}) {
  const safeHref = validatedHttpsUrl(href);
  const isTauri = "__TAURI_INTERNALS__" in window;

  if (safeHref !== null && !isTauri) {
    return (
      <a
        className={className}
        href={safeHref}
        rel="noopener noreferrer"
        onClick={onAttempt}
      >
        {children}
      </a>
    );
  }

  return (
    <button
      type="button"
      className={className}
      onClick={() => {
        onAttempt?.();
        if (safeHref === null) {
          onFailure();
          return;
        }
        void openUrl(safeHref).catch(onFailure);
      }}
    >
      {children}
    </button>
  );
}
