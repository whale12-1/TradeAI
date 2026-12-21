import { formatPrice } from "../../lib/format";
import type { AutopilotBasisRadarResponse, AutopilotStatus } from "../../types/api";
import type { OptionIvRadarResponse } from "../../types/options";
import { Badge } from "../ui";

export interface AutopilotBasisStripProps {
  basisRadar: AutopilotBasisRadarResponse | null;
  ivRadar?: OptionIvRadarResponse | null;
  status: AutopilotStatus | null;
}

export function AutopilotBasisStrip({
  basisRadar,
  ivRadar = null,
  status,
}: AutopilotBasisStripProps) {
  return (
    <div
      data-testid="autopilot-basis-radar"
      className="shrink-0 bg-[var(--bg-canvas)] border-b border-[var(--border-subtle)] px-4 py-1 flex flex-wrap items-center justify-between gap-2 text-[10.5px]"
    >
      <div className="flex flex-wrap items-center gap-3 min-w-0">
        <span className="text-[var(--text-muted)] uppercase tracking-wider font-medium whitespace-nowrap">
          Basis Radar
        </span>
        {!basisRadar || basisRadar.pairs.length === 0 ? (
          <span className="text-[var(--text-muted)]">Ожидание котировок…</span>
        ) : (
          basisRadar.pairs.map((pair) => {
            const liveVal = pair.latest_live?.basis_pct ?? null;
            const histVal = pair.historical_1d.last_basis_pct;
            const rawVal = liveVal ?? histVal;
            const numVal = rawVal != null ? Number(rawVal) : null;
            const colorClass =
              numVal == null
                ? "text-[var(--text-muted)]"
                : numVal > 0
                  ? "text-[#22C55E]"
                  : numVal < 0
                    ? "text-[#EF4444]"
                    : "text-[var(--text-secondary)]";
            return (
              <span
                key={`${pair.perp_ticker}/${pair.spot_ticker}`}
                data-testid={`basis-pair-${pair.perp_ticker}`}
                className="inline-flex items-center gap-1 font-num whitespace-nowrap"
                title={
                  pair.historical_1d.avg_30d_basis_pct
                    ? `30д средн.: ${formatPrice(pair.historical_1d.avg_30d_basis_pct)}%`
                    : "Нет 30д истории"
                }
              >
                <span className="text-[var(--text-secondary)]">
                  {pair.perp_ticker}/{pair.spot_ticker}:
                </span>
                <span className={colorClass}>
                  {rawVal != null
                    ? `${numVal != null && numVal > 0 ? "+" : ""}${formatPrice(rawVal)}%`
                    : "—"}
                </span>
              </span>
            );
          })
        )}
      </div>
      <div className="flex items-center gap-3 shrink-0 font-num">
        {status?.forward_test && (
          <span
            data-testid="autopilot-forward-test-badge"
            className="inline-flex items-center gap-1.5 text-[10px] text-[var(--text-secondary)] whitespace-nowrap"
            title={
              status.forward_test.frozen_at
                ? `Заморозка параметров: ${status.forward_test.frozen_at}`
                : "Параметры ещё не заморожены"
            }
          >
            <Badge variant={status.forward_test.ready_for_review ? "positive" : "neutral"}>
              Форвард-тест: {status.forward_test.active_trading_days}/
              {status.forward_test.target_days} дн.
            </Badge>
            <span>
              Fill{" "}
              {status.forward_test.fill_rate_pct != null
                ? `${formatPrice(status.forward_test.fill_rate_pct)}%`
                : "—"}
              {" / "}
              Slip{" "}
              {status.forward_test.avg_slippage_bps != null
                ? `${formatPrice(status.forward_test.avg_slippage_bps)} б.п.`
                : "—"}
            </span>
            {status.forward_test.e2c_filtered_count > 0 && (
              <span className="text-[#F59E0B]">
                E2C: {status.forward_test.e2c_filtered_count}
              </span>
            )}
          </span>
        )}
        <span className="text-[10px] font-num text-[var(--text-muted)] whitespace-nowrap">
          Снимков: {basisRadar?.snapshots_count ?? 0}
        </span>
      </div>
      {ivRadar && ivRadar.underlyings.length > 0 && (
        <div
          data-testid="autopilot-iv-radar"
          className="w-full flex flex-wrap items-center gap-3 pt-1 border-t border-[var(--border-subtle)] text-[10.5px]"
        >
          <span className="text-[var(--text-muted)] uppercase tracking-wider font-medium whitespace-nowrap">
            IV Radar
          </span>
          {ivRadar.underlyings.map((item) => {
            const atm = item.latest?.atm_iv_pct ?? null;
            const regimeVariant =
              item.iv_regime === "PANIC_IV"
                ? "negative"
                : item.iv_regime === "ELEVATED"
                  ? "warning"
                  : item.iv_regime === "LOW_IV"
                    ? "positive"
                    : "neutral";
            return (
              <span
                key={item.underlying}
                data-testid={`iv-radar-${item.underlying}`}
                className="inline-flex items-center gap-1 font-num whitespace-nowrap"
              >
                <span className="text-[var(--text-secondary)]">{item.underlying}:</span>
                <span className="text-[var(--text-primary)]">
                  {atm != null ? `${formatPrice(atm)}%` : "—"}
                </span>
                <Badge variant={regimeVariant}>{item.iv_regime}</Badge>
              </span>
            );
          })}
        </div>
      )}
    </div>
  );
}
