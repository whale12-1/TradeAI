import type { NotificationSeverity } from "../types/notifications";

export function shouldPlayNotificationSound(settings: { sound_enabled: boolean; quiet_mode: boolean }): boolean {
  return settings.sound_enabled && !settings.quiet_mode;
}

export function playNotificationSound(severity: NotificationSeverity): void {
  if (typeof window === "undefined") return;
  const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AudioCtx) return;
  try {
    const ctx = new AudioCtx();
    if (ctx.state === "suspended") { void ctx.close().catch(() => undefined); return; }
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = severity === "CRITICAL" ? "square" : "sine";
    osc.frequency.setValueAtTime(severity === "INFO" ? 520 : severity === "WARN" ? 680 : 820, ctx.currentTime);
    gain.gain.setValueAtTime(severity === "CRITICAL" ? 0.055 : 0.035, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.16);
    osc.connect(gain); gain.connect(ctx.destination); osc.start(); osc.stop(ctx.currentTime + 0.17);
    osc.onended = () => { void ctx.close().catch(() => undefined); };
  } catch { /* browser/test no-op */ }
}