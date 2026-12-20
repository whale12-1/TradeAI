import { useState, type FormEvent, type JSX } from "react";
import { Bell, BellOff, Plus, Trash2, Volume2, VolumeX } from "lucide-react";
import { createAlert, deleteAlert, updateAlert } from "../lib/api";
import { formatPrice, formatTimeShort } from "../lib/format";
import type {
  AlertEventView,
  AlertRuleType,
  AlertTriggerMode,
  AlertView,
} from "../types/api";

export interface AlertsPanelProps {
  activeTicker: string;
  lastPrice: string | null;
  alerts: AlertView[];
  events: AlertEventView[];
  soundEnabled: boolean;
  onToggleSound: () => void;
  onRefresh: () => Promise<void> | void;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
}

const RULE_LABELS_RU: Record<AlertRuleType, string> = {
  price_above: "Цена ≥",
  price_below: "Цена ≤",
  vwap_cross: "Кросс VWAP",
  rvol_above: "RVOL ≥",
};

const STATUS_META_RU: Record<AlertView["status"], { label: string; cls: string }> = {
  ACTIVE: {
    label: "Активен",
    cls: "border-emerald-500/35 bg-emerald-500/12 text-emerald-300",
  },
  TRIGGERED: {
    label: "Сработал",
    cls: "border-amber-500/35 bg-amber-500/12 text-amber-300",
  },
  DISABLED: {
    label: "Выкл.",
    cls: "border-slate-500/30 bg-slate-500/10 text-[#8b9bb0]",
  },
};

function normalizeDecimalInput(raw: string): string {
  return raw.trim().replace(/\s+/g, "").replace(",", ".");
}

