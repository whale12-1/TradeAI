import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ColorType, createChart, type IChartApi, type UTCTimestamp } from "lightweight-charts";
import { computeIndicators, downloadCandlesCsv, fetchChartCompare, fetchVpvr, type CompareMode, type IndicatorKind, type IndicatorsResponse, type VpvrResponse, type CompareResponse } from "../../lib/chartAnalyticsApi";
import { createChartAnnotation, createIndicatorPreset, deleteChartAnnotation, deleteIndicatorPreset, listChartAnnotations, listIndicatorMetadata, listIndicatorPresets, patchChartAnnotation, patchIndicatorPreset, type ChartAnnotationView, type IndicatorMetadata, type IndicatorPresetView, type IndicatorSpec } from "../../lib/chartApi";
import type { Timeframe } from "../../types/market";
import { toChartNumber } from "../../lib/format";
import { Button, Input, Select } from "../ui";

import type { DrawingToolKind } from "./ChartDrawingOverlay";

export interface ChartAnalyticsState { indicators: IndicatorsResponse | null; vpvr: VpvrResponse | null; compare: CompareResponse | null }
interface Props { ticker: string; timeframe: Timeframe; controlsOpen?: boolean; annotations?: ChartAnnotationView[]; activeDrawingTool?: DrawingToolKind | null; onSelectDrawingTool?: (tool: DrawingToolKind | null) => void; onClose: () => void; onAnnotations: (items: ChartAnnotationView[]) => void; onAnalytics?: (state: ChartAnalyticsState) => void; onPreset?: (available: { ema20: boolean; ema50: boolean; vwap: boolean }, missing: string[]) => void }

const DRAWING_TOOL_OPTIONS: Array<{ kind: DrawingToolKind; label: string }> = [
  { kind: "horizontal_level", label: "Уровень" },
  { kind: "trendline", label: "Тренд" },
  { kind: "parallel_channel", label: "Канал" },
  { kind: "rectangle", label: "Прямоугольник" },
  { kind: "fib_retracement", label: "Фибоначчи" },
];

