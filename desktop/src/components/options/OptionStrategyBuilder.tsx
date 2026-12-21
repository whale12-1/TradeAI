import { ShieldAlert, ShieldCheck, Trash2 } from "lucide-react";
import { formatPrice } from "../../lib/format";
import type {
  OptionLeg,
  OptionPresetId,
  OptionSide,
  OptionStrategyAnalysis,
  OptionStrategyRiskPreview,
  OptionUnderlyingLeg,
} from "../../types/options";
import { Badge, Button } from "../ui";

export interface OptionStrategyBuilderProps {
  legs: OptionLeg[];
  underlyingLeg: OptionUnderlyingLeg | null;
  analysis: OptionStrategyAnalysis | null;
  riskPreview: OptionStrategyRiskPreview | null;
  busy: boolean;
  onApplyPreset: (preset: OptionPresetId) => void;
  onUpdateLeg: (index: number, patch: Partial<OptionLeg>) => void;
  onRemoveLeg: (index: number) => void;
  onClearLegs: () => void;
  onPreviewRisk: () => void;
}

const QUICK_PRESETS: Array<{ id: OptionPresetId; label: string }> = [
  { id: "long_call", label: "Long Call" },
  { id: "long_put", label: "Long Put" },
  { id: "covered_call", label: "Covered Call" },
  { id: "protective_put", label: "Protective Put" },
  { id: "bull_call_spread", label: "Bull Call" },
  { id: "bear_put_spread", label: "Bear Put" },
  { id: "long_straddle", label: "Straddle" },
  { id: "short_strangle", label: "Short Strangle" },
  { id: "iron_condor", label: "Iron Condor" },
  { id: "long_butterfly", label: "Butterfly" },
];

