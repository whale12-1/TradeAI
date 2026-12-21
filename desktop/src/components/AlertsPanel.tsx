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
import { Badge, Button, IconButton, Input, SegmentedControl, Select, type BadgeVariant } from "./ui";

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
  change_pct_above: "Изм. % ≥",
  iv_above: "ATM IV ≥",
  vwap_cross: "Кросс VWAP",
  rvol_above: "RVOL ≥",
};

const STATUS_META_RU: Record<AlertView["status"], { label: string; variant: BadgeVariant }> = {
  ACTIVE: { label: "Активен", variant: "positive" },
  TRIGGERED: { label: "Сработал", variant: "warning" },
  DISABLED: { label: "Выкл.", variant: "neutral" },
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
      className="flex-1 min-h-0 flex flex-col gap-2 px-3 py-2 bg-[#111113] text-[11px] overflow-hidden"
      data-testid="alerts-panel"
    >
      {/* Top toolbar + quick create form */}
      <div className="flex flex-wrap items-center justify-between gap-2 shrink-0">
        <form onSubmit={(e) => void handleCreate(e)} className="flex flex-wrap items-center gap-1.5">
          <Badge variant="neutral" className="font-semibold text-[#FAFAFA]">
            {activeTicker}
          </Badge>
          <Select
            uiSize="sm"
            aria-label="Тип алерта"
            data-testid="alert-rule-type"
            value={ruleType}
            onChange={(e) => setRuleType(e.target.value as AlertRuleType)}
            className="h-6 text-[10.5px]"
          >
            <option value="price_above">Цена ≥</option>
            <option value="price_below">Цена ≤</option>
            <option value="change_pct_above">Изм. % ≥</option>
            <option value="iv_above">ATM IV ≥</option>
            <option value="vwap_cross">Пересечение VWAP</option>
            <option value="rvol_above">RVOL ≥</option>
          </Select>
          {needsThreshold && (
            <Input
              type="text"
              uiSize="sm"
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
              className="w-24 h-6 px-2 text-[10.5px] font-num"
            />
          )}
          <Select
            uiSize="sm"
            aria-label="Режим срабатывания"
            data-testid="alert-mode-select"
            value={mode}
            onChange={(e) => setMode(e.target.value as AlertTriggerMode)}
            className="h-6 text-[10.5px]"
          >
            <option value="one_shot">Разовый</option>
            <option value="repeatable">Повтор</option>
          </Select>
          {mode === "repeatable" && (
            <Input
              type="number"
              uiSize="sm"
              min={1}
              max={86400}
              data-testid="alert-cooldown-input"
              value={cooldownSec}
              onChange={(e) => setCooldownSec(e.target.value)}
              title="Пауза между срабатываниями (сек)"
              className="w-16 h-6 px-1.5 text-[10.5px] font-num"
            />
          )}
          <Input
            type="text"
            uiSize="sm"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Заметка…"
            className="w-28 h-6 px-2 text-[10.5px] hidden lg:inline-block"
          />
          <Button
            type="submit"
            variant="secondary"
            size="xs"
            disabled={submitting}
            data-testid="alert-create-btn"
          >
            <Plus className="h-3 w-3" strokeWidth={1.5} />
            <span>Создать</span>
          </Button>
        </form>

        <div className="flex items-center gap-1.5 shrink-0">
          <SegmentedControl
            size="xs"
            value={subView}
            onChange={setSubView}
            options={[
              {
                value: "rules",
                label: `Правила (${alerts.length})`,
                testId: "alerts-subtab-rules",
              },
              {
                value: "history",
                label: `История (${events.length})`,
                testId: "alerts-subtab-history",
              },
            ]}
          />
          <IconButton
            size="xs"
            active={soundEnabled}
            data-testid="alerts-sound-toggle"
            aria-pressed={soundEnabled}
            onClick={onToggleSound}
            title={soundEnabled ? "Отключить звуковой сигнал" : "Включить звуковой сигнал"}
            aria-label={soundEnabled ? "Отключить звуковой сигнал" : "Включить звуковой сигнал"}
          >
            {soundEnabled ? (
              <Volume2 className="h-3.5 w-3.5" strokeWidth={1.5} />
            ) : (
              <VolumeX className="h-3.5 w-3.5" strokeWidth={1.5} />
            )}
          </IconButton>
        </div>
      </div>

      {error && (
        <div className="text-[10.5px] text-red-300 bg-red-500/10 border border-red-500/20 rounded-md px-2.5 py-1 shrink-0">
          {error}
        </div>
      )}

      {/* Content table */}
      <div className="flex-1 min-h-0 overflow-auto rounded-md border border-white/[0.07] bg-[#09090B]">
        {subView === "rules" ? (
          alerts.length === 0 ? (
            <div className="h-full flex items-center justify-center text-[#71717A] text-[11px] py-4">
              Нет активных алертов. Создайте правило выше для {activeTicker}.
            </div>
          ) : (
            <table className="w-full text-left border-collapse text-[11px]">
              <thead className="sticky top-0 bg-[#111113] text-[#71717A] uppercase text-[9.5px] border-b border-white/[0.07]">
                <tr>
                  <th className="py-1.5 px-2.5 font-medium">Тикер</th>
                  <th className="py-1.5 px-2.5 font-medium">Правило</th>
                  <th className="py-1.5 px-2.5 font-medium text-right">Порог</th>
                  <th className="py-1.5 px-2.5 font-medium">Режим</th>
                  <th className="py-1.5 px-2.5 font-medium">Статус</th>
                  <th className="py-1.5 px-2.5 font-medium text-right">Срабатываний</th>
                  <th className="py-1.5 px-2.5 font-medium text-right">Действия</th>
                </tr>
              </thead>
              <tbody>
                {alerts.map((al) => {
                  const st = STATUS_META_RU[al.status] ?? STATUS_META_RU.DISABLED;
                  return (
                    <tr
                      key={al.id}
                      data-testid={`alert-row-${al.id}`}
                      className="h-8 border-b border-white/[0.05] hover:bg-white/[0.03]"
                    >
                      <td className="px-2.5 font-semibold text-[#FAFAFA]">{al.ticker}</td>
                      <td className="px-2.5 text-[#FAFAFA]">
                        {RULE_LABELS_RU[al.rule_type]}
                        {al.note && (
                          <span className="ml-1.5 text-[#71717A] text-[10px]">· {al.note}</span>
                        )}
                      </td>
                      <td className="px-2.5 text-right font-num text-[#FAFAFA]">
                        {al.threshold ? formatPrice(al.threshold) : "—"}
                      </td>
                      <td className="px-2.5 text-[#A1A1AA]">
                        {al.mode === "repeatable" ? `Повтор (${al.cooldown_sec}с)` : "Разовый"}
                      </td>
                      <td className="px-2.5">
                        <Badge variant={st.variant}>{st.label}</Badge>
                      </td>
                      <td className="px-2.5 text-right font-num text-[#A1A1AA]">
                        {al.trigger_count}
                      </td>
                      <td className="px-2 text-right">
                        <div className="inline-flex items-center gap-0.5">
                          <IconButton
                            size="xs"
                            disabled={busyId === al.id}
                            data-testid={`alert-toggle-${al.id}`}
                            onClick={() => void handleToggleStatus(al)}
                            title={al.status === "ACTIVE" ? "Отключить" : "Включить"}
                            aria-label={al.status === "ACTIVE" ? "Отключить" : "Включить"}
                          >
                            {al.status === "ACTIVE" ? (
                              <Bell className="h-3 w-3 text-emerald-400" strokeWidth={1.5} />
                            ) : (
                              <BellOff className="h-3 w-3" strokeWidth={1.5} />
                            )}
                          </IconButton>
                          <IconButton
                            size="xs"
                            tone="danger"
                            disabled={busyId === al.id}
                            data-testid={`alert-delete-${al.id}`}
                            onClick={() => void handleDelete(al.id)}
                            title="Удалить алерт"
                            aria-label="Удалить алерт"
                          >
                            <Trash2 className="h-3 w-3" strokeWidth={1.5} />
                          </IconButton>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )
        ) : events.length === 0 ? (
          <div className="h-full flex items-center justify-center text-[#71717A] text-[11px] py-4">
            История срабатываний пока пуста.
          </div>
        ) : (
          <table className="w-full text-left border-collapse text-[11px]">
            <thead className="sticky top-0 bg-[#111113] text-[#71717A] uppercase text-[9.5px] border-b border-white/[0.07]">
              <tr>
                <th className="py-1.5 px-2.5 font-medium">Время</th>
                <th className="py-1.5 px-2.5 font-medium">Тикер</th>
                <th className="py-1.5 px-2.5 font-medium">Сообщение</th>
                <th className="py-1.5 px-2.5 font-medium text-right">Значение</th>
              </tr>
            </thead>
            <tbody>
              {events.map((ev) => (
                <tr
                  key={ev.id}
                  data-testid={`alert-event-row-${ev.id}`}
                  className="h-8 border-b border-white/[0.05] hover:bg-white/[0.03]"
                >
                  <td className="px-2.5 font-num text-[#71717A]">
                    {formatTimeShort(ev.triggered_at)}
                  </td>
                  <td className="px-2.5 font-semibold text-[#FAFAFA]">{ev.ticker}</td>
                  <td className="px-2.5 text-[#A1A1AA]">{ev.message}</td>
                  <td className="px-2.5 text-right font-num text-[#F59E0B]">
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
