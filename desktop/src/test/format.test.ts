import { describe, expect, it } from "vitest";
import {
  decimalSign,
  formatGb,
  formatPercent,
  formatPrice,
  formatRub,
  formatSignedRub,
  formatVolume,
  toChartNumber,
} from "../lib/format";

const NBSP = "\u00A0";

describe("formatters (zero financial math, Russian locale)", () => {
  it("renders null/undefined/empty values as em dash", () => {
    expect(formatPrice(null)).toBe("—");
    expect(formatPrice(undefined)).toBe("—");
    expect(formatPrice("")).toBe("—");
    expect(formatRub(null)).toBe("—");
    expect(formatSignedRub(undefined)).toBe("—");
    expect(formatPercent(null)).toBe("—");
    expect(formatVolume(null)).toBe("—");
    expect(formatGb(null)).toBe("—");
    expect(decimalSign(null)).toBeNull();
  });

  it("keeps zero values as zero (never em dash or negative zero)", () => {
    expect(formatPrice(0)).toBe("0,00");
    expect(formatPrice("0")).toBe("0,00");
    expect(formatPrice("-0.00")).toBe("0,00");
    expect(formatRub("0")).toBe(`0,00${NBSP}₽`);
    expect(formatSignedRub("0.00")).toBe(`0,00${NBSP}₽`);
    expect(formatPercent(0)).toBe("0,00%");
    expect(formatPercent("0", true)).toBe("0,00%");
    expect(formatVolume(0)).toBe("0");
    expect(decimalSign("0.00")).toBe(0);
    expect(decimalSign("-0")).toBe(0);
  });

  it("formats Russian decimal comma and NBSP thousands grouping", () => {
    expect(formatPrice("285.40")).toBe("285,40");
    expect(formatPrice("2815.1200")).toBe(`2${NBSP}815,12`);
    expect(formatPrice("0.0525")).toBe("0,0525");
    expect(formatRub("1000000.00")).toBe(`1${NBSP}000${NBSP}000,00${NBSP}₽`);
    expect(formatVolume("12345678")).toBe(`12${NBSP}345${NBSP}678`);
    expect(formatGb(27.8)).toBe(`27,8${NBSP}ГБ`);
  });

  it("formats signed RUB and percents correctly", () => {
    expect(formatSignedRub("1234.5")).toBe(`+1${NBSP}234,50${NBSP}₽`);
    expect(formatSignedRub("-500.25")).toBe(`−500,25${NBSP}₽`);
    expect(formatPercent("1.45", true)).toBe("+1,45%");
    expect(formatPercent("-2.30", true)).toBe("−2,30%");
    expect(formatPercent("0.0070", false, 4)).toBe("0,0070%");
    expect(decimalSign("12.3")).toBe(1);
    expect(decimalSign("-0.01")).toBe(-1);
  });

  it("converts chart numbers safely for canvas rendering only", () => {
    expect(toChartNumber("285.40")).toBe(285.4);
    expect(toChartNumber(null)).toBeUndefined();
    expect(toChartNumber("invalid")).toBeUndefined();
  });
});
