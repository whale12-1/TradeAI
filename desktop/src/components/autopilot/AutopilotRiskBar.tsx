import { Rocket } from "lucide-react";
import { formatPrice } from "../../lib/format";
import type { AutopilotStatus } from "../../types/api";
import { Button } from "../ui";

export interface AutopilotRiskBarProps {
  status: AutopilotStatus | null;
  busy: boolean;
  isLiveBlocked: boolean;
  isReadOnlyBlocked?: boolean;
  onSetVolTarget: (value: string) => void;
  onSetAllocationMode: (mode: "equal" | "risk_parity") => void;
  onToggleCashOverlay: () => void;
  onDeployEquitiesPreset: () => void;
  onDeployPairsPreset: () => void;
  onDeployCommoditiesPreset: () => void;
  onDeployPortableAlphaPreset: () => void;
  onDeployGlobalMacroPreset?: () => void;
  onDeployTacticalPreset?: () => void;
  onDeployStructuralPreset?: () => void;
}

export function AutopilotRiskBar({
  status,
  busy,
  isLiveBlocked,
  isReadOnlyBlocked = false,
  onSetVolTarget,
  onSetAllocationMode,
  onToggleCashOverlay,
  onDeployEquitiesPreset,
  onDeployPairsPreset,
  onDeployCommoditiesPreset,
  onDeployPortableAlphaPreset,
  onDeployGlobalMacroPreset,
  onDeployTacticalPreset,
  onDeployStructuralPreset,
}: AutopilotRiskBarProps) {
  return (
    <div
      data-testid="autopilot-portfolio-risk-bar"
      className="shrink-0 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] px-4 py-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px]"
    >
      <div className="flex flex-wrap items-center gap-2 min-w-0">
        <span className="text-[var(--text-muted)] whitespace-nowrap">Vol-Target:</span>
        <div className="inline-flex items-center rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-0.5">
          {(
            [
              { value: "0", label: "Выкл" },
              { value: "10", label: "10%" },
              { value: "12", label: "12%" },
              { value: "15", label: "15%" },
            ] as const
          ).map((opt) => {
            const pr = status?.portfolio_risk;
            const activeVal = pr?.vol_target_enabled
              ? String(Math.round(Number(pr.target_annual_vol_pct)))
              : "0";
            const isSelected = activeVal === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                data-testid={`vol-target-btn-${opt.value}`}
                disabled={busy}
                onClick={() => onSetVolTarget(opt.value)}
                className={`px-2 py-0.5 rounded text-[10.5px] font-medium font-num transition-colors ${
                  isSelected
                    ? "bg-[#3B82F6]/20 text-[#93C5FD]"
                    : "text-[var(--text-secondary)] hover:bg-white/[0.06]"
                }`}
              >
                {opt.label}
              </button>
            );
          })}
        </div>

        <span
          data-testid="vol-target-scale-badge"
          className="text-[var(--text-secondary)] font-num whitespace-nowrap"
        >
          Scale:{" "}
          <strong className="text-[var(--text-primary)]">
            {status?.portfolio_risk?.current_vol_scale
              ? `${formatPrice(status.portfolio_risk.current_vol_scale)}×`
              : "1,00×"}
          </strong>
        </span>

        <span className="text-[var(--text-secondary)] font-num whitespace-nowrap">
          Heat:{" "}
          <strong className="text-[var(--text-primary)]">
            {status?.portfolio_risk
              ? `${formatPrice(status.portfolio_risk.current_heat_pct)}% / ${formatPrice(status.portfolio_risk.max_portfolio_heat_pct)}%`
              : "—"}
          </strong>
        </span>

        <span className="text-[var(--text-muted)] whitespace-nowrap">Аллокация:</span>
        <div
          data-testid="allocation-mode-toggle"
          className="inline-flex items-center rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] p-0.5"
        >
          {(
            [
              { value: "equal", label: "Равные" },
              { value: "risk_parity", label: "Risk Parity" },
            ] as const
          ).map((opt) => {
            const activeMode = status?.portfolio_risk?.allocation_mode ?? "equal";
            const isSelected = activeMode === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                data-testid={`allocation-mode-btn-${opt.value}`}
                disabled={busy}
                onClick={() => onSetAllocationMode(opt.value)}
                className={`px-2 py-0.5 rounded text-[10.5px] font-medium transition-colors whitespace-nowrap ${
                  isSelected
                    ? "bg-[#3B82F6]/20 text-[#93C5FD]"
                    : "text-[var(--text-secondary)] hover:bg-white/[0.06]"
                }`}
              >
                {opt.label}
              </button>
            );
          })}
        </div>

        <button
          type="button"
          data-testid="cash-overlay-toggle-btn"
          disabled={busy || isLiveBlocked}
          onClick={onToggleCashOverlay}
          title={
            isLiveBlocked
              ? "Заблокировано в tinvest_live"
              : "Парковать до 80% свободного кэша в LQDT (20% буфер под ГО)"
          }
          className={`px-2 py-0.5 rounded-md border text-[10.5px] font-medium transition-colors whitespace-nowrap ${
            status?.portfolio_risk?.cash_overlay_enabled
              ? "border-[#22C55E]/40 bg-[#22C55E]/12 text-[#86EFAC]"
              : "border-[var(--border-subtle)] bg-transparent text-[var(--text-secondary)] hover:bg-white/[0.06]"
          } disabled:opacity-50`}
        >
          Cash-Overlay (LQDT 80%)
          {status?.portfolio_risk?.cash_overlay_enabled ? " • ВКЛ" : ""}
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-1.5 shrink-0">
        <Button
          variant="secondary"
          size="sm"
          data-testid="autopilot-deploy-equities-preset-btn"
          onClick={onDeployEquitiesPreset}
          disabled={busy}
          title="Развернуть пресет Акции TQBR + FORTS Carry-Trend"
        >
          <span>Акции TQBR</span>
        </Button>
        <Button
          variant="secondary"
          size="sm"
          data-testid="autopilot-deploy-pairs-preset-btn"
          onClick={onDeployPairsPreset}
          disabled={busy}
          title="Развернуть пресет Пары (все в SHADOW после аудита беты SBER/SBERP)"
        >
          <span>Пары</span>
        </Button>
        <Button
          variant="secondary"
          size="sm"
          data-testid="autopilot-deploy-commodities-preset-btn"
          onClick={onDeployCommoditiesPreset}
          disabled={busy}
          title="Развернуть срочные товарные фьючерсы FORTS BR/NG/SV/GD (все в SHADOW)"
        >
          <span>Товары (BR/NG/SV/GD)</span>
        </Button>
        {onDeployGlobalMacroPreset && (
          <Button
            variant="secondary"
            size="sm"
            data-testid="autopilot-deploy-global-macro-btn"
            onClick={onDeployGlobalMacroPreset}
            disabled={busy || isLiveBlocked}
            title={
              isLiveBlocked
                ? "Заблокировано в tinvest_live (стена AI-to-Money)"
                : "Развернуть глобальные макро-фьючерсы FORTS (строго SHADOW)"
            }
          >
            <span>Глобал (SHADOW)</span>
          </Button>
        )}
        {onDeployTacticalPreset && (
          <div className="inline-flex items-center gap-1">
            <button
              type="button"
              data-testid="autopilot-deploy-tactical-btn"
              onClick={onDeployTacticalPreset}
              disabled={busy || isLiveBlocked || isReadOnlyBlocked}
              title={
                isLiveBlocked || isReadOnlyBlocked
                  ? "Заблокировано в tinvest_live / tinvest_readonly (стена AI-to-Money)"
                  : "Развернуть проверенный тактический рукав анти-слива строго в SHADOW (риск ≤ 0,35%)"
              }
              className="h-7 px-2 rounded-md text-[11px] font-medium text-[var(--text-primary)] hover:bg-white/[0.06] disabled:opacity-45 disabled:cursor-not-allowed transition-colors cursor-pointer whitespace-nowrap"
            >
              Тактика (SHADOW)
            </button>
            <span
              data-testid="tactical-shadow-badge"
              className="px-1.5 py-0.5 rounded text-[9.5px] font-medium bg-[var(--color-accent-tint)] text-[var(--color-accent)] whitespace-nowrap"
            >
              SHADOW · Анти-слив
            </span>
          </div>
        )}
        {onDeployStructuralPreset && (
          <button
            type="button"
            data-testid="autopilot-deploy-structural-btn"
            onClick={onDeployStructuralPreset}
            disabled={busy || isLiveBlocked || isReadOnlyBlocked}
            title={
              isLiveBlocked || isReadOnlyBlocked
                ? "Заблокировано в tinvest_live / tinvest_readonly (стена AI-to-Money)"
                : "Развернуть выжившую структурную ногу Perp Short-Carry (H07) строго в SHADOW"
            }
            className="h-7 px-2 rounded-md text-[11px] font-medium text-[var(--text-primary)] hover:bg-white/[0.06] disabled:opacity-45 disabled:cursor-not-allowed transition-colors cursor-pointer whitespace-nowrap"
          >
            Структура (SHADOW)
          </button>
        )}
        <Button
          variant="secondary"
          size="sm"
          data-testid="autopilot-deploy-portable-alpha-btn"
          onClick={onDeployPortableAlphaPreset}
          disabled={busy || isLiveBlocked}
          title={
            isLiveBlocked
              ? "Заблокировано в tinvest_live (стена AI-to-Money)"
              : "Развернуть проверенный 4-ногий Portable Alpha (Risk Parity, VT 12%, LQDT 80%)"
          }
        >
          <Rocket className="h-3.5 w-3.5 text-[#3B82F6]" strokeWidth={1.5} />
          <span>Portable Alpha (4 ноги)</span>
        </Button>
      </div>
    </div>
  );
}
