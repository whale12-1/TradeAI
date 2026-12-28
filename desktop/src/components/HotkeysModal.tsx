import { useState, type JSX } from "react";
import { Keyboard, RotateCcw, X } from "lucide-react";
import {
  DEFAULT_HOTKEY_BINDINGS,
  HOTKEY_LABELS_RU,
  formatEventCombo,
  formatHotkeyLabel,
  type HotkeyActionId,
  type HotkeyBindings,
} from "../lib/hotkeys";

export interface HotkeysModalProps {
  open: boolean;
  bindings: HotkeyBindings;
  onSave: (next: HotkeyBindings) => Promise<void> | void;
  onOpenEditor?: () => void;
  onClose: () => void;
}

const ACTION_ORDER: HotkeyActionId[] = [
  "orderTicket",
  "flatten",
  "cancelAll",
  "tf1m",
  "tf5m",
  "tf15m",
  "tf1h",
  "tf1d",
  "focusPanel",
];

export function HotkeysModal({
  open,
  bindings,
  onSave,
  onClose,
  onOpenEditor,
}: HotkeysModalProps): JSX.Element | null {
  const [capturing, setCapturing] = useState<HotkeyActionId | null>(null);
  const [draft, setDraft] = useState<HotkeyBindings>(bindings);

  if (!open) {
    return null;
  }

  const handleKeyCapture = (action: HotkeyActionId, e: React.KeyboardEvent<HTMLButtonElement>) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.key === "Escape") {
      setCapturing(null);
      return;
    }
    const combo = formatEventCombo(e);
    if (!combo) return;
    setDraft((prev) => ({ ...prev, [action]: combo }));
    setCapturing(null);
  };

  return (
    <div
      className="fixed inset-0 z-[90] flex items-center justify-center bg-black/65 backdrop-blur-sm p-4"
      data-testid="hotkeys-modal"
    >
      <div className="w-full max-w-md rounded-2xl bg-[#111113] border border-white/[0.1] shadow-2xl overflow-hidden text-[12px] text-[#FAFAFA]">
        <div className="h-11 px-4 border-b border-white/[0.06] flex items-center justify-between">
          <div className="flex items-center gap-2 font-semibold text-[#FAFAFA]">
            <Keyboard className="h-4 w-4 text-[#FAFAFA]" />
            <span>Горячие клавиши</span>
          </div>
          <button
            type="button"
            data-testid="hotkeys-close-btn"
            onClick={onClose}
            aria-label="Закрыть настройки горячих клавиш"
            className="h-6 w-6 rounded hover:bg-white/[0.08] flex items-center justify-center text-[#A1A1AA] cursor-pointer"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>

        <div className="p-3 space-y-1.5 max-h-[60vh] overflow-y-auto">
          <div className="text-[10.5px] text-[#71717A] pb-1">
            Горячие клавиши автоматически игнорируются внутри полей ввода. Аварийные команды
            (Flatten / Cancel All) требуют подтверждения.
          </div>
          <div className="rounded-lg border border-white/[0.06] bg-[#09090B] p-2 mb-2 space-y-1 text-[10.5px]">
            <div className="text-[9.5px] uppercase tracking-wider text-[#71717A] pb-0.5">
              Навигация терминала
            </div>
            {[
              ["Ctrl + K / Ctrl + P", "Палитра команд и поиск"],
              ["Alt + 1…6", "Переключение рабочих столов"],
              ["Alt + J", "Единый журнал сделок"],
              ["Alt + A", "Создать алерт"],
              ["Alt + I", "Показать / скрыть AI Copilot"],
              ["Shift + Esc", "Снять заявки тикера"],
              ["?", "Справка по горячим клавишам"],
            ].map(([key, label]) => (
              <div key={key} className="flex items-center justify-between">
                <span className="text-[#A1A1AA]">{label}</span>
                <span className="font-mono text-[10px] px-1.5 py-px rounded bg-white/[0.05] text-[#FAFAFA]">
                  {key}
                </span>
              </div>
            ))}
          </div>
          {ACTION_ORDER.map((action) => {
            const isCap = capturing === action;
            return (
              <div
                key={action}
                className="flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg bg-white/[0.02] border border-white/[0.04]"
              >
                <span className="text-[#E4E4E7]">{HOTKEY_LABELS_RU[action]}</span>
                <button
                  type="button"
                  data-testid={`hotkey-bind-${action}`}
                  onClick={() => setCapturing(isCap ? null : action)}
                  onKeyDown={(e) => {
                    if (isCap) {
                      handleKeyCapture(action, e);
                    }
                  }}
                  className={`h-6 px-2.5 rounded border font-mono text-[10.5px] cursor-pointer ${
                    isCap
                      ? "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA] animate-pulse"
                      : "border-white/[0.12] bg-[#09090B] text-[#FAFAFA] hover:border-white/[0.18]"
                  }`}
                >
                  {isCap ? "Нажмите клавишу…" : formatHotkeyLabel(draft[action])}
                </button>
              </div>
            );
          })}
        </div>

        <div className="h-11 px-4 border-t border-white/[0.06] flex items-center justify-between">
          <button
            type="button"
            data-testid="hotkeys-reset-btn"
            onClick={() => setDraft({ ...DEFAULT_HOTKEY_BINDINGS })}
            className="h-7 px-2.5 rounded-lg border border-white/[0.08] bg-white/[0.03] hover:bg-white/[0.07] text-[#A1A1AA] hover:text-[#FAFAFA] text-[11px] inline-flex items-center gap-1 cursor-pointer"
          >
            <RotateCcw className="h-3 w-3" />
            <span>Сбросить</span>
          </button>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="h-7 px-3 rounded-lg border border-white/[0.08] text-[#A1A1AA] hover:text-[#FAFAFA] text-[11px] cursor-pointer"
            >
              Отмена
            </button>
            <button
              type="button"
              data-testid="hotkeys-save-btn"
              onClick={() => {
                void Promise.resolve(onSave(draft)).then(onClose);
              }}
              className="h-7 px-3 rounded-lg bg-white/[0.08] hover:bg-white/[0.08] border border-white/[0.12] text-[#FAFAFA] text-[11px] font-medium cursor-pointer"
            >
              Сохранить
            </button>
          </div>
          {onOpenEditor && <button type="button" data-testid="hotkeys-edit-btn" onClick={onOpenEditor} className="text-[10.5px] text-[#A1A1AA] hover:text-[#FAFAFA]">Открыть редактор и настройки</button>}
        </div>
      </div>
    </div>
  );
}
