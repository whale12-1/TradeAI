import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { FileText, Loader2, Paperclip, Trash2, Upload, X } from "lucide-react";
import {
  deleteResearchDoc,
  fetchResearchDocs,
  MAX_RESEARCH_DOC_BYTES,
  uploadResearchDoc,
} from "../../lib/researchDocsApi";
import type { ResearchDocView } from "../../types/aiWorkspace";

export interface ResearchDocsModalProps {
  open: boolean;
  attachedDocIds: string[];
  onToggleAttachDoc: (doc: ResearchDocView) => void;
  onClose: () => void;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} Б`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1).replace(".", ",")} КБ`;
  return `${(bytes / (1024 * 1024)).toFixed(2).replace(".", ",")} МБ`;
}

export function ResearchDocsModal({
  open,
  attachedDocIds,
  onToggleAttachDoc,
  onClose,
}: ResearchDocsModalProps) {
  const [docs, setDocs] = useState<ResearchDocView[]>([]);
  const [loading, setLoading] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [busyDeleteId, setBusyDeleteId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!open) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    void fetchResearchDocs(controller.signal)
      .then((list) => {
        if (!controller.signal.aborted) setDocs(list);
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Не удалось загрузить документы");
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

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (file.size > MAX_RESEARCH_DOC_BYTES) {
      setError("Файл превышает максимальный размер 25 МиБ.");
      return;
    }
    setUploading(true);
    setError(null);
    try {
      const created = await uploadResearchDoc(file);
      setDocs((prev) => [created, ...prev.filter((d) => d.doc_id !== created.doc_id)]);
      if (!attachedDocIds.includes(created.doc_id)) {
        onToggleAttachDoc(created);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить файл");
    } finally {
      setUploading(false);
    }
  };

  const handleDelete = async (doc: ResearchDocView) => {
    setBusyDeleteId(doc.doc_id);
    setError(null);
    try {
      await deleteResearchDoc(doc.doc_id);
      setDocs((prev) => prev.filter((d) => d.doc_id !== doc.doc_id));
      if (attachedDocIds.includes(doc.doc_id)) {
        onToggleAttachDoc(doc);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось удалить документ");
    } finally {
      setBusyDeleteId(null);
    }
  };

  return (
    <div
      data-testid="research-docs-modal"
      role="dialog"
      aria-modal="true"
      aria-label="Хранилище документов"
      className="fixed inset-0 z-[105] bg-black/65 backdrop-blur-sm flex items-center justify-center p-4"
    >
      <div className="w-[min(680px,95vw)] max-h-[85vh] rounded-xl bg-[var(--bg-surface)] border border-[var(--border-strong)] shadow-2xl flex flex-col overflow-hidden text-[var(--text-primary)]">
        <div className="h-11 px-4 border-b border-[var(--border-subtle)] flex items-center justify-between shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <FileText className="h-4 w-4 text-[var(--color-accent)] shrink-0" strokeWidth={1.5} />
            <span className="text-[13px] font-semibold truncate">
              Документы и PDF (локальный BM25 RAG)
            </span>
          </div>
          <button
            type="button"
            data-testid="research-docs-close-btn"
            aria-label="Закрыть хранилище документов"
            onClick={onClose}
            className="h-7 w-7 rounded-md hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
          >
            <X className="h-4 w-4" strokeWidth={1.5} />
          </button>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-3 text-[11.5px]">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-subtle)] p-3">
            <div className="text-[10.5px] text-[var(--text-secondary)]">
              Поддерживаются <span className="font-mono text-[var(--text-primary)]">.pdf</span>,{" "}
              <span className="font-mono text-[var(--text-primary)]">.md</span>,{" "}
              <span className="font-mono text-[var(--text-primary)]">.txt</span>,{" "}
              <span className="font-mono text-[var(--text-primary)]">.csv</span> (до 25 МиБ).
              Поиск выполняется на CPU без GPU/VRAM.
            </div>
            <label
              data-testid="research-docs-upload-label"
              className="h-7 px-3 rounded-md bg-[var(--color-accent)] hover:opacity-90 text-[11px] font-medium text-[var(--text-primary)] inline-flex items-center gap-1.5 cursor-pointer shrink-0"
            >
              {uploading ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={1.5} />
              ) : (
                <Upload className="h-3.5 w-3.5" strokeWidth={1.5} />
              )}
              <span>{uploading ? "Загрузка…" : "Загрузить"}</span>
              <input
                type="file"
                data-testid="research-docs-file-input"
                accept=".pdf,.md,.txt,.csv"
                onChange={(e) => void handleFileChange(e)}
                disabled={uploading}
                className="sr-only"
              />
            </label>
          </div>

          {error && (
            <div
              data-testid="research-docs-error"
              className="rounded-md bg-[var(--color-down-tint)] text-[var(--color-down)] px-3 py-2 text-[11px]"
            >
              {error}
            </div>
          )}

          {loading ? (
            <div className="flex items-center justify-center gap-2 py-8 text-[var(--text-muted)]">
              <Loader2 className="h-4 w-4 animate-spin" strokeWidth={1.5} />
              <span>Загрузка списка документов…</span>
            </div>
          ) : docs.length === 0 ? (
            <div className="text-center py-8 text-[var(--text-muted)] text-[11px]">
              Документов пока нет. Загрузите отчёт PDF, заметку Markdown или CSV.
            </div>
          ) : (
            <div className="divide-y divide-[var(--border-subtle)] rounded-lg border border-[var(--border-subtle)] overflow-hidden">
              {docs.map((doc) => {
                const attached = attachedDocIds.includes(doc.doc_id);
                return (
                  <div
                    key={doc.doc_id}
                    data-testid={`research-doc-row-${doc.doc_id}`}
                    className="px-3 py-2 flex items-center justify-between gap-2 hover:bg-white/[0.02]"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="font-medium text-[var(--text-primary)] truncate">
                        {doc.filename}
                      </div>
                      <div className="text-[10px] text-[var(--text-muted)] font-num tabular-nums">
                        {formatBytes(doc.size_bytes)} · {doc.page_count} стр. · {doc.chunk_count}{" "}
                        фрагм.
                      </div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        data-testid={`research-doc-attach-${doc.doc_id}`}
                        aria-pressed={attached}
                        onClick={() => onToggleAttachDoc(doc)}
                        className={`h-6 px-2 rounded text-[10px] inline-flex items-center gap-1 cursor-pointer transition-colors ${
                          attached
                            ? "bg-[var(--color-accent-tint)] text-[var(--color-accent)]"
                            : "bg-white/[0.06] hover:bg-white/[0.1] text-[var(--text-primary)]"
                        }`}
                      >
                        <Paperclip className="h-3 w-3" strokeWidth={1.5} />
                        <span>{attached ? "Прикреплён" : "В ИИ"}</span>
                      </button>
                      <button
                        type="button"
                        data-testid={`research-doc-delete-${doc.doc_id}`}
                        disabled={busyDeleteId === doc.doc_id}
                        aria-label={`Удалить ${doc.filename}`}
                        onClick={() => void handleDelete(doc)}
                        className="h-6 w-6 rounded hover:bg-[var(--color-down-tint)] text-[var(--text-muted)] hover:text-[var(--color-down)] flex items-center justify-center cursor-pointer disabled:opacity-40"
                      >
                        <Trash2 className="h-3 w-3" strokeWidth={1.5} />
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
