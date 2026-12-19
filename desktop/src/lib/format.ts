import type { DecimalInput } from "../types/api";

const NBSP = "\u00A0";

interface ParsedDecimal {
  negative: boolean;
  intPart: string;
  fracPart: string;
  isZero: boolean;
}

function normalizeNumericString(value: DecimalInput): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      return null;
    }
    return String(value);
  }
  const trimmed = value.trim();
  if (trimmed === "") {
    return null;
  }
  return trimmed;
}

function parseDecimal(value: DecimalInput): ParsedDecimal | null {
  const raw = normalizeNumericString(value);
  if (raw === null) {
    return null;
  }
  const match = raw.match(/^([+-]?)(\d+)(?:\.(\d+))?$/);
  if (!match) {
    return null;
  }
  const sign = match[1] ?? "";
  const rawInt = (match[2] ?? "0").replace(/^0+(?=\d)/, "");
  const fracPart = match[3] ?? "";
  const isZero = /^0+$/.test(rawInt) && (fracPart === "" || /^0+$/.test(fracPart));
  return {
    negative: sign === "-" && !isZero,
    intPart: rawInt,
    fracPart,
    isZero,
  };
}

function groupThousands(intPart: string): string {
  return intPart.replace(/\B(?=(\d{3})+(?!\d))/g, NBSP);
}

function trimTrailingZeros(fracPart: string, minDecimals: number, maxDecimals: number): string {
  let frac = fracPart.slice(0, maxDecimals);
  while (frac.length > minDecimals && frac.endsWith("0")) {
    frac = frac.slice(0, -1);
  }
  while (frac.length < minDecimals) {
    frac += "0";
  }
  return frac;
}

function formatParsed(
  parsed: ParsedDecimal,
  minDecimals: number,
  maxDecimals: number,
  forcePlus = false,
): string {
  const frac = trimTrailingZeros(parsed.fracPart, minDecimals, maxDecimals);
  const grouped = groupThousands(parsed.intPart);
  const sign = parsed.negative ? "−" : forcePlus && !parsed.isZero ? "+" : "";
  return frac.length > 0 ? `${sign}${grouped},${frac}` : `${sign}${grouped}`;
}

/** Determine sign direction without arithmetic: -1, 0, or 1 (null if missing). */
export function decimalSign(value: DecimalInput): -1 | 0 | 1 | null {
  const parsed = parseDecimal(value);
  if (!parsed) {
    return null;
  }
  if (parsed.isZero) {
    return 0;
  }
  return parsed.negative ? -1 : 1;
}

export function formatPrice(value: DecimalInput, maxDecimals = 4): string {
  const parsed = parseDecimal(value);
  if (!parsed) {
    return "—";
  }
  return formatParsed(parsed, 2, maxDecimals);
}

export function formatRub(value: DecimalInput, decimals = 2): string {
  const parsed = parseDecimal(value);
  if (!parsed) {
    return "—";
  }
  return `${formatParsed(parsed, decimals, decimals)}${NBSP}₽`;
}

export function formatSignedRub(value: DecimalInput): string {
  const parsed = parseDecimal(value);
  if (!parsed) {
    return "—";
  }
  return `${formatParsed(parsed, 2, 2, true)}${NBSP}₽`;
}

export function formatPercent(value: DecimalInput, signed = false, decimals = 2): string {
  const parsed = parseDecimal(value);
  if (!parsed) {
    return "—";
  }
  return `${formatParsed(parsed, decimals, decimals, signed)}%`;
}

export function formatVolume(value: DecimalInput): string {
  const parsed = parseDecimal(value);
  if (!parsed) {
    return "—";
  }
  return formatParsed(parsed, 0, 0);
}

export function formatGb(value: DecimalInput): string {
  const parsed = parseDecimal(value);
  if (!parsed) {
    return "—";
  }
  return `${formatParsed(parsed, 1, 1)}${NBSP}ГБ`;
}

export function formatTimeShort(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return date.toLocaleTimeString("ru-RU", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function formatDateShort(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return date.toLocaleDateString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "2-digit",
  });
}

/**
 * Converts a backend decimal string into a JS number strictly for
 * lightweight-charts canvas rendering or pure visual bar width ratios.
 * Never use the return value for financial calculations.
 */
export function toChartNumber(value: DecimalInput): number | undefined {
  const raw = normalizeNumericString(value);
  if (raw === null) {
    return undefined;
  }
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : undefined;
}
