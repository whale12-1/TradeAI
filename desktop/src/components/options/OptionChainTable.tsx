import { useMemo, useState } from "react";
import { formatPrice } from "../../lib/format";
import type {
  OptionChainLegQuote,
  OptionChainRow,
  OptionLeg,
  OptionSide,
  OptionType,
} from "../../types/options";
import { SegmentedControl } from "../ui";

export interface OptionChainTableProps {
  rows: OptionChainRow[];
  expiryDate: string | null;
  pointValue: string;
  loading: boolean;
  onAddLeg: (leg: OptionLeg) => void;
}

type DepthFilter = "5" | "10" | "all";

function fmtNum(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  return formatPrice(value);
}

function fmtBidAsk(leg: OptionChainLegQuote | null): string {
  if (!leg) return "—";
  const b = leg.bid ? formatPrice(leg.bid) : "—";
  const a = leg.ask ? formatPrice(leg.ask) : "—";
  return `${b} / ${a}`;
}

export function OptionChainTable({
  rows,
  expiryDate,
  pointValue,
  loading,
  onAddLeg,
}: OptionChainTableProps) {
  const [depth, setDepth] = useState<DepthFilter>("10");

  const visibleRows = useMemo(() => {
    if (depth === "all" || rows.length === 0) return rows;
    const half = depth === "5" ? 5 : 10;
    const atmIdx = rows.findIndex((r) => r.is_atm);
    const center = atmIdx >= 0 ? atmIdx : Math.floor(rows.length / 2);
    const start = Math.max(0, center - half);
    const end = Math.min(rows.length, center + half + 1);
    return rows.slice(start, end);
  }, [rows, depth]);

  const handleQuickAdd = (
    row: OptionChainRow,
    optionType: OptionType,
    side: OptionSide,
  ) => {
    if (!expiryDate) return;
    const quote = optionType === "CALL" ? row.call : row.put;
    const prem =
      (side === "BUY" ? quote?.ask : quote?.bid) ??
      quote?.last ??
      quote?.mark_price ??
      quote?.theoretical_price ??
      "1";
    onAddLeg({
      option_type: optionType,
      side,
      strike: row.strike,
      expiry_date: expiryDate,
      premium: prem,
      iv_pct: quote?.iv_pct ?? "25.00",
      quantity: 1,
      point_value: pointValue || "1",
      ticker: quote?.ticker ?? null,
    });
  };

  return (
    <div
      data-testid="option-chain-table"
      className="flex flex-col min-h-0 h-full bg-[var(--bg-canvas)]"
    >
      <div className="shrink-0 flex items-center justify-between px-3 py-1.5 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)]">
        <div className="flex items-center gap-2 text-[11px]">
          <span className="font-medium text-[var(--text-primary)]">Доска опционов (ROPD)</span>
          <span className="text-[var(--text-muted)] font-num">
            {visibleRows.length}/{rows.length} стр.
          </span>
        </div>
        <SegmentedControl
          value={depth}
          onChange={(v) => setDepth(v as DepthFilter)}
          options={[
            { value: "5", label: "±5", testId: "chain-depth-5" },
            { value: "10", label: "±10", testId: "chain-depth-10" },
            { value: "all", label: "Все", testId: "chain-depth-all" },
          ]}
        />
      </div>

      <div className="flex-1 min-h-0 overflow-auto">
        {loading ? (
          <div className="p-6 text-center text-xs text-[var(--text-muted)]">
            Загрузка доски опционов MOEX ISS…
          </div>
        ) : visibleRows.length === 0 ? (
          <div className="p-6 text-center text-xs text-[var(--text-muted)]">
            Нет активных страйков для выбранной экспирации.
          </div>
        ) : (
          <table className="w-full border-collapse text-[11px] font-num">
            <thead className="sticky top-0 z-10 bg-[var(--bg-surface)] text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
              <tr className="border-b border-[var(--border-subtle)]">
                <th colSpan={6} className="py-1 px-2 text-center text-[#22C55E] font-medium">
                  CALL
                </th>
                <th className="py-1 px-2 text-center bg-[var(--bg-elevated)] border-x border-[var(--border-subtle)] text-[var(--text-primary)]">
                  Страйк
                </th>
                <th colSpan={6} className="py-1 px-2 text-center text-[#EF4444] font-medium">
                  PUT
                </th>
              </tr>
              <tr className="border-b border-[var(--border-subtle)]">
                <th className="py-1 px-1.5 text-left">+B/+S</th>
                <th className="py-1 px-1.5 text-right">OI</th>
                <th className="py-1 px-1.5 text-right">Bid / Ask</th>
                <th className="py-1 px-1.5 text-right">IV%</th>
                <th className="py-1 px-1.5 text-right">Δ</th>
                <th className="py-1 px-1.5 text-right">Θ</th>
                <th className="py-1 px-2 text-center bg-[var(--bg-elevated)] border-x border-[var(--border-subtle)]">
                  K
                </th>
                <th className="py-1 px-1.5 text-right">Θ</th>
                <th className="py-1 px-1.5 text-right">Δ</th>
                <th className="py-1 px-1.5 text-right">IV%</th>
                <th className="py-1 px-1.5 text-right">Bid / Ask</th>
                <th className="py-1 px-1.5 text-right">OI</th>
                <th className="py-1 px-1.5 text-right">+B/+S</th>
              </tr>
            </thead>
            <tbody>
              {visibleRows.map((row) => (
                <tr
                  key={row.strike}
                  data-testid={`chain-row-${row.strike}`}
                  className={`border-b border-[var(--border-subtle)] hover:bg-white/[0.03] transition-colors ${
                    row.is_atm ? "bg-[#3B82F6]/[0.08]" : ""
                  }`}
                >
                  {/* CALL */}
                  <td className="py-1 px-1.5 whitespace-nowrap">
                    <div className="inline-flex items-center gap-0.5">
                      <button
                        type="button"
                        data-testid={`add-call-buy-${row.strike}`}
                        onClick={() => handleQuickAdd(row, "CALL", "BUY")}
                        className="px-1 py-0.5 rounded text-[10px] text-[#22C55E] hover:bg-[#22C55E]/15 transition-colors"
                        title="Купить Call"
                      >
                        +B
                      </button>
                      <button
                        type="button"
                        data-testid={`add-call-sell-${row.strike}`}
                        onClick={() => handleQuickAdd(row, "CALL", "SELL")}
                        className="px-1 py-0.5 rounded text-[10px] text-[#EF4444] hover:bg-[#EF4444]/15 transition-colors"
                        title="Продать Call"
                      >
                        +S
                      </button>
                    </div>
                  </td>
                  <td className="py-1 px-1.5 text-right text-[var(--text-muted)]">
                    {row.call?.oi ?? 0}
                  </td>
                  <td className="py-1 px-1.5 text-right text-[var(--text-secondary)] whitespace-nowrap">
                    {fmtBidAsk(row.call)}
                  </td>
                  <td className="py-1 px-1.5 text-right text-[var(--text-primary)]">
                    {fmtNum(row.call?.iv_pct)}
                  </td>
                  <td className="py-1 px-1.5 text-right text-[var(--text-secondary)]">
                    {fmtNum(row.call?.delta)}
                  </td>
                  <td className="py-1 px-1.5 text-right text-[var(--text-muted)]">
                    {fmtNum(row.call?.theta)}
                  </td>

                  {/* STRIKE */}
                  <td
                    className={`py-1 px-2 text-center font-medium border-x border-[var(--border-subtle)] whitespace-nowrap ${
                      row.is_atm
                        ? "bg-[#3B82F6]/20 text-[var(--text-primary)]"
                        : "bg-[var(--bg-elevated)] text-[var(--text-primary)]"
                    }`}
                  >
                    {formatPrice(row.strike)}
                  </td>

                  {/* PUT */}
                  <td className="py-1 px-1.5 text-right text-[var(--text-muted)]">
                    {fmtNum(row.put?.theta)}
                  </td>
                  <td className="py-1 px-1.5 text-right text-[var(--text-secondary)]">
                    {fmtNum(row.put?.delta)}
                  </td>
                  <td className="py-1 px-1.5 text-right text-[var(--text-primary)]">
                    {fmtNum(row.put?.iv_pct)}
                  </td>
                  <td className="py-1 px-1.5 text-right text-[var(--text-secondary)] whitespace-nowrap">
                    {fmtBidAsk(row.put)}
                  </td>
                  <td className="py-1 px-1.5 text-right text-[var(--text-muted)]">
                    {row.put?.oi ?? 0}
                  </td>
                  <td className="py-1 px-1.5 text-right whitespace-nowrap">
                    <div className="inline-flex items-center gap-0.5">
                      <button
                        type="button"
                        data-testid={`add-put-buy-${row.strike}`}
                        onClick={() => handleQuickAdd(row, "PUT", "BUY")}
                        className="px-1 py-0.5 rounded text-[10px] text-[#22C55E] hover:bg-[#22C55E]/15 transition-colors"
                        title="Купить Put"
                      >
                        +B
                      </button>
                      <button
                        type="button"
                        data-testid={`add-put-sell-${row.strike}`}
                        onClick={() => handleQuickAdd(row, "PUT", "SELL")}
                        className="px-1 py-0.5 rounded text-[10px] text-[#EF4444] hover:bg-[#EF4444]/15 transition-colors"
                        title="Продать Put"
                      >
                        +S
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
