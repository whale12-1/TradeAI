import { useCallback, useEffect, useRef, useState } from "react";
import { Play, Plus, Trash2, X } from "lucide-react";
import { deletePlaybook, fetchPlaybooks, upsertPlaybook } from "../../lib/aiWorkspaceApi";
import type { AiPlaybookView } from "../../types/aiWorkspace";

export interface PlaybooksManagerModalProps {
  open: boolean;
  onClose: () => void;
  onRunPlaybook: (slug: string) => void;
  onPlaybooksChanged?: (items: AiPlaybookView[]) => void;
}

export function PlaybooksManagerModal({
  open,
  onClose,
  onRunPlaybook,
  onPlaybooksChanged,
}: PlaybooksManagerModalProps) {
  const [items, setItems] = useState<AiPlaybookView[]>([]);
  const [slug, setSlug] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [promptTemplate, setPromptTemplate] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    abortRef.current?.abort();
    const c = new AbortController();
    abortRef.current = c;
    try {
      const list = await fetchPlaybooks(c.signal);
      if (!c.signal.aborted) {
        setItems(list);
        onPlaybooksChanged?.(list);
      }
    } catch (err) {
      if (!c.signal.aborted) {
        setError(err instanceof Error ? err.message : "Не удалось загрузить плейбуки");
      }
    }
  }, [onPlaybooksChanged]);

  useEffect(() => {
    if (!open) return;
    void load();
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      abortRef.current?.abort();
    };
  }, [open, load, onClose]);

  if (!open) return null;

  const handleSave = async () => {
    if (!slug.trim() || !title.trim() || !promptTemplate.trim()) {
      setError("Заполните slug, название и шаблон запроса.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await upsertPlaybook({
        slug: slug.trim(),
        title: title.trim(),
        description: description.trim(),
        prompt_template: promptTemplate.trim(),
      });
      setSlug("");
      setTitle("");
      setDescription("");
      setPromptTemplate("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка сохранения плейбука");
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (targetSlug: string) => {
    setBusy(true);
    setError(null);
    try {
      await deletePlaybook(targetSlug);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось удалить плейбук");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      data-testid="playbooks-manager-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-xl rounded-xl bg-[var(--bg-surface)] border border-[var(--border-strong)] shadow-2xl overflow-hidden flex flex-col max-h-[82vh]"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 py-3 border-b border-[var(--border-subtle)]">
          <div>
            <h2 className="text-[13px] font-semibold text-[var(--text-primary)]">
              Плейбуки AI (/skills)
            </h2>
            <p className="text-[10.5px] text-[var(--text-muted)]">
              Read-only сценарии с детерминированным запуском и цитированием виджетов
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="h-7 w-7 rounded-md hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] cursor-pointer"
          >
            <X className="h-4 w-4" strokeWidth={1.5} />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {error && (
            <div className="rounded-md bg-[var(--color-down-tint)] text-[var(--color-down)] px-3 py-2 text-[11px]">
              {error}
            </div>
          )}

          <div className="space-y-1.5">
            {items.map((pb) => (
              <div
                key={pb.slug}
                data-testid={`playbook-item-${pb.slug}`}
                className="flex items-center justify-between gap-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-subtle)] px-3 py-2"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[11px] text-[var(--color-accent)]">
                      /{pb.slug}
                    </span>
                    <span className="text-[11.5px] font-medium text-[var(--text-primary)] truncate">
                      {pb.title}
                    </span>
                    {pb.is_builtin && (
                      <span className="px-1.5 py-0.5 rounded text-[9px] bg-white/[0.06] text-[var(--text-muted)]">
                        Встроенный
                      </span>
                    )}
                  </div>
                  {pb.description && (
                    <div className="text-[10.5px] text-[var(--text-secondary)] truncate mt-0.5">
                      {pb.description}
                    </div>
                  )}
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <button
                    type="button"
                    data-testid={`playbook-run-${pb.slug}`}
                    onClick={() => {
                      onRunPlaybook(pb.slug);
                      onClose();
                    }}
                    className="h-7 px-2.5 rounded-md bg-[var(--color-accent-tint)] hover:bg-[var(--color-accent)] text-[var(--color-accent)] hover:text-[var(--text-primary)] text-[10.5px] inline-flex items-center gap-1 cursor-pointer transition-colors"
                  >
                    <Play className="h-3 w-3" strokeWidth={1.5} />
                    <span>Запуск</span>
                  </button>
                  {!pb.is_builtin && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleDelete(pb.slug)}
                      className="h-7 w-7 rounded-md hover:bg-[var(--color-down-tint)] text-[var(--text-muted)] hover:text-[var(--color-down)] flex items-center justify-center cursor-pointer"
                    >
                      <Trash2 className="h-3.5 w-3.5" strokeWidth={1.5} />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>

          <div className="border-t border-[var(--border-subtle)] pt-3 space-y-2">
            <div className="text-[11px] font-medium text-[var(--text-primary)]">
              Новый пользовательский плейбук
            </div>
            <div className="grid grid-cols-2 gap-2">
              <input
                value={slug}
                onChange={(e) => setSlug(e.target.value)}
                placeholder="slug (например, обзор)"
                className="h-8 px-2.5 rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-primary)]"
              />
              <input
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Название"
                className="h-8 px-2.5 rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-primary)]"
              />
            </div>
            <input
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Короткое описание"
              className="w-full h-8 px-2.5 rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-primary)]"
            />
            <textarea
              value={promptTemplate}
              onChange={(e) => setPromptTemplate(e.target.value)}
              rows={2}
              placeholder="Шаблон запроса (например, Отфильтруй скринер rvol >= 1.5)"
              className="w-full px-2.5 py-1.5 rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] text-[11px] text-[var(--text-primary)]"
            />
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleSave()}
              className="h-7 px-3 rounded-md bg-[var(--color-accent)] hover:opacity-90 disabled:opacity-40 text-[var(--text-primary)] text-[11px] font-medium inline-flex items-center gap-1 cursor-pointer"
            >
              <Plus className="h-3.5 w-3.5" strokeWidth={1.5} />
              <span>Сохранить плейбук</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
