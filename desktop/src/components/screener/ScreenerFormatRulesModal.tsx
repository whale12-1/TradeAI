import { useCallback, useEffect, useRef, useState, type JSX } from "react";
import { Trash2, X } from "lucide-react";
import {
  createScreenerFormatRule,
  deleteScreenerFormatRule,
  fetchScreenerFormatRules,
  updateScreenerFormatRule,
  validateScreenerFilterExpr,
} from "../../lib/screenerApi";
import { SCREENER_TARGET_COLUMNS } from "../../lib/screenerFields";
import type { ScreenerFormatRule, ScreenerTone } from "../../types/market";
import { Button, Input, Select } from "../ui";
import { SCREENER_TONES, SCREENER_TONE_LABELS_RU, isScreenerTone, screenerToneClass } from "./screenerTones";

export interface ScreenerFormatRulesModalProps {
  open: boolean;
  onClose: () => void;
  onChanged?: () => void;
}

function messageOf(err: unknown): string {
  return err instanceof Error ? err.message : "Не удалось выполнить операцию";
}

/**
 * «Правила подсветки» manager: CRUD over `/api/v1/quik/screener/format-rules`.
 * Expressions are validated by the backend; tones are restricted to the five
 * Obsidian semantic tones; rules are listed in ascending `priority` order.
 */
