import { isTauriRuntime } from "./api";
import { isTimeframe, type LinkGroup, type Timeframe } from "../types/api";
import type { WidgetType } from "./workspaceLayoutApi";

export type DetachKind = "chart" | "dom";

export interface DetachParams {
  kind: DetachKind;
  ticker: string;
  link: LinkGroup;
}

export const DETACHABLE_WIDGET_TYPES: readonly WidgetType[] = [
  "chart",
  "dom_pro",
  "orderbook_tape",
  "watchlist",
  "portfolio",
  "screener",
  "bonds",
  "options",
  "orders_stops",
  "pocket",
  "journal",
  "news",
  "autopilot",
  "copilot",
  "ai_widget",
] as const;

export interface DetachedModuleParams {
  widget: WidgetType;
  instance?: string;
  transfer?: string;
  ticker: string;
  tf?: Timeframe;
  link: LinkGroup;
  aiWidgetId?: string;
}

export interface ModuleWindowSpec {
  title: string;
  width: number;
  height: number;
  supportsTicker: boolean;
  supportsLinkGroup: boolean;
}

export const MODULE_WINDOW_DEFAULTS: Record<WidgetType, ModuleWindowSpec> = {
  chart: { title: "График", width: 860, height: 620, supportsTicker: true, supportsLinkGroup: true },
  dom_pro: { title: "DOM Pro", width: 440, height: 760, supportsTicker: true, supportsLinkGroup: true },
  orderbook_tape: { title: "Стакан + Лента", width: 440, height: 760, supportsTicker: true, supportsLinkGroup: true },
  watchlist: { title: "Котировки", width: 440, height: 760, supportsTicker: false, supportsLinkGroup: true },
  portfolio: { title: "Позиции", width: 440, height: 640, supportsTicker: false, supportsLinkGroup: false },
  screener: { title: "Скринер", width: 980, height: 700, supportsTicker: false, supportsLinkGroup: true },
  bonds: { title: "Облигации", width: 980, height: 700, supportsTicker: false, supportsLinkGroup: false },
  options: { title: "Опционы", width: 980, height: 700, supportsTicker: true, supportsLinkGroup: true },
  orders_stops: { title: "Заявки и стопы", width: 840, height: 560, supportsTicker: true, supportsLinkGroup: true },
  pocket: { title: "Карман", width: 760, height: 560, supportsTicker: false, supportsLinkGroup: false },
  journal: { title: "Журнал", width: 820, height: 620, supportsTicker: false, supportsLinkGroup: false },
  news: { title: "Новости", width: 760, height: 620, supportsTicker: true, supportsLinkGroup: false },
  autopilot: { title: "Автопилот", width: 980, height: 700, supportsTicker: false, supportsLinkGroup: false },
  copilot: { title: "AI Copilot", width: 540, height: 820, supportsTicker: true, supportsLinkGroup: true },
  ai_widget: { title: "AI-виджет", width: 640, height: 520, supportsTicker: false, supportsLinkGroup: false },
};

const LINK_GROUPS: readonly LinkGroup[] = ["none", "blue", "green", "amber", "red"];
const TICKER_RE = /^[A-Z0-9][A-Z0-9_.-]{0,15}$/;
const SAFE_ID_RE = /^[A-Za-z0-9._:-]{1,64}$/;
const FORBIDDEN_PARAM_KEYS = new Set(["token", "x-session-token", "session_token", "api_key", "secret"]);

export function isDetachableWidgetType(value: unknown): value is WidgetType {
  return typeof value === "string" && (DETACHABLE_WIDGET_TYPES as readonly string[]).includes(value);
}

/** Legacy parser for ``?detach=chart&ticker=SBER&link=blue``; kept for backwards compatibility. */
export function parseDetachParams(search: string): DetachParams | null {
  const params = new URLSearchParams(search);
  const kind = params.get("detach");
  if (kind !== "chart" && kind !== "dom") {
    return null;
  }
  const rawTicker = (params.get("ticker") ?? "SBER").trim().toUpperCase();
  const ticker = TICKER_RE.test(rawTicker) ? rawTicker : "SBER";
  const rawLink = params.get("link") ?? "none";
  const link = (LINK_GROUPS as readonly string[]).includes(rawLink)
    ? (rawLink as LinkGroup)
    : "none";
  return { kind, ticker, link };
}

export function buildDetachQuery(params: DetachParams): string {
  const qs = new URLSearchParams({
    detach: params.kind,
    ticker: params.ticker.toUpperCase(),
    link: params.link,
  });
  return `?${qs.toString()}`;
}

/**
 * Universal detached-module query builder (`?detached=1&widget=<WidgetType>&...`).
 * Never includes `X-Session-Token` or any secret in URL query strings.
 */
