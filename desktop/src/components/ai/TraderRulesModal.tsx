import { useEffect, useRef, useState } from "react";
import { BookOpen, Loader2, ShieldCheck, X } from "lucide-react";
import { fetchTraderRules, saveTraderRules } from "../../lib/aiWorkspaceApi";
import type { TraderRulesView } from "../../types/aiWorkspace";

export interface TraderRulesModalProps {
  open: boolean;
  onClose: () => void;
  onSaved?: (view: TraderRulesView) => void;
}

const MAX_BYTES = 16 * 1024;

export function TraderRulesModal({ open, onClose, onSaved }: TraderRulesModalProps) {
  const [content, setContent] = useState("");
  const [checklist, setChecklist] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!open) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    setNotice(null);
    void fetchTraderRules(controller.signal)
      .then((view) => {
        if (!controller.signal.aborted) {
          setContent(view.content_markdown);
          setChecklist(view.checklist);
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Не удалось загрузить правила");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, open]);

  if (!open) return null;

  const byteLen = new TextEncoder().encode(content).length;
  const overLimit = byteLen > MAX_BYTES;

  const handleSave = async () => {
    if (saving || overLimit) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const saved = await saveTraderRules(content, controller.signal);
      if (!controller.signal.aborted) {
        setContent(saved.content_markdown);
        setChecklist(saved.checklist);
        setNotice(`Сохранено (${saved.rules_count} пунктов чек-листа).`);
        onSaved?.(saved);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof Error ? err.message : "Не удалось сохранить правила");
      }
    } finally {
      if (!controller.signal.aborted) setSaving(false);
    }
  };

  return (
    <div
      data-testid="trader-rules-modal"
      role="dialog"
      aria-modal="true"
      aria-label="Правила трейдера"
      className="fixed inset-0 z-[105] bg-black/65 backdrop-blur-sm flex items-center justify-center p-4"
    >
      <div className="w-[min(720px,95vw)] max-h-[88vh] rounded-xl bg-[var(--bg-surface)] border border-[var(--border-strong)] shadow-2xl flex flex-col overflow-hidden text-[var(--text-primary)]">
        <div className="h-11 px-4 border-b border-[var(--border-subtle)] flex items-center justify-between shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <BookOpen className="h-4 w-4 text-[var(--color-accent)] shrink-0" strokeWidth={1.5} />
            <span className="text-[13px] font-semibold truncate">
              Правила трейдера (.traderules)
            </span>
          </div>
          <button
            type="button"
            data-testid="trader-rules-close-btn"
            aria-label="Закрыть правила трейдера"
            onClick={onClose}
            className="h-7 w-7 rounded-md hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
          >
            <X className="h-4 w-4" strokeWidth={1.5} />
          </button>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-3 text-[11.5px]">
          <div className="rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-subtle)] px-3 py-2 flex items-start gap-2 text-[10.5px] text-[var(--text-secondary)]">
            <ShieldCheck className="h-3.5 w-3.5 text-[var(--color-up)] shrink-0 mt-0.5" strokeWidth={1.5} />
            <span>
              Правила передаются в AI Copilot и Pre-Trade Coach как пользовательские предпочтения.
              Они никогда не отменяют стену <span className="font-mono text-[var(--text-primary)]">AI-to-Money</span>,{" "}
              <span className="font-mono text-[var(--text-primary)]">RiskEngine</span> и{" "}
              <span className="font-mono text-[var(--text-primary)]">Kill Switch</span>. Секреты и токены запрещены.
            </span>
          </div>

          {error && (
            <div
              data-testid="trader-rules-error"
              className="rounded-md bg-[var(--color-down-tint)] text-[var(--color-down)] px-3 py-2 text-[11px]"
            >
              {error}
            </div>
          )}

          {notice && (
            <div
              data-testid="trader-rules-saved-notice"
              className="rounded-md bg-[var(--color-up-tint)] text-[var(--color-up)] px-3 py-2 text-[11px]"
            >
              {notice}
            </div>
          )}

          {loading ? (
            <div className="flex items-center gap-2 text-[var(--text-muted)] py-6 justify-center">
              <Loader2 className="h-4 w-4 animate-spin" strokeWidth={1.5} />
              <span>Загрузка правил…</span>
            </div>
          ) : (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-[10px] text-[var(--text-muted)]">
                <span>Markdown (маркированные списки попадают в чек-лист Pre-Trade Coach)</span>
                <span
                  data-testid="trader-rules-bytes"
                  className={`font-num tabular-nums ${overLimit ? "text-[var(--color-down)]" : ""}`}
                >
                  {byteLen} / {MAX_BYTES} Б
                </span>
              </div>
              <textarea
                rows={10}
                value={content}
                onChange={(e) => {
                  setContent(e.target.value);
                  setNotice(null);
                }}
                data-testid="trader-rules-textarea"
                placeholder={"# Мои торговые правила\n- Риск на сделку не более 1%\n- Всегда выставлять стоп-лосс до входа\n- Не торговать в первые 5 минут открытия"}
                className="w-full rounded-lg bg-[var(--bg-canvas)] border border-[var(--border-subtle)] focus:border-[var(--border-strong)] p-3 font-mono text-[11px] text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none leading-relaxed resize-y"
              />
            </div>
          )}

          {checklist.length > 0 && (
            <div className="space-y-1">
              <div className="text-[10.5px] font-medium text-[var(--text-secondary)]">
                Активный чек-лист ({checklist.length})
              </div>
              <ul className="space-y-1 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-subtle)] p-2.5 text-[10.5px] text-[var(--text-primary)]">
                {checklist.map((item, idx) => (
                  <li key={idx} className="flex items-start gap-1.5">
                    <span className="mt-1.5 h-1 w-1 rounded-full bg-[var(--color-accent)] shrink-0" />
                    <span>{item}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>

        <div className="px-4 py-2.5 border-t border-[var(--border-subtle)] flex items-center justify-end gap-2 shrink-0">
          <button
            type="button"
            onClick={onClose}
            className="h-7 px-3 rounded-md bg-white/[0.05] hover:bg-white/[0.09] text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
          >
            Закрыть
          </button>
          <button
            type="button"
            data-testid="trader-rules-save-btn"
            disabled={saving || loading || overLimit}
            onClick={() => void handleSave()}
            className="h-7 px-3 rounded-md bg-[var(--color-accent)] hover:opacity-90 disabled:opacity-40 text-[11px] font-medium text-[var(--text-primary)] inline-flex items-center gap-1.5 cursor-pointer"
          >
            {saving && <Loader2 className="h-3 w-3 animate-spin" strokeWidth={1.5} />}
            <span>Сохранить</span>
          </button>
        </div>
      </div>
    </div>
  );
}