export function OptionStrategyBuilder({
  legs,
  underlyingLeg,
  analysis,
  riskPreview,
  busy,
  onApplyPreset,
  onUpdateLeg,
  onRemoveLeg,
  onClearLegs,
  onPreviewRisk,
}: OptionStrategyBuilderProps) {
  const verdictVariant =
    riskPreview?.verdict === "ALLOW"
      ? "positive"
      : riskPreview?.verdict === "WARN"
        ? "warning"
        : "negative";

  return (
    <div
      data-testid="option-strategy-builder"
      className="flex flex-col flex-1 min-h-0 bg-[var(--bg-canvas)] overflow-auto"
    >
      <div className="px-3 py-2 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium text-[var(--text-primary)]">
          Конструктор стратегий
        </span>
        <div className="flex items-center gap-1.5">
          <Button
            variant="ghost"
            size="sm"
            onClick={onClearLegs}
            disabled={legs.length === 0 && !underlyingLeg}
            data-testid="strategy-clear-btn"
          >
            Очистить
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={onPreviewRisk}
            disabled={busy || legs.length === 0}
            data-testid="strategy-preview-risk-btn"
          >
            Проверить риск
          </Button>
        </div>
      </div>

      {/* Quick Presets */}
      <div className="px-3 py-2 border-b border-[var(--border-subtle)] flex flex-wrap gap-1">
        {QUICK_PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            data-testid={`preset-btn-${p.id}`}
            onClick={() => onApplyPreset(p.id)}
            className="px-2 py-0.5 rounded text-[10.5px] bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] border border-[var(--border-subtle)] transition-colors"
          >
            {p.label}
          </button>
        ))}
      </div>

      {/* Legs Table */}
      <div className="px-3 py-2 border-b border-[var(--border-subtle)]">
        {legs.length === 0 && !underlyingLeg ? (
          <div className="py-3 text-center text-[11px] text-[var(--text-muted)]">
            Выберите пресет выше или нажмите +B / +S в доске опционов.
          </div>
        ) : (
          <table className="w-full border-collapse text-[11px] font-num">
            <thead className="text-[10px] text-[var(--text-muted)] border-b border-[var(--border-subtle)]">
              <tr>
                <th className="py-1 text-left">Нога</th>
                <th className="py-1 text-left">Сторона</th>
                <th className="py-1 text-right">Страйк</th>
                <th className="py-1 text-right">Премия</th>
                <th className="py-1 text-right">Лоты</th>
                <th className="py-1 text-right" />
              </tr>
            </thead>
            <tbody>
              {underlyingLeg && (
                <tr className="border-b border-[var(--border-subtle)] text-[var(--text-secondary)]">
                  <td className="py-1">Базовый актив</td>
                  <td className="py-1">{underlyingLeg.side}</td>
                  <td className="py-1 text-right">{formatPrice(underlyingLeg.entry_price)}</td>
                  <td className="py-1 text-right">—</td>
                  <td className="py-1 text-right">{underlyingLeg.quantity}</td>
                  <td className="py-1" />
                </tr>
              )}
              {legs.map((leg, idx) => (
                <tr
                  key={`${leg.option_type}-${leg.strike}-${idx}`}
                  data-testid={`strategy-leg-${idx}`}
                  className="border-b border-[var(--border-subtle)]"
                >
                  <td className="py-1 font-medium text-[var(--text-primary)]">
                    {leg.option_type}
                  </td>
                  <td className="py-1">
                    <button
                      type="button"
                      onClick={() =>
                        onUpdateLeg(idx, {
                          side: (leg.side === "BUY" ? "SELL" : "BUY") as OptionSide,
                        })
                      }
                      className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                        leg.side === "BUY"
                          ? "bg-[#22C55E]/15 text-[#22C55E]"
                          : "bg-[#EF4444]/15 text-[#EF4444]"
                      }`}
                    >
                      {leg.side}
                    </button>
                  </td>
                  <td className="py-1 text-right text-[var(--text-primary)]">
                    {formatPrice(leg.strike)}
                  </td>
                  <td className="py-1 text-right text-[var(--text-secondary)]">
                    {formatPrice(leg.premium)}
                  </td>
                  <td className="py-1 text-right">
                    <input
                      type="number"
                      min={1}
                      max={1000}
                      value={leg.quantity}
                      onChange={(e) =>
                        onUpdateLeg(idx, {
                          quantity: Math.max(1, Math.min(1000, Number(e.target.value) || 1)),
                        })
                      }
                      className="w-12 bg-[var(--bg-elevated)] border border-[var(--border-subtle)] rounded px-1 py-0.5 text-right text-[11px] text-[var(--text-primary)]"
                    />
                  </td>
                  <td className="py-1 text-right">
                    <button
                      type="button"
                      onClick={() => onRemoveLeg(idx)}
                      className="p-0.5 text-[var(--text-muted)] hover:text-[#EF4444] transition-colors"
                      aria-label="Удалить ногу"
                    >
                      <Trash2 className="h-3.5 w-3.5" strokeWidth={1.5} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Summary Metrics & Greeks */}
      {analysis && (
        <div className="px-3 py-2 border-b border-[var(--border-subtle)] space-y-2 text-[11px]">
          <div className="grid grid-cols-3 gap-2 font-num">
            <div>
              <div className="text-[10px] text-[var(--text-muted)]">Макс. прибыль</div>
              <div className="text-[#22C55E] font-medium">
                {analysis.max_profit_rub != null
                  ? `${formatPrice(analysis.max_profit_rub)} ₽`
                  : "∞"}
              </div>
            </div>
            <div>
              <div className="text-[10px] text-[var(--text-muted)]">Макс. убыток</div>
              <div className="text-[#EF4444] font-medium">
                {analysis.max_loss_rub != null
                  ? `${formatPrice(analysis.max_loss_rub)} ₽`
                  : "∞"}
              </div>
            </div>
            <div>
              <div className="text-[10px] text-[var(--text-muted)]">Ориент. ГО</div>
              <div className="text-[var(--text-primary)] font-medium">
                {formatPrice(analysis.margin_estimate_rub)} ₽
              </div>
            </div>
          </div>

          <div className="grid grid-cols-4 gap-2 font-num pt-1 border-t border-[var(--border-subtle)]">
            <div>
              <span className="text-[10px] text-[var(--text-muted)]">Δ </span>
              <span className="text-[var(--text-primary)]">{formatPrice(analysis.net_delta)}</span>
            </div>
            <div>
              <span className="text-[10px] text-[var(--text-muted)]">Γ </span>
              <span className="text-[var(--text-primary)]">{formatPrice(analysis.net_gamma)}</span>
            </div>
            <div>
              <span className="text-[10px] text-[var(--text-muted)]">ν </span>
              <span className="text-[var(--text-primary)]">{formatPrice(analysis.net_vega)}</span>
            </div>
            <div>
              <span className="text-[10px] text-[var(--text-muted)]">Θ </span>
              <span className="text-[var(--text-primary)]">{formatPrice(analysis.net_theta)}</span>
            </div>
          </div>
        </div>
      )}

      {/* RiskEngine Verdict Card */}
      {riskPreview && (
        <div
          data-testid="strategy-risk-verdict"
          className="px-3 py-2.5 bg-[var(--bg-surface)] text-[11px] space-y-1.5"
        >
          <div className="flex items-center justify-between">
            <div className="inline-flex items-center gap-1.5 font-medium text-[var(--text-primary)]">
              {riskPreview.verdict === "ALLOW" ? (
                <ShieldCheck className="h-3.5 w-3.5 text-[#22C55E]" strokeWidth={1.5} />
              ) : (
                <ShieldAlert className="h-3.5 w-3.5 text-[#F59E0B]" strokeWidth={1.5} />
              )}
              <span>Проверка RiskEngine</span>
            </div>
            <Badge variant={verdictVariant} data-testid="strategy-risk-badge">
              {riskPreview.verdict}
            </Badge>
          </div>
          <ul className="space-y-1 text-[10.5px] text-[var(--text-secondary)]">
            {riskPreview.checks.map((chk) => (
              <li key={chk.code} className="leading-snug">
                <span className="font-mono text-[10px] text-[var(--text-muted)] mr-1">
                  [{chk.severity}]
                </span>
                {chk.message}
              </li>
            ))}
          </ul>
          <div className="text-[10px] text-[var(--text-muted)] pt-1 border-t border-[var(--border-subtle)]">
            {riskPreview.note_ru}
          </div>
        </div>
      )}
    </div>
  );
}
