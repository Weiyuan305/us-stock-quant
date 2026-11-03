import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useApi } from "../../app/ApiProvider";
import { ApiError } from "../../api/client";
import type { ActivationWarning } from "../../api/contracts";

const WARNING_LABELS: Record<ActivationWarning, string> = {
  short_shadow_history: "旧版影子历史不足（不可绕过）",
  optional_provider_coverage: "可选数据源覆盖受限",
  large_holding_change: "候选持仓变化较大",
  small_regime_sample: "市场状态样本较少",
};

interface StrategyActivationSheetProps {
  mode: "activate" | "rollback";
  identity: string;
  title: string;
  warnings: ActivationWarning[];
  onClose: () => void;
  onCompleted: (resultId: string | null) => void;
  onConflict?: () => void;
}

export function StrategyActivationSheet({
  mode,
  identity,
  title,
  warnings,
  onClose,
  onCompleted,
  onConflict,
}: StrategyActivationSheetProps) {
  const api = useApi();
  const dialogRef = useRef<HTMLDivElement>(null);
  const noteRef = useRef<HTMLTextAreaElement>(null);
  const [note, setNote] = useState("");
  const [acknowledged, setAcknowledged] = useState<ActivationWarning[]>([]);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<"conflict" | "failed" | null>(null);
  const heading = mode === "activate" ? "确认策略启用请求" : "确认策略回滚请求";

  useEffect(() => {
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    noteRef.current?.focus();
    return () => {
      document.body.style.overflow = previous;
    };
  }, []);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      onClose();
      return;
    }
    if (event.key !== "Tab") return;
    const focusable = Array.from(
      dialogRef.current?.querySelectorAll<HTMLElement>(
        "textarea, input, button:not([disabled]):not([tabindex='-1'])",
      ) ?? [],
    );
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable.at(-1)!;
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setWorking(true);
    setError(null);
    const idempotencyKey = `${mode}-${Date.now().toString(36)}-${identity.slice(0, 12)}`;
    try {
      const run = mode === "activate"
        ? await api.requestStrategyActivation(identity, {
          warnings: acknowledged,
          note: note.trim(),
          idempotency_key: idempotencyKey,
        })
        : await api.requestStrategyRollback(identity, {
          note: note.trim(),
          idempotency_key: idempotencyKey,
        });
      onCompleted(run.result_id ?? null);
      onClose();
    } catch (reason) {
      if (reason instanceof ApiError && reason.code === "activation_conflict") {
        setError("conflict");
        onConflict?.();
      } else {
        setError("failed");
      }
    } finally {
      setWorking(false);
    }
  };

  return (
    <div className="research-sheet-backdrop">
      <div
        ref={dialogRef}
        className="research-sheet activation-sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby="activation-sheet-title"
        onKeyDown={onKeyDown}
      >
        <header>
          <div><span>HUMAN APPROVAL</span><h2 id="activation-sheet-title">{heading}</h2></div>
          <button type="button" tabIndex={-1} className="icon-button" aria-label="关闭" onClick={onClose}>×</button>
        </header>
        <form onSubmit={(event) => void submit(event)}>
          <div className="activation-target">
            <span>{mode === "activate" ? "候选策略" : "原启用记录"}</span><strong>{title}</strong>
          </div>
          {mode === "activate" && warnings.length ? (
            <fieldset>
              <legend>必须逐项确认的限制</legend>
              {warnings.map((warning) => (
                <label className="research-check-row" key={warning}>
                  <input
                    type="checkbox"
                    checked={acknowledged.includes(warning)}
                    onChange={(event) => setAcknowledged((current) => (
                      event.target.checked
                        ? [...current, warning]
                        : current.filter((item) => item !== warning)
                    ))}
                  />
                  <span>{WARNING_LABELS[warning]}</span>
                </label>
              ))}
            </fieldset>
          ) : null}
          <label>
            <span>{mode === "activate" ? "审批备注" : "回滚备注"}</span>
            <textarea
              ref={noteRef}
              value={note}
              minLength={1}
              maxLength={1000}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>
          <p className="research-sheet-note">
            {mode === "activate"
              ? "请求只进入待生效状态；下一次成功 LIVE 刷新才会原子发布新策略。"
              : "回滚不会删除历史版本；下一次成功 LIVE 刷新会重新启用上一正式版本。"}
          </p>
          {error === "conflict" ? (
            <p role="alert">正式策略已变化，已刷新最新版本，请重新核对后再提交。</p>
          ) : null}
          {error === "failed" ? (
            <p role="alert">请求没有创建。当前正式策略保持不变，请核对证据状态后重试。</p>
          ) : null}
          <footer>
            <button
              type="submit"
              className="primary-button"
              disabled={
                working
                || !note.trim()
                || (mode === "activate" && acknowledged.length !== warnings.length)
              }
            >
              {working
                ? "正在提交…"
                : mode === "activate" ? "创建待生效请求" : "创建回滚请求"}
            </button>
            <button type="button" className="secondary-button" onClick={onClose}>取消</button>
          </footer>
        </form>
      </div>
    </div>
  );
}
