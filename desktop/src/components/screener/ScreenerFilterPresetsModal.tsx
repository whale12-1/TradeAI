import { useCallback, useEffect, useRef, useState, type JSX } from "react";
import { Pencil, Trash2, X } from "lucide-react";
import {
  createScreenerFilterPreset,
  deleteScreenerFilterPreset,
  updateScreenerFilterPreset,
  validateScreenerFilterExpr,
} from "../../lib/screenerApi";
import {
  SCREENER_FIELD_ALIASES,
  SCREENER_NUMERIC_FIELDS,
  SCREENER_STRING_FIELDS,
} from "../../lib/screenerFields";
import type { ScreenerFilterPreset } from "../../types/market";
import { Button, Input } from "../ui";

export interface ScreenerFilterPresetsModalProps {
  open: boolean;
  presets: ScreenerFilterPreset[];
  initialExpr: string;
  onChanged: () => Promise<void> | void;
  onClose: () => void;
}

function messageOf(err: unknown): string {
  return err instanceof Error ? err.message : "Не удалось выполнить операцию";
}

/**
 * Managing surface for saved screener formula filter presets: rename, edit,
 * delete, create from the current formula and a clickable allowlisted field
 * cheat-sheet. All validation happens on the backend (`/filters/validate`).
 */
export function ScreenerFilterPresetsModal({
  open,
  presets,
  initialExpr,
  onChanged,
  onClose,
}: ScreenerFilterPresetsModalProps): JSX.Element | null {
  const [name, setName] = useState("");
  const [expr, setExpr] = useState(initialExpr);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editExpr, setEditExpr] = useState("");
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!open) {
      return;
    }
    setExpr(initialExpr);
    setName("");
    setError(null);
    setEditingId(null);
  }, [open, initialExpr]);

  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const beginRequest = useCallback(() => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    return controller;
  }, []);

  const insertField = (field: string) => {
    setExpr((prev) => {
      const trimmed = prev.trimEnd();
      return trimmed ? `${trimmed} ${field}` : field;
    });
  };

  const handleCreate = async () => {
    setError(null);
    const cleanName = name.trim();
    const cleanExpr = expr.trim();
    if (!cleanName) {
      setError("Укажите название пресета.");
      return;
    }
    if (!cleanExpr) {
      setError("Формула фильтра не может быть пустой.");
      return;
    }
    const controller = beginRequest();
    setBusy(true);
    try {
      const validated = await validateScreenerFilterExpr(cleanExpr, controller.signal);
      if (controller.signal.aborted) return;
      await createScreenerFilterPreset(
        { name: cleanName, expr: validated?.expr?.trim() || cleanExpr },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setName("");
      setExpr("");
      await onChanged();
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(messageOf(err));
      }
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
      }
    }
  };

  const handleUpdate = async (presetId: string) => {
    setError(null);
    const cleanName = editName.trim();
    const cleanExpr = editExpr.trim();
    if (!cleanName) {
      setError("Укажите название пресета.");
      return;
    }
    if (!cleanExpr) {
      setError("Формула фильтра не может быть пустой.");
      return;
    }
    const controller = beginRequest();
    setBusy(true);
    try {
      const validated = await validateScreenerFilterExpr(cleanExpr, controller.signal);
      if (controller.signal.aborted) return;
      await updateScreenerFilterPreset(
        presetId,
        { name: cleanName, expr: validated?.expr?.trim() || cleanExpr },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setEditingId(null);
      await onChanged();
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(messageOf(err));
      }
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
      }
    }
  };

  const handleDelete = async (presetId: string) => {
    setError(null);
    const controller = beginRequest();
    setBusy(true);
    try {
      await deleteScreenerFilterPreset(presetId, controller.signal);
      if (controller.signal.aborted) return;
      if (editingId === presetId) {
        setEditingId(null);
      }
      await onChanged();
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(messageOf(err));
      }
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
      }
    }
  };

  if (!open) {
    return null;
  }

  return (
    <div
      className="fixed inset-0 z-[95] bg-black/65 backdrop-blur-sm grid place-items-center p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Пресеты фильтров скринера"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        data-testid="screener-presets-modal"
        className="w-[min(780px,96vw)] max-h-[min(640px,88vh)] bg-[#111113] rounded-xl border border-white/[0.1] flex flex-col overflow-hidden text-[#FAFAFA]"
      >
        <header className="h-10 shrink-0 px-4 flex items-center justify-between border-b border-white/[0.07]">
          <strong className="text-[12.5px] font-semibold">Пресеты фильтров скринера</strong>
          <Button
            variant="ghost"
            size="xs"
            onClick={onClose}
            aria-label="Закрыть пресеты фильтров"
            data-testid="screener-presets-close-btn"
          >
            <X className="h-3.5 w-3.5" strokeWidth={1.5} />
          </Button>
        </header>

        <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-4 text-[11.5px]">
          {error && (
            <div
              data-testid="screener-preset-error"
              className="px-3 py-2 rounded-md bg-[#EF4444]/10 text-[#FCA5A5] text-[11.5px]"
            >
              {error}
            </div>
          )}

          <section className="space-y-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-[#71717A]">
              Новый пресет
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Input
                uiSize="sm"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="Название пресета"
                data-testid="screener-preset-name-input"
                aria-label="Название пресета"
                className="w-[190px]"
              />
              <Input
                uiSize="sm"
                value={expr}
                onChange={(event) => setExpr(event.target.value)}
                placeholder="change_pct > 2 AND turnover_rub >= 500000000"
                data-testid="screener-preset-expr-input"
                aria-label="Формула пресета"
                className="flex-1 min-w-[240px] font-mono"
              />
              <Button
                variant="secondary"
                size="sm"
                onClick={() => void handleCreate()}
                disabled={busy}
                data-testid="screener-preset-create-btn"
              >
                Сохранить пресет
              </Button>
            </div>
          </section>

          <section className="space-y-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-[#71717A]">
              Сохранённые пресеты · {presets.length}
            </div>
            {presets.length === 0 ? (
              <div className="text-[11px] text-[#71717A]">Пресеты ещё не сохранены.</div>
            ) : (
              <div className="space-y-1">
                {presets.map((preset) => (
                  <div
                    key={preset.id}
                    data-testid={`screener-preset-row-${preset.id}`}
                    className="flex items-center gap-2 px-2 py-1.5 rounded bg-white/[0.03]"
                  >
                    {editingId === preset.id ? (
                      <>
                        <Input
                          uiSize="sm"
                          value={editName}
                          onChange={(event) => setEditName(event.target.value)}
                          data-testid={`screener-preset-edit-name-${preset.id}`}
                          aria-label={`Новое название пресета ${preset.name}`}
                          className="w-[170px]"
                        />
                        <Input
                          uiSize="sm"
                          value={editExpr}
                          onChange={(event) => setEditExpr(event.target.value)}
                          data-testid={`screener-preset-edit-expr-${preset.id}`}
                          aria-label={`Новая формула пресета ${preset.name}`}
                          className="flex-1 min-w-[200px] font-mono"
                        />
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => void handleUpdate(preset.id)}
                          disabled={busy}
                          data-testid={`screener-preset-save-${preset.id}`}
                        >
                          Сохранить
                        </Button>
                        <Button
                          variant="ghost"
                          size="xs"
                          onClick={() => setEditingId(null)}
                          data-testid={`screener-preset-cancel-${preset.id}`}
                        >
                          Отмена
                        </Button>
                      </>
                    ) : (
                      <>
                        <span className="text-[11.5px] font-medium text-[#FAFAFA] truncate max-w-[170px]">
                          {preset.name}
                        </span>
                        <span className="flex-1 min-w-0 text-[11px] font-mono text-[#A1A1AA] truncate">
                          {preset.expr}
                        </span>
                        <Button
                          variant="ghost"
                          size="xs"
                          onClick={() => {
                            setEditingId(preset.id);
                            setEditName(preset.name);
                            setEditExpr(preset.expr);
                          }}
                          aria-label={`Изменить пресет ${preset.name}`}
                          data-testid={`screener-preset-edit-${preset.id}`}
                        >
                          <Pencil className="h-3 w-3" strokeWidth={1.5} />
                        </Button>
                        <Button
                          variant="danger"
                          size="xs"
                          onClick={() => void handleDelete(preset.id)}
                          disabled={busy}
                          aria-label={`Удалить пресет ${preset.name}`}
                          data-testid={`screener-preset-delete-${preset.id}`}
                        >
                          <Trash2 className="h-3 w-3" strokeWidth={1.5} />
                        </Button>
                      </>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="space-y-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-[#71717A]">
              Разрешённые поля формулы (нажмите, чтобы добавить)
            </div>
            <div className="flex flex-wrap gap-1">
              {[...SCREENER_NUMERIC_FIELDS, ...SCREENER_STRING_FIELDS].map((field) => (
                <button
                  key={field}
                  type="button"
                  onClick={() => insertField(field)}
                  data-testid={`screener-field-chip-${field}`}
                  className="h-5 px-1.5 rounded bg-white/[0.05] hover:bg-white/[0.1] text-[10.5px] font-mono text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer"
                >
                  {field}
                </button>
              ))}
            </div>
            <div className="text-[10.5px] text-[#71717A]">
              Псевдонимы:{" "}
              {SCREENER_FIELD_ALIASES.map((item) => `${item.alias} → ${item.canonical}`).join(", ")} ·
              операторы: + − * / , сравнения == != &lt; &lt;= &gt; &gt;=, логика AND / OR / NOT, скобки.
              Вычисление формулы выполняет только backend.
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
