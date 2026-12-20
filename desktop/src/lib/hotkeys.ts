export type HotkeyActionId =
  | "orderTicket"
  | "flatten"
  | "cancelAll"
  | "tf1m"
  | "tf5m"
  | "tf15m"
  | "tf1h"
  | "tf1d"
  | "focusPanel";

export type HotkeyBindings = Record<HotkeyActionId, string>;

export const HOTKEY_LABELS_RU: Record<HotkeyActionId, string> = {
  orderTicket: "Открыть OrderTicket",
  flatten: "Экстренно закрыть (Flatten)",
  cancelAll: "Отменить все заявки (Cancel All)",
  tf1m: "Таймфрейм 1m",
  tf5m: "Таймфрейм 5m",
  tf15m: "Таймфрейм 15m",
  tf1h: "Таймфрейм 1H",
  tf1d: "Таймфрейм 1D",
  focusPanel: "Фокус нижней панели",
};

export const DEFAULT_HOTKEY_BINDINGS: HotkeyBindings = {
  orderTicket: "KeyO",
  flatten: "Shift+KeyF",
  cancelAll: "Shift+KeyX",
  tf1m: "Digit1",
  tf5m: "Digit2",
  tf15m: "Digit3",
  tf1h: "Digit4",
  tf1d: "Digit5",
  focusPanel: "KeyG",
};

const STORAGE_KEY = "tradecursor_hotkeys_v1";

export function loadHotkeyBindings(): HotkeyBindings {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) {
      return { ...DEFAULT_HOTKEY_BINDINGS };
    }
    const parsed = JSON.parse(raw) as Partial<HotkeyBindings>;
    return { ...DEFAULT_HOTKEY_BINDINGS, ...parsed };
  } catch {
    return { ...DEFAULT_HOTKEY_BINDINGS };
  }
}

export function saveHotkeyBindings(bindings: HotkeyBindings): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(bindings));
  } catch {
    // Ignore storage errors
  }
}

export function isEditableTarget(target: EventTarget | null): boolean {
  if (!target || typeof target !== "object") {
    return false;
  }
  const el = target as HTMLElement;
  const tag = (el.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
    return true;
  }
  if (el.isContentEditable) {
    return true;
  }
  if (typeof el.getAttribute === "function" && el.getAttribute("contenteditable") === "true") {
    return true;
  }
  return false;
}

export function formatEventCombo(e: Pick<KeyboardEvent, "ctrlKey" | "altKey" | "shiftKey" | "metaKey" | "code">): string {
  const parts: string[] = [];
  if (e.ctrlKey || e.metaKey) parts.push("Ctrl");
  if (e.altKey) parts.push("Alt");
  if (e.shiftKey) parts.push("Shift");
  if (e.code && !["ShiftLeft", "ShiftRight", "ControlLeft", "ControlRight", "AltLeft", "AltRight", "MetaLeft", "MetaRight"].includes(e.code)) {
    parts.push(e.code);
  }
  return parts.join("+");
}

export function formatHotkeyLabel(combo: string): string {
  return combo
    .replace(/Key([A-Z])/g, "$1")
    .replace(/Digit(\d)/g, "$1")
    .replace(/\+/g, " + ");
}
