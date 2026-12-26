import { useEffect, useRef, useState } from "react";
import { ChevronDown, Layers, Rocket } from "lucide-react";
import { formatPrice } from "../../lib/format";
import type { AutopilotStatus } from "../../types/api";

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
  onDeployFortsPreset?: () => void;
  onDeployNeoPreset?: () => void;
  onDeployBondsPreset?: () => void;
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
  onDeployFortsPreset,
  onDeployNeoPreset,
  onDeployBondsPreset,
}: AutopilotRiskBarProps) {
  const [presetsOpen, setPresetsOpen] = useState(false);
  const dropdownRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!presetsOpen) return;
    const onMouseDown = (ev: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(ev.target as Node)) {
        setPresetsOpen(false);
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.stopPropagation();
        setPresetsOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [presetsOpen]);

  const runAndClose = (fn: () => void) => {
    setPresetsOpen(false);
    fn();
  };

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
                className={`px-2 py-0.5 rounded text-[10.5px] font-medium font-num transition-colors cursor-pointer ${
                  isSelected
                    ? "bg-[var(--color-accent-tint)] text-[#93C5FD]"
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
                className={`px-2 py-0.5 rounded text-[10.5px] font-medium transition-colors whitespace-nowrap cursor-pointer ${
                  isSelected
                    ? "bg-[var(--color-accent-tint)] text-[#93C5FD]"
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
          className={`px-2 py-0.5 rounded-md border text-[10.5px] font-medium transition-colors whitespace-nowrap cursor-pointer ${
            status?.portfolio_risk?.cash_overlay_enabled
              ? "border-[#22C55E]/40 bg-[#22C55E]/12 text-[#86EFAC]"
              : "border-[var(--border-subtle)] bg-transparent text-[var(--text-secondary)] hover:bg-white/[0.06]"
          } disabled:opacity-50`}
        >
          Cash-Overlay (LQDT 80%)
          {status?.portfolio_risk?.cash_overlay_enabled ? " • ВКЛ" : ""}
        </button>
      </div>

      {/* Single Obsidian Presets Dropdown (eliminates multi-row preset button clutter) */}
      <div className="relative shrink-0" ref={dropdownRef}>
        <button
          type="button"
          data-testid="autopilot-presets-dropdown-btn"
          aria-expanded={presetsOpen}
          aria-haspopup="menu"
          onClick={() => setPresetsOpen((prev) => !prev)}
          className="h-7 px-2.5 rounded-md bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] border border-[var(--border-subtle)] text-[11px] font-medium text-[var(--text-primary)] inline-flex items-center gap-1.5 whitespace-nowrap cursor-pointer transition-colors"
        >
          <Layers className="h-3.5 w-3.5 text-[var(--text-secondary)] shrink-0" strokeWidth={1.5} />
          <span>Пресеты ботов</span>
          <ChevronDown
            className={`h-3.5 w-3.5 text-[var(--text-muted)] transition-transform ${
              presetsOpen ? "rotate-180" : ""
            }`}
            strokeWidth={1.5}
          />
        </button>

        {presetsOpen && (
          <div
            role="menu"
            data-testid="autopilot-presets-menu"
            className="absolute right-0 top-full mt-1 z-[85] w-[300px] rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] shadow-2xl shadow-black/75 p-1 space-y-0.5"
          >
            <button
              type="button"
              role="menuitem"
              data-testid="autopilot-deploy-portable-alpha-btn"
              onClick={() => runAndClose(onDeployPortableAlphaPreset)}
              disabled={busy || isLiveBlocked}
              title={
                isLiveBlocked
                  ? "Заблокировано в tinvest_live (стена AI-to-Money)"
                  : "Развернуть проверенный 4-ногий Portable Alpha (Risk Parity, VT 12%, LQDT 80%)"
              }
              className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 disabled:cursor-not-allowed flex items-center justify-between gap-2 text-left cursor-pointer"
            >
              <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-[var(--text-primary)]">
                <Rocket className="h-3.5 w-3.5 text-[#3B82F6] shrink-0" strokeWidth={1.5} />
                <span>Portable Alpha (4 ноги)</span>
              </span>
              <span className="px-1.5 py-px rounded text-[9.5px] font-medium bg-[var(--color-up-tint)] text-[#86EFAC] whitespace-nowrap">
                PAPER
              </span>
            </button>

            {onDeployTacticalPreset && (
              <button
                type="button"
                role="menuitem"
                data-testid="autopilot-deploy-tactical-btn"
                onClick={() => runAndClose(onDeployTacticalPreset)}
                disabled={busy || isLiveBlocked || isReadOnlyBlocked}
                title={
                  isLiveBlocked || isReadOnlyBlocked
                    ? "Заблокировано в tinvest_live / tinvest_readonly (стена AI-to-Money)"
                    : "Развернуть проверенный тактический рукав анти-слива строго в SHADOW (риск ≤ 0,35%)"
                }
                className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 disabled:cursor-not-allowed flex items-center justify-between gap-2 text-left cursor-pointer"
              >
                <span className="text-[11px] font-medium text-[var(--text-primary)]">
                  Тактика (SHADOW)
                </span>
                <span
                  data-testid="tactical-shadow-badge"
                  className="px-1.5 py-px rounded text-[9.5px] font-medium bg-[var(--color-accent-tint)] text-[var(--color-accent)] whitespace-nowrap"
                >
                  SHADOW · Анти-слив
                </span>
              </button>
            )}

            {onDeployStructuralPreset && (
              <button
                type="button"
                role="menuitem"
                data-testid="autopilot-deploy-structural-btn"
                onClick={() => runAndClose(onDeployStructuralPreset)}
                disabled={busy || isLiveBlocked || isReadOnlyBlocked}
                title={
                  isLiveBlocked || isReadOnlyBlocked
                    ? "Заблокировано в tinvest_live / tinvest_readonly (стена AI-to-Money)"
                    : "Развернуть выжившую структурную ногу Perp Short-Carry (H07) строго в SHADOW"
                }
                className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 disabled:cursor-not-allowed flex items-center justify-between gap-2 text-left cursor-pointer"
              >
                <span className="text-[11px] font-medium text-[var(--text-primary)]">
                  Структура (SHADOW)
                </span>
                <span className="px-1.5 py-px rounded text-[9.5px] font-medium bg-white/[0.06] text-[var(--text-secondary)] whitespace-nowrap">
                  SHADOW
                </span>
              </button>
            )}

            {onDeployGlobalMacroPreset && (
              <button
                type="button"
                role="menuitem"
                data-testid="autopilot-deploy-global-macro-btn"
                onClick={() => runAndClose(onDeployGlobalMacroPreset)}
                disabled={busy || isLiveBlocked}
                title={
                  isLiveBlocked
                    ? "Заблокировано в tinvest_live (стена AI-to-Money)"
                    : "Развернуть глобальные макро-фьючерсы FORTS (строго SHADOW)"
                }
                className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 disabled:cursor-not-allowed flex items-center justify-between gap-2 text-left cursor-pointer"
              >
                <span className="text-[11px] font-medium text-[var(--text-primary)]">
                  Глобал (SHADOW)
                </span>
                <span className="px-1.5 py-px rounded text-[9.5px] font-medium bg-white/[0.06] text-[var(--text-secondary)] whitespace-nowrap">
                  SHADOW
                </span>
              </button>
            )}

            <div className="my-1 border-t border-[var(--border-subtle)]" />

            {onDeployFortsPreset && (
              <button
                type="button"
                role="menuitem"
                data-testid="autopilot-deploy-preset-btn"
                onClick={() => runAndClose(onDeployFortsPreset)}
                disabled={busy || isLiveBlocked}
                title="Развернуть проверенный портфель Флот FORTS 1D"
                className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 flex items-center justify-between gap-2 text-left cursor-pointer"
              >
                <span className="text-[11px] font-medium text-[var(--text-primary)]">
                  Флот FORTS 1D
                </span>
                <span className="px-1.5 py-px rounded text-[9.5px] bg-[var(--color-up-tint)] text-[#86EFAC]">
                  PAPER
                </span>
              </button>
            )}

            {onDeployNeoPreset && (
              <button
                type="button"
                role="menuitem"
                data-testid="autopilot-deploy-neo-preset-btn"
                onClick={() => runAndClose(onDeployNeoPreset)}
                disabled={busy}
                title="Развернуть Neo Intraday в безопасном режиме SHADOW"
                className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 flex items-center justify-between gap-2 text-left cursor-pointer"
              >
                <span className="text-[11px] text-[var(--text-secondary)]">Neo (SHADOW)</span>
                <span className="px-1.5 py-px rounded text-[9.5px] bg-white/[0.06] text-[var(--text-muted)]">
                  SHADOW
                </span>
              </button>
            )}

            {onDeployBondsPreset && (
              <button
                type="button"
                role="menuitem"
                data-testid="autopilot-deploy-bonds-preset-btn"
                onClick={() => runAndClose(onDeployBondsPreset)}
                disabled={busy}
                title="Развернуть пресет ликвидных ОФЗ-ПД (bond_carry_rotation, SHADOW)"
                className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 flex items-center justify-between gap-2 text-left cursor-pointer"
              >
                <span className="text-[11px] text-[var(--text-secondary)]">ОФЗ (Ротация)</span>
                <span className="px-1.5 py-px rounded text-[9.5px] bg-white/[0.06] text-[var(--text-muted)]">
                  SHADOW
                </span>
              </button>
            )}

            <button
              type="button"
              role="menuitem"
              data-testid="autopilot-deploy-equities-preset-btn"
              onClick={() => runAndClose(onDeployEquitiesPreset)}
              disabled={busy}
              title="Развернуть пресет Акции TQBR + FORTS Carry-Trend"
              className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 flex items-center justify-between gap-2 text-left cursor-pointer"
            >
              <span className="text-[11px] text-[var(--text-secondary)]">Акции TQBR</span>
              <span className="px-1.5 py-px rounded text-[9.5px] bg-white/[0.06] text-[var(--text-muted)]">
                SHADOW
              </span>
            </button>

            <button
              type="button"
              role="menuitem"
              data-testid="autopilot-deploy-pairs-preset-btn"
              onClick={() => runAndClose(onDeployPairsPreset)}
              disabled={busy}
              title="Развернуть пресет Пары (все в SHADOW после аудита беты SBER/SBERP)"
              className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 flex items-center justify-between gap-2 text-left cursor-pointer"
            >
              <span className="text-[11px] text-[var(--text-secondary)]">Пары</span>
              <span className="px-1.5 py-px rounded text-[9.5px] bg-white/[0.06] text-[var(--text-muted)]">
                SHADOW
              </span>
            </button>

            <button
              type="button"
              role="menuitem"
              data-testid="autopilot-deploy-commodities-preset-btn"
              onClick={() => runAndClose(onDeployCommoditiesPreset)}
              disabled={busy}
              title="Развернуть срочные товарные фьючерсы FORTS BR/NG/SV/GD (все в SHADOW)"
              className="w-full px-2.5 py-1.5 rounded-md hover:bg-white/[0.06] disabled:opacity-45 flex items-center justify-between gap-2 text-left cursor-pointer"
            >
              <span className="text-[11px] text-[var(--text-secondary)]">Товары (BR/NG/SV/GD)</span>
              <span className="px-1.5 py-px rounded text-[9.5px] bg-white/[0.06] text-[var(--text-muted)]">
                SHADOW
              </span>
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