export function buildDetachedModuleQuery(params: DetachedModuleParams): string {
  const rawTicker = params.ticker.trim().toUpperCase();
  const ticker = TICKER_RE.test(rawTicker) ? rawTicker : "SBER";
  const link: LinkGroup = (LINK_GROUPS as readonly string[]).includes(params.link) ? params.link : "none";
  const qs = new URLSearchParams({
    detached: "1",
    widget: params.widget,
    ticker,
    link,
  });
  if (params.instance && SAFE_ID_RE.test(params.instance)) {
    qs.set("instance", params.instance);
  }
  if (params.transfer && SAFE_ID_RE.test(params.transfer)) qs.set("transfer", params.transfer);
  if (params.tf && isTimeframe(params.tf)) {
    qs.set("tf", params.tf);
  }
  if (params.aiWidgetId && SAFE_ID_RE.test(params.aiWidgetId)) {
    qs.set("aiWidgetId", params.aiWidgetId);
  }
  // Defensive belt-and-suspenders scrub so secrets can never leak into a popup URL.
  for (const key of [...qs.keys()]) {
    if (FORBIDDEN_PARAM_KEYS.has(key.toLowerCase())) {
      qs.delete(key);
    }
  }
  return `?${qs.toString()}`;
}

/**
 * Parse either universal `?detached=1&widget=<WidgetType>&...` or legacy `?detach=chart|dom&...`.
 * Returns `null` for the main window or invalid widget types.
 */
export function parseDetachedModuleParams(search: string): DetachedModuleParams | null {
  const params = new URLSearchParams(search);
  const rawWidget = params.get("widget");
  if (params.get("detached") === "1" && isDetachableWidgetType(rawWidget)) {
    const rawTicker = (params.get("ticker") ?? "SBER").trim().toUpperCase();
    const ticker = TICKER_RE.test(rawTicker) ? rawTicker : "SBER";
    const rawLink = params.get("link") ?? "none";
    const link = (LINK_GROUPS as readonly string[]).includes(rawLink)
      ? (rawLink as LinkGroup)
      : "none";
    const rawTf = params.get("tf");
    const tf = isTimeframe(rawTf) ? rawTf : undefined;
    const rawInst = params.get("instance");
    const instance = rawInst && SAFE_ID_RE.test(rawInst) ? rawInst : undefined;
    const rawTransfer = params.get("transfer");
    const transfer = rawTransfer && SAFE_ID_RE.test(rawTransfer) ? rawTransfer : undefined;
    const rawAiWidgetId = params.get("aiWidgetId");
    const aiWidgetId = rawAiWidgetId && SAFE_ID_RE.test(rawAiWidgetId) ? rawAiWidgetId : undefined;
    return {
      widget: rawWidget,
      ticker,
      link,
      ...(instance ? { instance } : {}),
      ...(transfer ? { transfer } : {}),
      ...(tf ? { tf } : {}),
      ...(aiWidgetId ? { aiWidgetId } : {}),
    };
  }
  const legacy = parseDetachParams(search);
  if (legacy) {
    return {
      widget: legacy.kind === "dom" ? "dom_pro" : "chart",
      ticker: legacy.ticker,
      link: legacy.link,
    };
  }
  return null;
}

export type DetachResult = "tauri" | "browser" | "noop";

async function openPopupWithSpec(
  label: string,
  query: string,
  title: string,
  width: number,
  height: number,
  decorations: boolean,
): Promise<DetachResult> {
  if (isTauriRuntime()) {
    try {
      const [{ WebviewWindow }, { availableMonitors, currentMonitor }] = await Promise.all([
        import("@tauri-apps/api/webviewWindow"),
        import("@tauri-apps/api/window"),
      ]);
      let x: number | undefined;
      let y: number | undefined;
      try {
        const [current, all] = await Promise.all([currentMonitor(), availableMonitors()]);
        const other = all.find(
          (m) => !current || m.position.x !== current.position.x || m.position.y !== current.position.y,
        );
        const target = other ?? current;
        if (target) {
          x = Math.round(target.position.x / target.scaleFactor) + 40;
          y = Math.round(target.position.y / target.scaleFactor) + 40;
        }
      } catch {
        // Monitor APIs unavailable — let the OS place the window.
      }
      const win = new WebviewWindow(label, {
        url: `index.html${query}`,
        title,
        width,
        height,
        x,
        y,
        decorations,
        resizable: true,
        backgroundColor: "#09090B",
        focus: true,
      });
      void win.once("tauri://error", () => undefined);
      return "tauri";
    } catch {
      // fall through to browser fallback
    }
  }
  if (typeof window !== "undefined" && typeof window.open === "function") {
    try {
      const opened = window.open(
        `${window.location.pathname}${query}`,
        label,
        `popup,width=${width},height=${height}`,
      );
      return opened ? "browser" : "noop";
    } catch {
      return "noop";
    }
  }
  return "noop";
}

