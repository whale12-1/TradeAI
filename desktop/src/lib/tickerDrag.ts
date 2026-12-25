/**
 * Stage 22-2B ticker drag-and-drop payload helpers.
 *
 * Dragging a ticker only switches the displayed instrument on the drop target —
 * it never stages, previews or submits an order.
 */
export const TICKER_DRAG_MIME = "application/x-tradecursor-ticker";

const TICKER_PATTERN = /^[A-Z0-9][A-Z0-9._-]{0,19}$/;

/** Normalize and validate a dragged ticker symbol (uppercase, bounded charset). */
export function normalizeDraggedTicker(raw: string | null | undefined): string | null {
  if (!raw) {
    return null;
  }
  const cleaned = raw.trim().toUpperCase();
  if (!cleaned) {
    return null;
  }
  return TICKER_PATTERN.test(cleaned) ? cleaned : null;
}

function typesOf(transfer: DataTransfer | null | undefined): string[] {
  if (!transfer) {
    return [];
  }
  const types = transfer.types as unknown;
  if (!types) {
    return [];
  }
  if (typeof types === "string") {
    return types.split(/\s+/).filter(Boolean);
  }
  if (typeof (types as { length?: unknown }).length === "number") {
    return Array.from(types as ArrayLike<string>);
  }
  if (typeof (types as { includes?: unknown }).includes === "function") {
    return Array.from(types as string[]);
  }
  return [];
}

/** True when the drag payload carries the TradeCursor ticker MIME type. */
export function isTickerDrag(transfer: DataTransfer | null | undefined): boolean {
  return typesOf(transfer).includes(TICKER_DRAG_MIME);
}

/** Read the dragged ticker from the custom MIME type, falling back to plain text. */
export function readDraggedTicker(transfer: DataTransfer | null | undefined): string | null {
  if (!transfer) {
    return null;
  }
  let raw = "";
  try {
    raw = transfer.getData(TICKER_DRAG_MIME);
  } catch {
    raw = "";
  }
  if (!raw) {
    try {
      raw = transfer.getData("text/plain");
    } catch {
      raw = "";
    }
  }
  return normalizeDraggedTicker(raw);
}

/** Write the normalized ticker into the drag payload (custom MIME + plain text). */
export function setTickerDragData(
  transfer: DataTransfer | null | undefined,
  ticker: string,
): string | null {
  const normalized = normalizeDraggedTicker(ticker);
  if (!transfer || !normalized) {
    return null;
  }
  try {
    transfer.setData(TICKER_DRAG_MIME, normalized);
    transfer.setData("text/plain", normalized);
  } catch {
    // Some environments expose a read-only DataTransfer; ignore safely.
  }
  return normalized;
}