export function ScreenerFormatRulesModal({
  open,
  onClose,
  onChanged,
}: ScreenerFormatRulesModalProps): JSX.Element | null {
  const [rules, setRules] = useState<ScreenerFormatRule[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [targetColumn, setTargetColumn] = useState("*");
  const [expr, setExpr] = useState("");
  const [tone, setTone] = useState<ScreenerTone>("neutral");
  const [priority, setPriority] = useState("100");
  const [enabled, setEnabled] = useState(true);
  const loadAbortRef = useRef<AbortController | null>(null);
  const mutateAbortRef = useRef<AbortController | null>(null);

  const resetForm = useCallback(() => {
    setEditingId(null);
    setName("");
    setTargetColumn("*");
    setExpr("");
    setTone("neutral");
    setPriority("100");
    setEnabled(true);
  }, []);

  const loadRules = useCallback(async () => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;
    setLoading(true);
    try {
      const res = await fetchScreenerFormatRules(controller.signal);
      if (controller.signal.aborted) return;
      setRules(res?.rules ?? []);
      setError(null);
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(messageOf(err));
      }
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open) {
      return;
    }
    resetForm();
    setError(null);
    void loadRules();
  }, [open, loadRules, resetForm]);

  useEffect(() => {
    return () => {
      loadAbortRef.current?.abort();
      mutateAbortRef.current?.abort();
    };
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

  const beginMutation = () => {
    mutateAbortRef.current?.abort();
    const controller = new AbortController();
    mutateAbortRef.current = controller;
    return controller;
  };

  const startEdit = (rule: ScreenerFormatRule) => {
    setEditingId(rule.id);
    setName(rule.name);
    setTargetColumn(rule.target_column || "*");
    setExpr(rule.expr);
    setTone(isScreenerTone(rule.tone) ? rule.tone : "neutral");
    setPriority(String(rule.priority));
    setEnabled(rule.enabled);
    setError(null);
  };

  const handleSubmit = async () => {
    setError(null);
    const cleanName = name.trim();
    const cleanExpr = expr.trim();
    const parsedPriority = Number.parseInt(priority.trim() || "100", 10);
    if (!cleanName) {
      setError("Укажите название правила.");
      return;
    }
    if (!cleanExpr) {
      setError("Формула правила не может быть пустой.");
      return;
    }
    if (!Number.isFinite(parsedPriority) || parsedPriority < 0 || parsedPriority > 1000) {
      setError("Приоритет должен быть целым числом от 0 до 1000.");
      return;
    }
    const controller = beginMutation();
    setBusy(true);
    try {
      const validated = await validateScreenerFilterExpr(cleanExpr, controller.signal);
      if (controller.signal.aborted) return;
      const payload = {
        name: cleanName,
        enabled,
        target_column: targetColumn,
        expr: validated?.expr?.trim() || cleanExpr,
        tone,
        priority: parsedPriority,
      };
      if (editingId) {
        await updateScreenerFormatRule(editingId, payload, controller.signal);
      } else {
        await createScreenerFormatRule(payload, controller.signal);
      }
      if (controller.signal.aborted) return;
      resetForm();
      await loadRules();
      onChanged?.();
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

  const handleToggle = async (rule: ScreenerFormatRule) => {
    setError(null);
    const controller = beginMutation();
    setBusy(true);
    try {
      await updateScreenerFormatRule(
        rule.id,
        {
          name: rule.name,
          enabled: !rule.enabled,
          target_column: rule.target_column,
          expr: rule.expr,
          tone: isScreenerTone(rule.tone) ? rule.tone : "neutral",
          priority: rule.priority,
        },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      await loadRules();
      onChanged?.();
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

  const handleDelete = async (ruleId: string) => {
    setError(null);
    const controller = beginMutation();
    setBusy(true);
    try {
      await deleteScreenerFormatRule(ruleId, controller.signal);
      if (controller.signal.aborted) return;
      if (editingId === ruleId) {
        resetForm();
      }
      await loadRules();
      onChanged?.();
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

  const orderedRules = [...rules].sort(
    (left, right) => left.priority - right.priority || left.id.localeCompare(right.id),
  );

  return (
    <div
      className="fixed inset-0 z-[95] bg-black/65 backdrop-blur-sm grid place-items-center p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Правила подсветки скринера"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        data-testid="screener-rules-modal"
        className="w-[min(820px,96vw)] max-h-[min(660px,88vh)] bg-[#111113] rounded-xl border border-white/[0.1] flex flex-col overflow-hidden text-[#FAFAFA]"
      >
        <header className="h-10 shrink-0 px-4 flex items-center justify-between border-b border-white/[0.07]">
          <strong className="text-[12.5px] font-semibold">Правила подсветки</strong>
          <Button
            variant="ghost"
            size="xs"
            onClick={onClose}
            aria-label="Закрыть правила подсветки"
            data-testid="screener-rules-close-btn"
          >
            <X className="h-3.5 w-3.5" strokeWidth={1.5} />
          </Button>
        </header>

        <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-4 text-[11.5px]">
          {error && (
            <div
              data-testid="screener-rule-error"
              className="px-3 py-2 rounded-md bg-[#EF4444]/10 text-[#FCA5A5] text-[11.5px]"
            >
              {error}
            </div>
          )}

          <section className="space-y-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-[#71717A]">
              {editingId ? "Редактирование правила" : "Новое правило"}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Input
                uiSize="sm"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="Название правила"
                data-testid="screener-rule-name-input"
                aria-label="Название правила подсветки"
                className="w-[175px]"
              />
              <Select
                uiSize="sm"
                value={targetColumn}
                onChange={(event) => setTargetColumn(event.target.value)}
                data-testid="screener-rule-target-select"
                aria-label="Целевая колонка правила"
              >
                {SCREENER_TARGET_COLUMNS.map((column) => (
                  <option key={column} value={column} className="bg-[#18181B] text-[#FAFAFA]">
                    {column === "*" ? "* (вся строка)" : column}
                  </option>
                ))}
              </Select>
              <Select
                uiSize="sm"
                value={tone}
                onChange={(event) => {
                  const next = event.target.value;
                  setTone(isScreenerTone(next) ? next : "neutral");
                }}
                data-testid="screener-rule-tone-select"
                aria-label="Тон подсветки"
              >
                {SCREENER_TONES.map((value) => (
                  <option key={value} value={value} className="bg-[#18181B] text-[#FAFAFA]">
                    {SCREENER_TONE_LABELS_RU[value]}
                  </option>
                ))}
              </Select>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Input
                uiSize="sm"
                value={expr}
                onChange={(event) => setExpr(event.target.value)}
                placeholder="change_pct < -2 OR rvol >= 3"
                data-testid="screener-rule-expr-input"
                aria-label="Формула правила подсветки"
                className="flex-1 min-w-[240px] font-mono"
              />
              <Input
                uiSize="sm"
                type="number"
                min={0}
                max={1000}
                value={priority}
                onChange={(event) => setPriority(event.target.value)}
                data-testid="screener-rule-priority-input"
                aria-label="Приоритет правила"
                className="w-[86px] font-num tabular-nums"
              />
              <label className="flex items-center gap-1.5 text-[11px] text-[#A1A1AA] cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={enabled}
                  onChange={(event) => setEnabled(event.target.checked)}
                  data-testid="screener-rule-enabled-checkbox"
                  className="accent-[#3B82F6] h-3.5 w-3.5 rounded"
                />
                Включено
              </label>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => void handleSubmit()}
                disabled={busy}
                data-testid="screener-rule-save-btn"
              >
                {editingId ? "Сохранить правило" : "Создать правило"}
              </Button>
              {editingId && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={resetForm}
                  data-testid="screener-rule-cancel-btn"
                >
                  Отмена
                </Button>
              )}
            </div>
            <div className="text-[10.5px] text-[#71717A]">
              Меньший приоритет применяется раньше; первое совпавшее правило выигрывает. Формула
              проверяется на backend.
            </div>
          </section>

          <section className="space-y-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-[#71717A]">
              Правила по приоритету · {orderedRules.length}
            </div>
            {loading && orderedRules.length === 0 ? (
              <div className="text-[11px] text-[#71717A]">Загрузка правил…</div>
            ) : orderedRules.length === 0 ? (
              <div className="text-[11px] text-[#71717A]">Правила подсветки ещё не созданы.</div>
            ) : (
              <div className="space-y-1">
                {orderedRules.map((rule) => (
                  <div
                    key={rule.id}
                    data-testid={`screener-rule-row-${rule.id}`}
                    className="flex items-center gap-2 px-2 py-1.5 rounded bg-white/[0.03]"
                  >
                    <span className="w-9 text-[10.5px] font-mono tabular-nums text-[#71717A] shrink-0">
                      {rule.priority}
                    </span>
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] shrink-0 ${screenerToneClass(rule.tone)}`}
                      data-testid={`screener-rule-tone-${rule.id}`}
                    >
                      {isScreenerTone(rule.tone) ? SCREENER_TONE_LABELS_RU[rule.tone] : rule.tone}
                    </span>
                    <span className="text-[11.5px] font-medium text-[#FAFAFA] truncate max-w-[150px]">
                      {rule.name}
                    </span>
                    <span className="text-[10.5px] font-mono text-[#71717A] shrink-0">
                      {rule.target_column}
                    </span>
                    <span className="flex-1 min-w-0 text-[11px] font-mono text-[#A1A1AA] truncate">
                      {rule.expr}
                    </span>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={rule.enabled}
                      aria-label={`Переключить правило ${rule.name}`}
                      data-testid={`screener-rule-toggle-${rule.id}`}
                      onClick={() => void handleToggle(rule)}
                      disabled={busy}
                      className={`h-4 w-7 rounded-full shrink-0 transition-colors cursor-pointer disabled:opacity-50 ${
                        rule.enabled ? "bg-[#3B82F6]/70" : "bg-white/[0.12]"
                      }`}
                    >
                      <span
                        className={`block h-3 w-3 rounded-full bg-[#FAFAFA] transition-transform ${
                          rule.enabled ? "translate-x-3.5" : "translate-x-0.5"
                        }`}
                      />
                    </button>
                    <Button
                      variant="ghost"
                      size="xs"
                      onClick={() => startEdit(rule)}
                      data-testid={`screener-rule-edit-${rule.id}`}
                      aria-label={`Изменить правило ${rule.name}`}
                    >
                      Изменить
                    </Button>
                    <Button
                      variant="danger"
                      size="xs"
                      onClick={() => void handleDelete(rule.id)}
                      disabled={busy}
                      data-testid={`screener-rule-delete-${rule.id}`}
                      aria-label={`Удалить правило ${rule.name}`}
                    >
                      <Trash2 className="h-3 w-3" strokeWidth={1.5} />
                    </Button>
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
