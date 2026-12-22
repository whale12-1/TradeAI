import { useCallback, useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import {
  analyzeOptionStrategyApi,
  fetchOptionChain,
  fetchOptionPreset,
  previewOptionStrategyRiskApi,
} from "../../lib/api";
import { formatPrice } from "../../lib/format";
import type { WorkspaceAiSelection } from "../../lib/aiContext";
import type {
  OptionChainResponse,
  OptionLeg,
  OptionPresetId,
  OptionStrategyAnalysis,
  OptionStrategyRiskPreview,
  OptionUnderlyingLeg,
} from "../../types/options";
import { Badge, Button } from "../ui";
import { OptionChainTable } from "./OptionChainTable";
import { OptionsAnalyticsPanel } from "./OptionsAnalyticsPanel";
import { OptionStrategyBuilder } from "./OptionStrategyBuilder";

const UNDERLYING_TABS: Array<{ code: string; label: string }> = [
  { code: "Si", label: "Si" },
  { code: "RI", label: "RI" },
  { code: "MIX", label: "MIX" },
  { code: "BR", label: "BR" },
  { code: "NG", label: "NG" },
  { code: "GD", label: "GD" },
  { code: "CR", label: "CR" },
  { code: "SBERF", label: "SBERF" },
  { code: "SBER", label: "SBER" },
];

export interface OptionsViewProps {
  onAiSelectionChange?: (selection: WorkspaceAiSelection | null) => void;
}

export function OptionsView({ onAiSelectionChange }: OptionsViewProps = {}) {
  const [underlying, setUnderlying] = useState<string>("Si");
  const [selectedExpiry, setSelectedExpiry] = useState<string | null>(null);
  const [chain, setChain] = useState<OptionChainResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const [legs, setLegs] = useState<OptionLeg[]>([]);
  const [underlyingLeg, setUnderlyingLeg] = useState<OptionUnderlyingLeg | null>(null);
  const [ivShiftPct, setIvShiftPct] = useState<number>(0);
  const [analysis, setAnalysis] = useState<OptionStrategyAnalysis | null>(null);
  const [riskPreview, setRiskPreview] = useState<OptionStrategyRiskPreview | null>(null);
  const [busy, setBusy] = useState<boolean>(false);

  const chainAbortRef = useRef<AbortController | null>(null);
  const chainSeqRef = useRef(0);
  const presetAbortRef = useRef<AbortController | null>(null);
  const riskAbortRef = useRef<AbortController | null>(null);

  const isAbortError = (err: unknown): boolean =>
    (err instanceof DOMException && err.name === "AbortError") ||
    (typeof err === "object" && err !== null && (err as { name?: string }).name === "AbortError");

  const loadChain = useCallback(async (uCode: string, exp?: string | null) => {
    chainAbortRef.current?.abort();
    const controller = new AbortController();
    chainAbortRef.current = controller;
    const seq = ++chainSeqRef.current;

    setLoading(true);
    setError(null);
    try {
      const data = await fetchOptionChain(uCode, exp ?? undefined, controller.signal);
      if (seq !== chainSeqRef.current || controller.signal.aborted) {
        return;
      }
      setChain(data);
      setSelectedExpiry(data.expiry_date);
    } catch (err) {
      if (seq !== chainSeqRef.current || controller.signal.aborted || isAbortError(err)) {
        return;
      }
      setError(err instanceof Error ? err.message : "Не удалось загрузить доску опционов.");
    } finally {
      if (seq === chainSeqRef.current && !controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    return () => {
      chainAbortRef.current?.abort();
      presetAbortRef.current?.abort();
      riskAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    presetAbortRef.current?.abort();
    riskAbortRef.current?.abort();
    void loadChain(underlying, null);
    setLegs([]);
    setUnderlyingLeg(null);
    setAnalysis(null);
    setRiskPreview(null);
  }, [underlying, loadChain]);

  const handleSelectExpiry = useCallback(
    (exp: string) => {
      presetAbortRef.current?.abort();
      riskAbortRef.current?.abort();
      setSelectedExpiry(exp);
      setLegs([]);
      setUnderlyingLeg(null);
      setAnalysis(null);
      setRiskPreview(null);
      void loadChain(underlying, exp);
    },
    [underlying, loadChain],
  );

  // Recalculate payoff profile on backend whenever legs or IV shift change (zero JS financial math).
  useEffect(() => {
    const uPx = chain?.underlying_price;
    if (!uPx || (legs.length === 0 && !underlyingLeg)) {
      setAnalysis(null);
      return;
    }
    const controller = new AbortController();
    let cancelled = false;
    analyzeOptionStrategyApi(
      {
        underlying_price: uPx,
        legs,
        underlying_leg: underlyingLeg,
        iv_shift_pct: String(ivShiftPct),
        model: chain?.model ?? "BLACK_76",
      },
      controller.signal,
    )
      .then((res) => {
        if (!cancelled && !controller.signal.aborted) setAnalysis(res);
      })
      .catch((err) => {
        if (!cancelled && !controller.signal.aborted && !isAbortError(err)) setAnalysis(null);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [chain?.underlying_price, chain?.model, legs, underlyingLeg, ivShiftPct]);

  const handleAddLeg = useCallback((leg: OptionLeg) => {
    setRiskPreview(null);
    setLegs((prev) => [...prev, leg]);
  }, []);

  const handleUpdateLeg = useCallback((index: number, patch: Partial<OptionLeg>) => {
    setRiskPreview(null);
    setLegs((prev) => prev.map((item, i) => (i === index ? { ...item, ...patch } : item)));
  }, []);

  const handleRemoveLeg = useCallback((index: number) => {
    setRiskPreview(null);
    setLegs((prev) => prev.filter((_, i) => i !== index));
  }, []);

  const handleClearLegs = useCallback(() => {
    setLegs([]);
    setUnderlyingLeg(null);
    setAnalysis(null);
    setRiskPreview(null);
  }, []);

  const handleApplyPreset = useCallback(
    async (preset: OptionPresetId) => {
      presetAbortRef.current?.abort();
      const controller = new AbortController();
      presetAbortRef.current = controller;
      setBusy(true);
      setRiskPreview(null);
      try {
        const res = await fetchOptionPreset(
          underlying,
          preset,
          selectedExpiry,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setLegs(res.legs);
        setUnderlyingLeg(res.underlying_leg);
      } catch (err) {
        if (controller.signal.aborted || isAbortError(err)) return;
        setError(err instanceof Error ? err.message : "Не удалось загрузить пресет стратегии.");
      } finally {
        if (!controller.signal.aborted) setBusy(false);
      }
    },
    [underlying, selectedExpiry],
  );

  const handlePreviewRisk = useCallback(async () => {
    const uPx = chain?.underlying_price;
    if (!uPx || legs.length === 0) return;
    riskAbortRef.current?.abort();
    const controller = new AbortController();
    riskAbortRef.current = controller;
    setBusy(true);
    try {
      const verdict = await previewOptionStrategyRiskApi(
        {
          underlying_price: uPx,
          legs,
          underlying_leg: underlyingLeg,
          iv_shift_pct: String(ivShiftPct),
          model: chain?.model ?? "BLACK_76",
        },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setRiskPreview(verdict);
    } catch (err) {
      if (controller.signal.aborted || isAbortError(err)) return;
      setError(err instanceof Error ? err.message : "Ошибка проверки риска.");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }, [chain?.underlying_price, chain?.model, legs, underlyingLeg, ivShiftPct]);

  const sourceVariant =
    chain?.source_status === "live"
      ? "positive"
      : chain?.source_status === "stale_cache"
        ? "warning"
        : "neutral";

  useEffect(() => {
    onAiSelectionChange?.({
      kind: "options",
      underlying,
      expiry_date: chain?.expiry_date ?? null,
      atm_iv_pct: chain?.atm_iv_pct ?? null,
      skew_25d_pct: chain?.skew_25d_pct ?? null,
      legs_count: legs.length + (underlyingLeg ? 1 : 0),
      net_delta: analysis?.net_delta ?? null,
      net_theta: analysis?.net_theta ?? null,
      max_loss_rub: analysis?.max_loss_rub ?? null,
    });
    return () => onAiSelectionChange?.(null);
  }, [analysis, chain, legs.length, onAiSelectionChange, underlying, underlyingLeg]);

  return (
    <div
      data-testid="options-view"
      className="flex-1 min-h-0 flex flex-col bg-[var(--bg-canvas)] overflow-hidden"
    >
      {/* Top Toolbar */}
      <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 px-4 py-2 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)]">
        <div className="flex flex-wrap items-center gap-1.5">
          {UNDERLYING_TABS.map((tab) => {
            const active = underlying === tab.code;
            return (
              <button
                key={tab.code}
                type="button"
                data-testid={`underlying-tab-${tab.code}`}
                onClick={() => setUnderlying(tab.code)}
                className={`px-2.5 py-1 rounded text-[11px] font-medium transition-colors ${
                  active
                    ? "bg-[#FAFAFA] text-[#09090B]"
                    : "text-[var(--text-secondary)] hover:bg-white/[0.06] hover:text-[var(--text-primary)]"
                }`}
              >
                {tab.label}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-2">
          <Badge variant={sourceVariant} data-testid="options-source-badge">
            {chain?.source_status === "live"
              ? "MOEX ROPD · Live"
              : chain?.source_status === "stale_cache"
                ? "Кэш"
                : "Офлайн"}
          </Badge>
          <span className="text-[10.5px] text-[var(--text-muted)]">
            {chain?.model === "BLACK_SCHOLES" ? "Black-Scholes" : "Black-76"}
          </span>
          <Button
            variant="ghost"
            size="sm"
            onClick={() => void loadChain(underlying, selectedExpiry)}
            disabled={loading}
          >
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.5} />
          </Button>
        </div>
      </div>

      {/* Expiration Tabs + Surface KPI Strip */}
      <div className="shrink-0 flex flex-wrap items-center justify-between gap-3 px-4 py-1.5 border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)] text-[11px]">
        <div className="flex flex-wrap items-center gap-1">
          {(chain?.expirations ?? []).map((exp) => {
            const active = exp === selectedExpiry;
            return (
              <button
                key={exp}
                type="button"
                data-testid={`expiry-tab-${exp}`}
                onClick={() => handleSelectExpiry(exp)}
                className={`px-2 py-0.5 rounded font-num text-[10.5px] transition-colors ${
                  active
                    ? "bg-[#3B82F6]/20 text-[#3B82F6] border border-[#3B82F6]/40"
                    : "text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-white/[0.04] border border-transparent"
                }`}
              >
                {exp}
              </button>
            );
          })}
          {chain && chain.dte_days > 0 && (
            <span className="ml-1 text-[10.5px] text-[var(--text-muted)] font-num">
              ({chain.dte_days} дн.)
            </span>
          )}
        </div>

        <div className="flex items-center gap-4 font-num">
          <div>
            <span className="text-[var(--text-muted)]">БА: </span>
            <span className="text-[var(--text-primary)] font-medium">
              {chain?.underlying_price ? formatPrice(chain.underlying_price) : "—"}
            </span>
          </div>
          <div>
            <span className="text-[var(--text-muted)]">ATM IV: </span>
            <span className="text-[var(--text-primary)] font-medium">
              {chain?.atm_iv_pct ? `${formatPrice(chain.atm_iv_pct)}%` : "—"}
            </span>
          </div>
          <div>
            <span className="text-[var(--text-muted)]">25Δ Skew: </span>
            <span className="text-[var(--text-primary)] font-medium">
              {chain?.skew_25d_pct ? `${formatPrice(chain.skew_25d_pct)}%` : "—"}
            </span>
          </div>
          <div>
            <span className="text-[var(--text-muted)]">P/C OI: </span>
            <span className="text-[var(--text-primary)] font-medium">
              {chain?.put_call_oi_ratio ? formatPrice(chain.put_call_oi_ratio) : "—"}
            </span>
          </div>
        </div>
      </div>

      {error && (
        <div className="shrink-0 px-4 py-1.5 bg-[#EF4444]/10 border-b border-[#EF4444]/25 text-[11px] text-[#EF4444]">
          {error}
        </div>
      )}

      {/* Main Split: Option Chain (left) | IV Smile + Payoff + Builder (right) */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        <div className="flex-1 min-w-0 min-h-0 border-r border-[var(--border-subtle)] overflow-hidden">
          <OptionChainTable
            rows={chain?.rows ?? []}
            expiryDate={chain?.expiry_date ?? null}
            pointValue={chain?.point_value ?? "1"}
            loading={loading}
            onAddLeg={handleAddLeg}
          />
        </div>
        <div className="w-[460px] xl:w-[500px] shrink-0 min-h-0 flex flex-col overflow-hidden">
          <OptionsAnalyticsPanel
            smile={chain?.smile ?? []}
            underlyingPrice={chain?.underlying_price ?? null}
            analysis={analysis}
            ivShiftPct={ivShiftPct}
            onIvShiftChange={setIvShiftPct}
          />
          <OptionStrategyBuilder
            legs={legs}
            underlyingLeg={underlyingLeg}
            analysis={analysis}
            riskPreview={riskPreview}
            busy={busy}
            onApplyPreset={(p) => void handleApplyPreset(p)}
            onUpdateLeg={handleUpdateLeg}
            onRemoveLeg={handleRemoveLeg}
            onClearLegs={handleClearLegs}
            onPreviewRisk={() => void handlePreviewRisk()}
          />
        </div>
      </div>
    </div>
  );
}