export function AlertsPanel({
  activeTicker,
  lastPrice,
  alerts,
  events,
  soundEnabled,
  onToggleSound,
  onRefresh,
  onJournalEvent,
}: AlertsPanelProps): JSX.Element {
  const [ruleType, setRuleType] = useState<AlertRuleType>("price_above");
  const [thresholdInput, setThresholdInput] = useState<string>("");
  const [mode, setMode] = useState<AlertTriggerMode>("one_shot");
  const [cooldownSec, setCooldownSec] = useState<string>("300");
  const [note, setNote] = useState<string>("");
  const [submitting, setSubmitting] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [subView, setSubView] = useState<"rules" | "history">("rules");

  const needsThreshold = ruleType !== "vwap_cross";

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const normalized = normalizeDecimalInput(thresholdInput);
    if (needsThreshold && !/^\d+(?:\.\d+)?$/.test(normalized)) {
      setError("Укажите корректный положительный порог (например, 305,50).");
      return;
    }
    const cd = Number.parseInt(cooldownSec, 10);
    setSubmitting(true);
    try {
      await createAlert({
        ticker: activeTicker,
        rule_type: ruleType,
        threshold: needsThreshold ? normalized : null,
        mode,
        cooldown_sec: Number.isFinite(cd) && cd >= 1 ? cd : 300,
        note: note.trim() || null,
      });
      setThresholdInput("");
      setNote("");
      onJournalEvent?.("ok", `Создан алерт ${RULE_LABELS_RU[ruleType]} по ${activeTicker}`);
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось создать алерт");
    } finally {
      setSubmitting(false);
    }
  };

  const handleToggleStatus = async (alert: AlertView) => {
    setBusyId(alert.id);
    setError(null);
    try {
      const nextStatus = alert.status === "ACTIVE" ? "DISABLED" : "ACTIVE";
      await updateAlert(alert.id, { status: nextStatus });
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось обновить статус алерта");
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (alertId: string) => {
    setBusyId(alertId);
    setError(null);
    try {
      await deleteAlert(alertId);
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось удалить алерт");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div
      className="flex-1 min-h-0 flex flex-col gap-2 px-3 py-2 text-[11px] overflow-hidden"
      data-testid="alerts-panel"
    >
      {/* Top toolbar + quick create form */}
      <div className="flex flex-wrap items-center justify-between gap-2 shrink-0">
        <form onSubmit={(e) => void handleCreate(e)} className="flex flex-wrap items-center gap-1.5">
          <span className="px-1.5 py-0.5 rounded bg-white/[0.06] text-[#f1f5f9] font-semibold text-[10.5px]">
            {activeTicker}
          </span>
          <select
            aria-label="Тип алерта"
            data-testid="alert-rule-type"
            value={ruleType}
            onChange={(e) => setRuleType(e.target.value as AlertRuleType)}
            className="h-6 px-1.5 rounded bg-[#090c10] border border-[#1e2937] text-[10.5px] text-[#e6edf3] focus:border-teal-500/60 focus:outline-none"
          >
            <option value="price_above">Цена ≥</option>
            <option value="price_below">Цена ≤</option>
            <option value="vwap_cross">Пересечение VWAP</option>
            <option value="rvol_above">RVOL ≥</option>
          </select>
          {needsThreshold && (
            <input
              type="text"
              inputMode="decimal"
              data-testid="alert-threshold-input"
              value={thresholdInput}
              onChange={(e) => setThresholdInput(e.target.value)}
              placeholder={
                ruleType === "rvol_above"
                  ? "1,5"
                  : lastPrice
                    ? formatPrice(lastPrice)
                    : "Порог"
              }
              className="w-24 h-6 px-2 rounded bg-[#090c10] border border-[#1e2937] text-[10.5px] font-num text-[#e6edf3] focus:border-teal-500/60 focus:outline-none"
            />
          )}
          <select
            aria-label="Режим срабатывания"
            data-testid="alert-mode-select"
            value={mode}
            onChange={(e) => setMode(e.target.value as AlertTriggerMode)}
            className="h-6 px-1.5 rounded bg-[#090c10] border border-[#1e2937] text-[10.5px] text-[#e6edf3] focus:border-teal-500/60 focus:outline-none"
          >
            <option value="one_shot">Разовый</option>
            <option value="repeatable">Повтор</option>
          </select>
          {mode === "repeatable" && (
            <input
              type="number"
              min={1}
              max={86400}
              data-testid="alert-cooldown-input"
              value={cooldownSec}
              onChange={(e) => setCooldownSec(e.target.value)}
              title="Пауза между срабатываниями (сек)"
              className="w-16 h-6 px-1.5 rounded bg-[#090c10] border border-[#1e2937] text-[10.5px] font-num text-[#e6edf3]"
            />
          )}
          <input
            type="text"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Заметка…"
            className="w-28 h-6 px-2 rounded bg-[#090c10] border border-[#1e2937] text-[10.5px] text-[#cbd5e1] focus:border-teal-500/60 focus:outline-none hidden lg:inline-block"
          />
          <button
            type="submit"
            disabled={submitting}
            data-testid="alert-create-btn"
            className="h-6 px-2 rounded bg-teal-500/20 hover:bg-teal-500/30 border border-teal-500/45 text-teal-200 text-[10.5px] font-medium inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
          >
            <Plus className="h-3 w-3" />
            <span>Создать</span>
          </button>
        </form>

        <div className="flex items-center gap-1.5 shrink-0">
          <div className="flex items-center rounded-lg bg-white/[0.04] p-0.5 text-[10px]">
            <button
              type="button"
              data-testid="alerts-subtab-rules"
              onClick={() => setSubView("rules")}
              className={`h-5 px-2 rounded cursor-pointer ${
                subView === "rules" ? "bg-white/[0.1] text-[#f1f5f9]" : "text-[#8b9bb0]"
              }`}
            >
              Правила ({alerts.length})
            </button>
            <button
              type="button"
              data-testid="alerts-subtab-history"
              onClick={() => setSubView("history")}
              className={`h-5 px-2 rounded cursor-pointer ${
                subView === "history" ? "bg-white/[0.1] text-[#f1f5f9]" : "text-[#8b9bb0]"
              }`}
            >
              История ({events.length})
            </button>
          </div>
          <button
            type="button"
            data-testid="alerts-sound-toggle"
            aria-pressed={soundEnabled}
            onClick={onToggleSound}
            title={soundEnabled ? "Отключить звуковой сигнал" : "Включить звуковой сигнал"}
            className={`h-6 w-6 rounded border flex items-center justify-center cursor-pointer ${
              soundEnabled
                ? "border-teal-500/40 bg-teal-500/12 text-teal-300"
                : "border-white/[0.08] bg-white/[0.03] text-[#64748b]"
            }`}
          >
            {soundEnabled ? <Volume2 className="h-3.5 w-3.5" /> : <VolumeX className="h-3.5 w-3.5" />}
          </button>
        </div>
      </div>

      {error && (
        <div className="text-[10.5px] text-rose-300 bg-rose-500/10 border border-rose-500/30 rounded px-2 py-1 shrink-0">
          {error}
        </div>
      )}

      {/* Content table */}
      <div className="flex-1 min-h-0 overflow-auto rounded-lg border border-white/[0.05] bg-[#090c10]/60">
        {subView === "rules" ? (
          alerts.length === 0 ? (
            <div className="h-full flex items-center justify-center text-[#5d6d82] text-[11px] py-4">
              Нет активных алертов. Создайте правило выше для {activeTicker}.
            </div>
          ) : (
            <table className="w-full text-left border-collapse text-[10.5px]">
              <thead className="sticky top-0 bg-[#0e131b] text-[#64748b] uppercase text-[9.5px] border-b border-white/[0.05]">
                <tr>
                  <th className="py-1.5 px-2">Тикер</th>
                  <th className="py-1.5 px-2">Правило</th>
                  <th className="py-1.5 px-2 text-right">Порог</th>
                  <th className="py-1.5 px-2">Режим</th>
                  <th className="py-1.5 px-2">Статус</th>
                  <th className="py-1.5 px-2 text-right">Срабатываний</th>
                  <th className="py-1.5 px-2 text-right">Действия</th>
                </tr>
              </thead>
              <tbody>
                {alerts.map((al) => {
                  const st = STATUS_META_RU[al.status] ?? STATUS_META_RU.DISABLED;
                  return (
                    <tr
                      key={al.id}
                      data-testid={`alert-row-${al.id}`}
                      className="border-b border-white/[0.03] hover:bg-white/[0.02]"
                    >
                      <td className="py-1 px-2 font-semibold text-[#f1f5f9]">{al.ticker}</td>
                      <td className="py-1 px-2 text-[#cbd5e1]">
                        {RULE_LABELS_RU[al.rule_type]}
                        {al.note && (
                          <span className="ml-1.5 text-[#64748b] text-[10px]">· {al.note}</span>
                        )}
                      </td>
                      <td className="py-1 px-2 text-right font-num text-[#f1f5f9]">
                        {al.threshold ? formatPrice(al.threshold) : "—"}
                      </td>
                      <td className="py-1 px-2 text-[#8b9bb0]">
                        {al.mode === "repeatable" ? `Повтор (${al.cooldown_sec}с)` : "Разовый"}
                      </td>
                      <td className="py-1 px-2">
                        <span className={`px-1.5 py-px rounded border text-[9.5px] ${st.cls}`}>
                          {st.label}
                        </span>
                      </td>
                      <td className="py-1 px-2 text-right font-num text-[#8b9bb0]">
                        {al.trigger_count}
                      </td>
                      <td className="py-1 px-2 text-right">
                        <div className="inline-flex items-center gap-1">
                          <button
                            type="button"
                            disabled={busyId === al.id}
                            data-testid={`alert-toggle-${al.id}`}
                            onClick={() => void handleToggleStatus(al)}
                            title={al.status === "ACTIVE" ? "Отключить" : "Включить"}
                            className="h-5 w-5 rounded hover:bg-white/[0.08] flex items-center justify-center text-[#8b9bb0] hover:text-teal-300 cursor-pointer disabled:opacity-40"
                          >
                            {al.status === "ACTIVE" ? (
                              <Bell className="h-3 w-3 text-emerald-400" />
                            ) : (
                              <BellOff className="h-3 w-3" />
                            )}
                          </button>
                          <button
                            type="button"
                            disabled={busyId === al.id}
                            data-testid={`alert-delete-${al.id}`}
                            onClick={() => void handleDelete(al.id)}
                            title="Удалить алерт"
                            className="h-5 w-5 rounded hover:bg-rose-500/15 flex items-center justify-center text-[#8b9bb0] hover:text-rose-300 cursor-pointer disabled:opacity-40"
                          >
                            <Trash2 className="h-3 w-3" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )
        ) : events.length === 0 ? (
          <div className="h-full flex items-center justify-center text-[#5d6d82] text-[11px] py-4">
            История срабатываний пока пуста.
          </div>
        ) : (
          <table className="w-full text-left border-collapse text-[10.5px]">
            <thead className="sticky top-0 bg-[#0e131b] text-[#64748b] uppercase text-[9.5px] border-b border-white/[0.05]">
              <tr>
                <th className="py-1.5 px-2">Время</th>
                <th className="py-1.5 px-2">Тикер</th>
                <th className="py-1.5 px-2">Сообщение</th>
                <th className="py-1.5 px-2 text-right">Значение</th>
              </tr>
            </thead>
            <tbody>
              {events.map((ev) => (
                <tr
                  key={ev.id}
                  data-testid={`alert-event-row-${ev.id}`}
                  className="border-b border-white/[0.03]"
                >
                  <td className="py-1 px-2 font-num text-[#64748b]">
                    {formatTimeShort(ev.triggered_at)}
                  </td>
                  <td className="py-1 px-2 font-semibold text-[#f1f5f9]">{ev.ticker}</td>
                  <td className="py-1 px-2 text-[#cbd5e1]">{ev.message}</td>
                  <td className="py-1 px-2 text-right font-num text-amber-300">
                    {formatPrice(ev.trigger_value)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
