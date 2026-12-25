import type { ScreenerTone } from "../../types/market";

/** Exactly the five Obsidian semantic tones returned by the backend format rules. */
export const SCREENER_TONES: readonly ScreenerTone[] = [
  "positive",
  "negative",
  "warning",
  "accent",
  "neutral",
];

export const SCREENER_TONE_LABELS_RU: Record<ScreenerTone, string> = {
  positive: "Позитивный",
  negative: "Негативный",
  warning: "Предупреждение",
  accent: "Акцент",
  neutral: "Нейтральный",
};

/** Restrained Obsidian alpha tints / text tokens only — never raw hex or CSS colors. */
export const SCREENER_TONE_CLASSES: Record<ScreenerTone, string> = {
  positive: "bg-[var(--color-up-tint)] text-emerald-400",
  negative: "bg-[var(--color-down-tint)] text-red-400",
  warning: "bg-[var(--color-warn-tint)] text-amber-400",
  accent: "bg-[var(--color-accent-tint)] text-blue-400",
  neutral: "bg-white/[0.04] text-[#A1A1AA]",
};

export function isScreenerTone(value: unknown): value is ScreenerTone {
  return typeof value === "string" && (SCREENER_TONES as readonly string[]).includes(value);
}

/** Row-level tone: only the restrained Obsidian alpha tint (cell text colors stay intact). */
export const SCREENER_ROW_TONE_CLASSES: Record<ScreenerTone, string> = {
  positive: "bg-[var(--color-up-tint)]",
  negative: "bg-[var(--color-down-tint)]",
  warning: "bg-[var(--color-warn-tint)]",
  accent: "bg-[var(--color-accent-tint)]",
  neutral: "bg-white/[0.04]",
};

/** Map a server tone string (or `null`/unknown) to its tone class; unknown → empty. */
export function screenerToneClass(tone: string | null | undefined): string {
  return isScreenerTone(tone) ? SCREENER_TONE_CLASSES[tone] : "";
}

/** Map a server row tone string (or `null`/unknown) to its row tint class; unknown → empty. */
export function screenerRowToneClass(tone: string | null | undefined): string {
  return isScreenerTone(tone) ? SCREENER_ROW_TONE_CLASSES[tone] : "";
}
