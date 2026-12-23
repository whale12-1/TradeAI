import { isTauriRuntime } from "./api";
import type { LinkGroup } from "../types/api";

export type DetachKind = "chart" | "dom";

export interface DetachParams {
  kind: DetachKind;
  ticker: string;
  link: LinkGroup;
}

const LINK_GROUPS: readonly LinkGroup[] = ["none", "blue", "green", "amber", "red"];
const TICKER_RE = /^[A-Z0-9][A-Z0-9_.-]{0,15}$/;

/** Parse ``?detach=chart&ticker=SBER&link=blue``; returns ``null`` for a normal main window. */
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

export type DetachResult = "tauri" | "browser" | "noop";

/**
 * Open a tear-off window. In Tauri it creates a `WebviewWindow` (preferring a second monitor);
 * in a plain browser it falls back to `window.open`; without either it is a safe no-op.
 */
export async function openDetachedWindow(params: DetachParams): Promise<DetachResult> {
  const query = buildDetachQuery(params);
  const label = `detached-${params.kind}-${Date.now().toString(36)}`;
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
        title: params.kind === "chart" ? `График ${params.ticker}` : `Стакан ${params.ticker}`,
        width: params.kind === "chart" ? 1100 : 520,
        height: params.kind === "chart" ? 700 : 760,
        x,
        y,
        backgroundColor: "#09090B",
        focus: true,
      });
      void win.once("tauri://error", () => undefined);
      return "tauri";
    } catch {
      // fall through to the browser fallback
    }
  }
  if (typeof window !== "undefined" && typeof window.open === "function") {
    try {
      const opened = window.open(`${window.location.pathname}${query}`, label, "popup,width=1100,height=700");
      return opened ? "browser" : "noop";
    } catch {
      return "noop";
    }
  }
  return "noop";
}
