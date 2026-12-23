export const LINK_GROUPS = ["none", "blue", "green", "amber", "red"] as const;
export type LinkGroup = typeof LINK_GROUPS[number];
const CHANNEL = "tradecursor-window-linking"; const STORAGE = "tradecursor_window_linking"; const SENDER = crypto.randomUUID?.() ?? `win-${Date.now()}`;
interface Message { id: string; sender: string; group: Exclude<LinkGroup, "none">; ticker: string }
const listeners = new Set<(message: Message) => void>(); const seen = new Set<string>(); let channel: BroadcastChannel | null = null; let installed = false;
const valid = (raw: unknown): raw is Message => typeof raw === "object" && raw !== null && typeof (raw as Message).id === "string" && typeof (raw as Message).sender === "string" && ["blue", "green", "amber", "red"].includes((raw as Message).group) && typeof (raw as Message).ticker === "string";
const deliver = (raw: unknown) => { if (!valid(raw) || seen.has(raw.id)) return; seen.add(raw.id); listeners.forEach((fn) => fn(raw)); };
function install() { if (installed || typeof window === "undefined") return; installed = true; if (typeof BroadcastChannel !== "undefined") { channel = new BroadcastChannel(CHANNEL); channel.addEventListener("message", (e) => deliver(e.data)); } window.addEventListener("storage", (e) => { if (e.key === STORAGE && e.newValue) try { deliver(JSON.parse(e.newValue)); } catch { /* malformed */ } }); }
export function publishLinkedTicker(group: LinkGroup, ticker: string) { if (group === "none" || !ticker.trim()) return; install(); const message: Message = { id: crypto.randomUUID?.() ?? `${SENDER}-${Date.now()}`, sender: SENDER, group, ticker: ticker.trim().toUpperCase() }; deliver(message); channel?.postMessage(message); try { localStorage.setItem(STORAGE, JSON.stringify(message)); } catch { /* unavailable */ } }
export function subscribeLinkedTicker(group: LinkGroup, handler: (ticker: string) => void): () => void { if (group === "none") return () => undefined; install(); const fn = (message: Message) => { if (message.group === group) handler(message.ticker); }; listeners.add(fn); return () => { listeners.delete(fn); }; }
export function isLinkGroup(value: unknown): value is LinkGroup { return typeof value === "string" && LINK_GROUPS.includes(value as LinkGroup); }
export function __resetWindowLinkingForTests() { channel?.close(); channel = null; listeners.clear(); seen.clear(); installed = false; }
export const __resetLinkSyncForTests = __resetWindowLinkingForTests;
export const LINKING_SENDER_ID = SENDER;