function IndicatorPane({ response }: { response: IndicatorsResponse }) {
  const refs = useRef<Record<string, HTMLDivElement | null>>({});
  const charts = useRef<IChartApi[]>([]);
  const paneSeries = useMemo(() => response.series.filter((series) => series.pane !== "overlay"), [response]);
  useEffect(() => {
    charts.current.forEach((chart) => chart.remove()); charts.current = [];
    for (const item of paneSeries) {
      const el = refs.current[item.id]; if (!el) continue;
      const chart = createChart(el, { height: 82, width: el.clientWidth || 500, layout: { background: { type: ColorType.Solid, color: "#09090B" }, textColor: "#71717A", fontSize: 10 }, grid: { vertLines: { color: "rgba(255,255,255,.03)" }, horzLines: { color: "rgba(255,255,255,.03)" } }, rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false, timeVisible: true } });
      const keys = item.kind === "MACD" ? ["macd", "signal", "histogram"] : ["value"];
      keys.forEach((key, index) => {
        const values = item.points.flatMap((point) => { const value = toChartNumber(point.values[key]); const time = Math.floor(Date.parse(point.ts) / 1000); return value === undefined || !Number.isFinite(time) ? [] : [{ time: time as UTCTimestamp, value }]; });
        const series = key === "histogram" ? chart.addHistogramSeries({ color: "#A78BFA", priceLineVisible: false }) : chart.addLineSeries({ color: ["#A78BFA", "#F59E0B", "#71717A"][index], lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
        series.setData(values);
      });
      chart.timeScale().fitContent(); charts.current.push(chart);
    }
    return () => { charts.current.forEach((chart) => chart.remove()); charts.current = []; };
  }, [paneSeries]);
  if (paneSeries.length === 0) return null;
  return <div data-testid="indicator-subpanes" className="pointer-events-auto absolute inset-x-0 bottom-0 z-10 max-h-[34%] overflow-auto border-t border-[var(--border-subtle)] bg-[var(--bg-canvas)]/95">{paneSeries.map((item) => <div key={item.id} className="relative h-[82px] border-b border-[var(--border-subtle)]"><span className="absolute left-2 top-1 z-10 text-[9px] text-[var(--text-muted)]">{item.kind}</span><div ref={(node) => { refs.current[item.id] = node; }} className="h-full w-full" /></div>)}</div>;
}

export function ChartToolsLayer({ ticker, timeframe, controlsOpen = true, annotations: externalAnnotations, activeDrawingTool = null, onSelectDrawingTool, onClose, onAnnotations, onAnalytics, onPreset }: Props) {
  const [internalAnnotations, setInternalAnnotations] = useState<ChartAnnotationView[]>([]);
  const annotations = externalAnnotations ?? internalAnnotations;
  const setAnnotations = useCallback((next: ChartAnnotationView[]) => {
    setInternalAnnotations(next);
    onAnnotations(next);
  }, [onAnnotations]);
  const [presets, setPresets] = useState<IndicatorPresetView[]>([]); const [metadata, setMetadata] = useState<IndicatorMetadata[]>([]); const [selected, setSelected] = useState<IndicatorSpec[]>([]); const [price, setPrice] = useState(""); const [label, setLabel] = useState(""); const [global, setGlobal] = useState(false); const [error, setError] = useState<string | null>(null); const [analytics, setAnalytics] = useState<ChartAnalyticsState>({ indicators: null, vpvr: null, compare: null });
  const [presetId, setPresetId] = useState("");
  const [presetName, setPresetName] = useState("");
  const [presetBusy, setPresetBusy] = useState(false);
  const customPreset = presets.find((preset) => preset.id === presetId && !preset.is_default);
  const mutatePreset = async (action: "create" | "update" | "delete") => {
    setPresetBusy(true);
    setError(null);
    try {
      if (action === "create") {
        const preset = await createIndicatorPreset({ name: presetName.trim() || `Мой ${ticker}`, indicators: selected });
        if (!mountedRef.current) return;
        setPresets((items) => [...items, preset]);
        setPresetId(preset.id);
        setPresetName("");
      } else if (customPreset && action === "update") {
        const preset = await patchIndicatorPreset(customPreset.id, { indicators: selected });
        if (mountedRef.current) setPresets((items) => items.map((item) => item.id === preset.id ? preset : item));
      } else if (customPreset) {
        await deleteIndicatorPreset(customPreset.id);
        if (!mountedRef.current) return;
        setPresets((items) => items.filter((item) => item.id !== customPreset.id));
        setPresetId("");
      }
    } catch (e) {
      if (mountedRef.current) setError(e instanceof Error ? e.message : "Ошибка изменения пресета");
    } finally {
      if (mountedRef.current) setPresetBusy(false);
    }
  };
  const [vpvrEnabled, setVpvrEnabled] = useState(false); const [compareEnabled, setCompareEnabled] = useState(false); const [benchmark, setBenchmark] = useState("IMOEX"); const [manualBenchmark, setManualBenchmark] = useState(""); const [compareMode, setCompareMode] = useState<CompareMode>("normalized_pct"); const loadController = useRef<AbortController | null>(null); const runController = useRef<AbortController | null>(null); const mountedRef = useRef(true);
  useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false; loadController.current?.abort(); runController.current?.abort(); }; }, []);
  const publish = useCallback((next: ChartAnalyticsState) => { setAnalytics(next); onAnalytics?.(next); }, [onAnalytics]);
  const load = useCallback(async () => { loadController.current?.abort(); const c = new AbortController(); loadController.current = c; try { const [a, p, m] = await Promise.all([listChartAnnotations(ticker, timeframe, c.signal), listIndicatorPresets(c.signal), listIndicatorMetadata(c.signal)]); if (c.signal.aborted || !mountedRef.current) return; setAnnotations(a); setPresets(p); setMetadata(m); } catch (e) { if (!c.signal.aborted && mountedRef.current) setError(e instanceof Error ? e.message : "Ошибка загрузки"); } }, [setAnnotations, ticker, timeframe]);
  useEffect(() => { void load(); return () => loadController.current?.abort(); }, [load]);
  useEffect(() => { publish({ indicators: null, vpvr: null, compare: null }); setVpvrEnabled(false); setCompareEnabled(false); return () => runController.current?.abort(); }, [ticker, timeframe, publish]);
  const run = async (work: (signal: AbortSignal) => Promise<ChartAnalyticsState>) => { runController.current?.abort(); const c = new AbortController(); runController.current = c; setError(null); try { const next = await work(c.signal); if (!c.signal.aborted && mountedRef.current) publish(next); } catch (e) { if (!c.signal.aborted && mountedRef.current) setError(e instanceof Error ? e.message : "Ошибка аналитики"); } };
  const add = async () => { try { const item = await createChartAnnotation({ ticker, timeframe: global ? null : timeframe, type: "horizontal_level", price, price_end: null, ts_start: null, ts_end: null, label: label || null, style: "solid", color: "accent", locked: false }); if (!mountedRef.current) return; setAnnotations([...annotations, item]); setPrice(""); } catch (e) { if (mountedRef.current) setError(e instanceof Error ? e.message : "Ошибка создания уровня"); } };
  const remove = async (id: string) => { try { await deleteChartAnnotation(id); if (!mountedRef.current) return; setAnnotations(annotations.filter((a) => a.id !== id)); } catch (e) { if (mountedRef.current) setError(e instanceof Error ? e.message : "Ошибка удаления уровня"); } };
  const toggleLock = async (a: ChartAnnotationView) => { try { const updated = await patchChartAnnotation(a.id, { locked: !a.locked }); if (!mountedRef.current) return; setAnnotations(annotations.map((x) => x.id === updated.id ? updated : x)); } catch (e) { if (mountedRef.current) setError(e instanceof Error ? e.message : "Ошибка блокировки уровня"); } };
  const applyPreset = (id: string) => {
    if (onPreset && !onAnalytics) {
      const preset = presets.find((item) => item.id === id); if (!preset) return;
      const available = { ema20: false, ema50: false, vwap: false }; const missing: string[] = [];
      for (const spec of preset.indicators) { if (spec.kind === "EMA") { const periods = String(spec.params.periods ?? spec.params.period ?? "").split(","); available.ema20 ||= periods.includes("20"); available.ema50 ||= periods.includes("50"); if (periods.some((value) => value !== "20" && value !== "50")) missing.push(`EMA ${periods.filter((value) => value !== "20" && value !== "50").join("/")}`); } else if (spec.kind === "VWAP") available.vwap = true; else missing.push(spec.kind); }
      onPreset(available, missing); return;
    }
    const preset = presets.find((item) => item.id === id); if (preset) setSelected(preset.indicators);
    void run(async (signal) => ({ ...analytics, indicators: await computeIndicators({ ticker, timeframe, preset_id: id }, signal) }));
  };
  const toggleIndicator = (item: IndicatorMetadata) => { const exists = selected.some((spec) => spec.kind === item.kind); const next = exists ? selected.filter((spec) => spec.kind !== item.kind) : [...selected, { kind: item.kind, params: Object.fromEntries(item.parameters.map((param) => [param.name, param.default])) }]; setSelected(next); if (next.length) void run(async (signal) => ({ ...analytics, indicators: await computeIndicators({ ticker, timeframe, indicators: next.map((spec) => ({ ...spec, kind: spec.kind as IndicatorKind })) }, signal) })); else publish({ ...analytics, indicators: null }); };
  const toggleVpvr = () => { const enabled = !vpvrEnabled; setVpvrEnabled(enabled); if (!enabled) publish({ ...analytics, vpvr: null }); else void run(async (signal) => ({ ...analytics, vpvr: await fetchVpvr(ticker, timeframe, 24, signal) })); };
  const loadCompare = () => { const symbol = (benchmark === "MANUAL" ? manualBenchmark : benchmark).trim().toUpperCase(); if (!symbol) return; void run(async (signal) => ({ ...analytics, compare: await fetchChartCompare(ticker, symbol, timeframe, compareMode, signal) })); setCompareEnabled(true); };
  const issues = [...(analytics.indicators?.data_issues ?? []), ...(analytics.vpvr?.data_issues ?? []), ...(analytics.compare?.data_issues ?? [])];
  return <>
    {analytics.indicators && <IndicatorPane response={analytics.indicators} />}
    {controlsOpen && <div className="absolute right-2 top-9 z-50 w-[380px] rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3 shadow-2xl" data-testid="chart-tools-layer">
      <div className="mb-2 flex items-center justify-between"><strong className="text-xs">Рисовалка и серверная аналитика</strong><Button size="xs" variant="ghost" onClick={onClose}>Закрыть</Button></div>
      {error && <p role="alert" className="text-[11px] text-[var(--color-negative)]">{error}</p>}
      {onSelectDrawingTool && (
        <div className="mb-2 flex flex-wrap gap-1" data-testid="chart-drawing-tools-bar">
          {DRAWING_TOOL_OPTIONS.map((tool) => (
            <Button
              key={tool.kind}
              size="xs"
              data-testid={`draw-tool-${tool.kind}`}
              aria-pressed={activeDrawingTool === tool.kind}
              variant={activeDrawingTool === tool.kind ? "primary" : "ghost"}
              onClick={() => onSelectDrawingTool(activeDrawingTool === tool.kind ? null : tool.kind)}
            >
              {tool.label}
            </Button>
          ))}
        </div>
      )}
      {issues.length > 0 && <div data-testid="chart-data-issues" className="mb-2 rounded border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-1.5 text-[10px] text-[var(--color-warning)]">{issues.map((issue) => issue.code).join(" · ")}</div>}
      <div className="grid grid-cols-[1fr_1fr_auto] gap-1"><Input aria-label="Цена уровня" value={price} onChange={(e) => setPrice(e.target.value.replace(",", "."))} placeholder="Цена" className="font-num"/><Input aria-label="Подпись уровня" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Подпись уровня"/><Button data-testid="annotation-create" size="xs" onClick={() => void add()} disabled={!price}>+</Button></div>
      <label className="mt-1 flex gap-2 text-[10px] text-[var(--text-muted)]"><input type="checkbox" checked={global} onChange={(e) => setGlobal(e.target.checked)}/>Глобальный уровень</label>
      <div className="my-2 max-h-24 overflow-auto">{annotations.map((a) => <div key={a.id} className="flex items-center gap-1 border-t border-[var(--border-subtle)] py-1 text-[10px]"><button className="flex-1 text-left" onClick={() => void toggleLock(a)}>{a.label || a.type} · {a.price} {a.locked ? "🔒" : ""}</button><Button data-testid={`annotation-delete-${a.id}`} size="xs" variant="danger" onClick={() => void remove(a.id)}>×</Button></div>)}</div>
      <Select aria-label="Пресет индикаторов" data-testid="chart-indicator-preset-select" value={presetId} disabled={presetBusy} onChange={(e) => { setPresetId(e.target.value); if (e.target.value) applyPreset(e.target.value); }}><option value="">Пресет индикаторов</option>{presets.map((p) => <option key={p.id} value={p.id}>{p.name}{p.is_default ? " · системный" : ""}</option>)}</Select>
      <div className="mt-2 flex max-h-24 flex-wrap gap-1 overflow-auto" data-testid="indicator-selector">{metadata.map((item) => <Button key={item.kind} size="xs" aria-pressed={selected.some((spec) => spec.kind === item.kind)} variant={selected.some((spec) => spec.kind === item.kind) ? "primary" : "ghost"} onClick={() => toggleIndicator(item)} title={`${item.pane}: ${item.outputs.join(", ")}`}>{item.kind}</Button>)}</div>
      <div className="mt-2 flex items-center gap-2 text-[10px]"><Button data-testid="vpvr-toggle" size="xs" variant={vpvrEnabled ? "primary" : "secondary"} onClick={toggleVpvr}>VPVR</Button><span>{analytics.vpvr?.data_issues.some((x) => x.code === "NO_VOLUME") ? "Нет объёма" : analytics.vpvr ? `POC ${analytics.vpvr.poc_price ?? "—"}` : "Профиль объёма"}</span></div>
      <div className="mt-2 grid grid-cols-[100px_1fr_70px_auto] gap-1"><Select aria-label="Бенчмарк" value={benchmark} onChange={(e) => setBenchmark(e.target.value)}><option>IMOEX</option><option>USDRUBF</option><option>SBER</option><option value="MANUAL">Другой</option></Select>{benchmark === "MANUAL" ? <Input aria-label="Тикер сравнения" value={manualBenchmark} onChange={(e) => setManualBenchmark(e.target.value)} /> : <span />}<Select aria-label="Режим сравнения" value={compareMode} onChange={(e) => setCompareMode(e.target.value as CompareMode)}><option value="normalized_pct">%</option><option value="ratio">ratio</option></Select><Button data-testid="compare-toggle" size="xs" onClick={compareEnabled ? () => { setCompareEnabled(false); publish({ ...analytics, compare: null }); } : loadCompare}>{compareEnabled ? "Скрыть" : "Сравнить"}</Button></div>
      <Input data-testid="chart-indicator-preset-name" aria-label="Имя нового пресета" value={presetName} maxLength={80} onChange={(e) => setPresetName(e.target.value)} />
      <div className="mt-2 flex flex-wrap gap-1">
        <Button size="xs" data-testid="chart-indicator-preset-save-btn" disabled={presetBusy || !selected.length} onClick={() => void mutatePreset("create")}>Сохранить текущий</Button>
        <Button size="xs" data-testid="chart-indicator-preset-update-btn" disabled={presetBusy || !customPreset || !selected.length} onClick={() => void mutatePreset("update")}>Обновить выбранный</Button>
        <Button size="xs" variant="danger" data-testid="chart-indicator-preset-delete-btn" disabled={presetBusy || !customPreset} onClick={() => void mutatePreset("delete")}>Удалить выбранный</Button>
        <Button size="xs" variant="ghost" data-testid="chart-export-csv" onClick={() => void downloadCandlesCsv({ ticker, timeframe, indicators: selected.map((spec) => ({ ...spec, kind: spec.kind as IndicatorKind })) }).catch((e) => { if (mountedRef.current) setError(e instanceof Error ? e.message : "Ошибка CSV"); })}>CSV</Button>
      </div>
    </div>}
  </>;
}
