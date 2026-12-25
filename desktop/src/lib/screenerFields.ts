/**
 * Backend screener formula allowlist mirror (Stage 22-2A `domain/screener_formula.py`).
 *
 * These names are rendered as a read-only cheat-sheet for the formula bar and the
 * format-rule target selector. No formula parsing or evaluation happens here.
 */
export const SCREENER_NUMERIC_FIELDS: readonly string[] = [
  "last_price",
  "change_pct",
  "turnover_rub",
  "volume",
  "spread_bps",
  "rvol",
  "vwap_dist_pct",
  "ytm_pct",
  "price_limit_up",
  "price_limit_down",
  "open_interest",
  "open_interest_delta",
  "dlong",
  "dshort",
];

export const SCREENER_STRING_FIELDS: readonly string[] = [
  "ticker",
  "name",
  "asset_class",
  "board",
  "regime",
  "orb_signal",
  "trading_status",
];

export const SCREENER_FIELD_ALIASES: ReadonlyArray<{ alias: string; canonical: string }> = [
  { alias: "price", canonical: "last_price" },
  { alias: "delta_open_interest", canonical: "open_interest_delta" },
];

/** `*` targets the whole row; every other value must be an allowlisted field name. */
export const SCREENER_TARGET_COLUMNS: readonly string[] = [
  "*",
  ...SCREENER_NUMERIC_FIELDS,
  ...SCREENER_STRING_FIELDS,
];
