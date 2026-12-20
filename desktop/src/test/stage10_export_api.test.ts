import { describe, expect, it } from "vitest";
import { buildScreenerCsvExportPath } from "../lib/api";

describe("Stage 10 — QUIK CSV export path", () => {
  it("builds the export.csv path with the active screener filters", () => {
    expect(buildScreenerCsvExportPath()).toBe("/api/v1/quik/screener/export.csv");

    const path = buildScreenerCsvExportPath({
      asset_class: "stock",
      preset: "rvol_high",
      sort_by: "rvol",
      sort_dir: "desc",
      search: "SBER",
      min_turnover_rub: "1000000",
    });
    expect(path.startsWith("/api/v1/quik/screener/export.csv?")).toBe(true);
    expect(path).toContain("asset_class=stock");
    expect(path).toContain("preset=rvol_high");
    expect(path).toContain("sort_by=rvol");
    expect(path).toContain("sort_dir=desc");
    expect(path).toContain("search=SBER");
    expect(path).toContain("min_turnover_rub=1000000");
  });
});
