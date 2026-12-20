import type { LinkGroup } from "../types/api";

const CHANNEL_NAME = "tradecursor-link-sync";
const STORAGE_KEY = "tradecursor_link_sync";
const SENDER_ID = `win-${Math.random().toString(36).slice(2, 10)}`;

interface LinkMessage {
  sender: string;
  group: LinkGroup;
  ticker: string;
  nonce: number;
}

let nonceCounter = 0;
let publishChannel: BroadcastChannel | null = null;

function hasBroadcastChannel(): boolean {
  return typeof BroadcastChannel !== "undefined";
}

function getPublishChannel(): BroadcastChannel | null {
  if (!hasBroadcastChannel()) {
    return null;
  }
  if (publishChannel === null) {
    publishChannel = new BroadcastChannel(CHANNEL_NAME);
  }
  return publishChannel;
}

function isLinkMessage(raw: unknown): raw is LinkMessage {
  if (typeof raw !== "object" || raw === null) {
    return false;
  }
  const rec = raw as Record<string, unknown>;
  return (
    typeof rec.sender === "string" &&
    typeof rec.group === "string" &&
    typeof rec.ticker === "string"
  );
}

/** Broadcast a linked-ticker change to every window in the same color group. */
export function publishLinkedTicker(group: LinkGroup, ticker: string): void {
  if (group === "none" || !ticker.trim()) {
    return;
  }
  nonceCounter += 1;
  const msg: LinkMessage = {
    sender: SENDER_ID,
    group,
    ticker: ticker.trim().toUpperCase(),
    nonce: nonceCounter,
  };
  const channel = getPublishChannel();
  if (channel !== null) {
    channel.postMessage(msg);
    return;
  }
  // Fallback transport: `storage` events fire in *other* same-origin windows.
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...msg, ts: Date.now() }));
  } catch {
    // Storage unavailable (private mode) — linking silently degrades to per-window.
  }
}

/** Subscribe to linked-ticker changes for ``group``; returns an unsubscribe function. */
export function subscribeLinkedTicker(
  group: LinkGroup,
  handler: (ticker: string) => void,
): () => void {
  if (group === "none") {
    return () => undefined;
  }
  const dispatch = (raw: unknown) => {
    if (isLinkMessage(raw) && raw.sender !== SENDER_ID && raw.group === group) {
      handler(raw.ticker);
    }
  };
  if (hasBroadcastChannel()) {
    const channel = new BroadcastChannel(CHANNEL_NAME);
    const onMessage = (ev: MessageEvent) => dispatch(ev.data);
    channel.addEventListener("message", onMessage);
    return () => {
      channel.removeEventListener("message", onMessage);
      channel.close();
    };
  }
  const onStorage = (ev: StorageEvent) => {
    if (ev.key !== STORAGE_KEY || !ev.newValue) {
      return;
    }
    try {
      dispatch(JSON.parse(ev.newValue));
    } catch {
      // Ignore malformed payloads.
    }
  };
  window.addEventListener("storage", onStorage);
  return () => window.removeEventListener("storage", onStorage);
}

/** Test helper: reset cached channel between tests. */
export function __resetLinkSyncForTests(): void {
  publishChannel?.close();
  publishChannel = null;
}

export const LINK_SYNC_SENDER_ID = SENDER_ID;
