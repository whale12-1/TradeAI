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
  onSave: (next: HotkeyBindings) => void;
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
      <div className="w-full max-w-md rounded-2xl bg-[#0e131b] border border-white/[0.1] shadow-2xl overflow-hidden text-[12px] text-[#e6edf3]">
        <div className="h-11 px-4 border-b border-white/[0.06] flex items-center justify-between">
          <div className="flex items-center gap-2 font-semibold text-[#f1f5f9]">
            <Keyboard className="h-4 w-4 text-teal-400" />
            <span>Горячие клавиши</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть настройки горячих клавиш"
            className="h-6 w-6 rounded hover:bg-white/[0.08] flex items-center justify-center text-[#8b9bb0] cursor-pointer"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>

        <div className="p-3 space-y-1.5 max-h-[60vh] overflow-y-auto">
          <div className="text-[10.5px] text-[#64748b] pb-1">
            Горячие клавиши автоматически игнорируются внутри полей ввода. Аварийные команды
            (Flatten / Cancel All) требуют подтверждения.
          </div>
          {ACTION_ORDER.map((action) => {
            const isCap = capturing === action;
            return (
              <div
                key={action}
                className="flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg bg-white/[0.02] border border-white/[0.04]"
              >
                <span className="text-[#cbd5e1]">{HOTKEY_LABELS_RU[action]}</span>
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
                      ? "border-teal-400 bg-teal-500/20 text-teal-200 animate-pulse"
                      : "border-white/[0.12] bg-[#090c10] text-[#f1f5f9] hover:border-teal-500/40"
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
            className="h-7 px-2.5 rounded-lg border border-white/[0.08] bg-white/[0.03] hover:bg-white/[0.07] text-[#8b9bb0] hover:text-[#f1f5f9] text-[11px] inline-flex items-center gap-1 cursor-pointer"
          >
            <RotateCcw className="h-3 w-3" />
            <span>Сбросить</span>
          </button>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="h-7 px-3 rounded-lg border border-white/[0.08] text-[#8b9bb0] hover:text-[#f1f5f9] text-[11px] cursor-pointer"
            >
              Отмена
            </button>
            <button
              type="button"
              data-testid="hotkeys-save-btn"
              onClick={() => {
                onSave(draft);
                onClose();
              }}
              className="h-7 px-3 rounded-lg bg-teal-500/25 hover:bg-teal-500/35 border border-teal-400/50 text-teal-100 text-[11px] font-medium cursor-pointer"
            >
              Сохранить
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