/** Legacy helper kept for existing tests and TopBar tear-off buttons. */
export async function openDetachedWindow(params: DetachParams): Promise<DetachResult> {
  const query = buildDetachQuery(params);
  const label = `detached-${params.kind}-${Date.now().toString(36)}`;
  const title = params.kind === "chart" ? `График ${params.ticker}` : `Стакан ${params.ticker}`;
  const width = params.kind === "chart" ? 1100 : 520;
  const height = params.kind === "chart" ? 700 : 760;
  return openPopupWithSpec(label, query, title, width, height, false);
}

/** Open any of the 15 allowlisted modules in its own native frameless Tauri/browser window. */
export async function openDetachedModuleWindow(params: DetachedModuleParams): Promise<DetachResult> {
  const spec = MODULE_WINDOW_DEFAULTS[params.widget];
  const query = buildDetachedModuleQuery(params);
  const label = `tc-mod-${params.widget}-${Date.now().toString(36)}`;
  const title = spec.supportsTicker ? `${spec.title} · ${params.ticker.toUpperCase()}` : spec.title;
  return openPopupWithSpec(label, query, title, spec.width, spec.height, false);
}

// Re-dock channel (`BroadcastChannel` + `localStorage` fallback).
const REDOCK_CHANNEL = "tradecursor-window-redock";
const REDOCK_STORAGE = "tradecursor_window_redock";

interface RedockMessage {
  id: string;
  transfer?: string;
  widget: WidgetType;
  ticker: string;
  link: LinkGroup;
  aiWidgetId?: string;
}

const redockListeners = new Set<(msg: RedockMessage) => void>();
const redockSeen = new Set<string>();
let redockChannel: BroadcastChannel | null = null;
let redockInstalled = false;

function isValidRedockMessage(raw: unknown): raw is RedockMessage {
  if (typeof raw !== "object" || raw === null) return false;
  const candidate = raw as Record<string, unknown>;
  return (
    typeof candidate.id === "string" &&
    (candidate.transfer === undefined || typeof candidate.transfer === "string") &&
    isDetachableWidgetType(candidate.widget) &&
    typeof candidate.ticker === "string" &&
    typeof candidate.link === "string" &&
    (LINK_GROUPS as readonly string[]).includes(candidate.link)
  );
}

function deliverRedock(raw: unknown) {
  if (!isValidRedockMessage(raw) || redockSeen.has(raw.id)) return;
  redockSeen.add(raw.id);
  redockListeners.forEach((fn) => fn(raw));
}

function ensureRedockInstalled() {
  if (redockInstalled || typeof window === "undefined") return;
  redockInstalled = true;
  if (typeof BroadcastChannel !== "undefined") {
    redockChannel = new BroadcastChannel(REDOCK_CHANNEL);
    redockChannel.addEventListener("message", (ev) => deliverRedock(ev.data));
  }
  window.addEventListener("storage", (ev) => {
    if (ev.key === REDOCK_STORAGE && ev.newValue) {
      try {
        deliverRedock(JSON.parse(ev.newValue));
      } catch {
        // Ignore malformed cross-window payload.
      }
    }
  });
}

export function publishRedockModule(params: DetachedModuleParams): void {
  ensureRedockInstalled();
  const message: RedockMessage = {
    id: crypto.randomUUID?.() ?? `redock-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    widget: params.widget,
    ticker: params.ticker.toUpperCase(),
    link: params.link,
    ...(params.transfer ? { transfer: params.transfer } : {}),
    ...(params.aiWidgetId ? { aiWidgetId: params.aiWidgetId } : {}),
  };
  deliverRedock(message);
  redockChannel?.postMessage(message);
  try {
    localStorage.setItem(REDOCK_STORAGE, JSON.stringify(message));
  } catch {
    // Storage unavailable in restricted contexts.
  }
}

export function subscribeRedockModule(handler: (msg: Omit<RedockMessage, "id">) => void): () => void {
  ensureRedockInstalled();
  const listener = (msg: RedockMessage) => {
    handler({
      widget: msg.widget,
      ticker: msg.ticker,
      link: msg.link,
      ...(msg.transfer ? { transfer: msg.transfer } : {}),
      ...(msg.aiWidgetId ? { aiWidgetId: msg.aiWidgetId } : {}),
    });
  };
  redockListeners.add(listener);
  return () => {
    redockListeners.delete(listener);
  };
}

export function __resetRedockForTests(): void {
  redockChannel?.close();
  redockChannel = null;
  redockListeners.clear();
  redockSeen.clear();
  redockInstalled = false;
}
