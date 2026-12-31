import { useEffect, useMemo, useRef, useState } from "react";
import { Lock, Trash2, Unlock } from "lucide-react";
import type { IChartApi, ISeriesApi, UTCTimestamp } from "lightweight-charts";
import type {
  AnnotationColor,
  AnnotationStyle,
  ChartAnnotationPatchPayload,
  ChartAnnotationView,
} from "../../lib/chartApi";
import { formatPrice, toChartNumber } from "../../lib/format";

export type DrawingToolKind =
  | "horizontal_level"
  | "trendline"
  | "parallel_channel"
  | "rectangle"
  | "fib_retracement";

export interface DrawingAnchorPoint {
  x: number;
  y: number;
  tsIso: string;
  price: string;
}

export interface ChartDrawingOverlayProps {
  annotations: ChartAnnotationView[];
  chart: IChartApi | null;
  series: ISeriesApi<"Candlestick"> | null;
  candles: Array<{ time: UTCTimestamp }>;
  containerWidth: number;
  containerHeight: number;
  syncVersion: number;
  interactive: boolean;
  activeTool: DrawingToolKind | null;
  pendingPoints: DrawingAnchorPoint[];
  previewPoint: { x: number; y: number } | null;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onPatch: (id: string, patch: ChartAnnotationPatchPayload) => Promise<void> | void;
  onDelete: (id: string) => Promise<void> | void;
  resolveAnchorFromClient: (clientX: number, clientY: number) => DrawingAnchorPoint | null;
}

const COLOR_STROKE: Record<AnnotationColor, string> = {
  accent: "var(--color-accent)",
  positive: "var(--color-up)",
  negative: "var(--color-down)",
  warning: "var(--color-warn)",
  muted: "var(--text-muted)",
};

const COLOR_FILL: Record<AnnotationColor, string> = {
  accent: "var(--color-accent-tint)",
  positive: "var(--color-up-tint)",
  negative: "var(--color-down-tint)",
  warning: "var(--color-warn-tint)",
  muted: "rgba(255, 255, 255, 0.05)",
};

const PREVIEW_FIB_RATIOS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];

function dashArray(style: AnnotationStyle): string | undefined {
  if (style === "dashed") return "6 4";
  if (style === "dotted") return "2 3";
  return undefined;
}

function formatRatioPercent(ratio: string): string {
  const num = Number(ratio);
  if (!Number.isFinite(num)) return `${ratio}%`;
  const pct = (num * 100).toFixed(1).replace(/\.0$/, "");
  return `${pct.replace(".", ",")}%`;
}

function findClosestCandleIndex(candles: Array<{ time: UTCTimestamp }>, targetSec: number): number {
  if (candles.length === 0) return 0;
  let bestIdx = 0;
  let bestDiff = Math.abs(Number(candles[0]!.time) - targetSec);
  for (let i = 1; i < candles.length; i++) {
    const diff = Math.abs(Number(candles[i]!.time) - targetSec);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestIdx = i;
    }
  }
  return bestIdx;
}

export function ChartDrawingOverlay({
  annotations,
  chart,
  series,
  candles,
  containerWidth,
  containerHeight,
  syncVersion,
  interactive,
  activeTool,
  pendingPoints,
  previewPoint,
  selectedId,
  onSelect,
  onPatch,
  onDelete,
  resolveAnchorFromClient,
}: ChartDrawingOverlayProps) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [dragState, setDragState] = useState<{
    id: string;
    handle: "start" | "end" | "channel";
    x: number;
    y: number;
    anchor: DrawingAnchorPoint | null;
  } | null>(null);
  const dragRef = useRef(dragState);
  dragRef.current = dragState;

  // Escape cancels an active anchor drag without persisting.
  useEffect(() => {
    if (!dragState) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setDragState(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [dragState]);

  const projectPoint = useMemo(() => {
    const projectTime = (iso: string | null | undefined): number | null => {
      if (!iso || !chart) return null;
      const ms = Date.parse(iso);
      if (!Number.isFinite(ms)) return null;
      const sec = Math.floor(ms / 1000) as UTCTimestamp;
      const ts = chart.timeScale();
      if (typeof ts.timeToCoordinate === "function") {
        const direct = ts.timeToCoordinate(sec);
        if (direct !== null && Number.isFinite(direct)) {
          return Number(direct);
        }
      }
      if (candles.length > 0 && typeof ts.logicalToCoordinate === "function") {
        const idx = findClosestCandleIndex(candles, Number(sec));
        const coord = ts.logicalToCoordinate(
          idx as unknown as Parameters<typeof ts.logicalToCoordinate>[0],
        );
        if (coord !== null && Number.isFinite(coord)) {
          return Number(coord);
        }
      }
      return null;
    };

    const projectPrice = (raw: string | null | undefined): number | null => {
      if (!series || typeof series.priceToCoordinate !== "function") return null;
      const num = toChartNumber(raw);
      if (num === undefined) return null;
      const coord = series.priceToCoordinate(num);
      if (coord === null || !Number.isFinite(coord)) return null;
      return Number(coord);
    };

    return { projectTime, projectPrice };
    // syncVersion forces recomputation after pan/zoom/resize/data changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chart, series, candles, syncVersion]);

  const drawableAnnotations = useMemo(
    () =>
      annotations.filter((item) =>
        ["trendline", "ray", "parallel_channel", "rectangle", "fib_retracement"].includes(
          item.type,
        ),
      ),
    [annotations],
  );

  const selectedAnnotation = useMemo(
    () => annotations.find((item) => item.id === selectedId) ?? null,
    [annotations, selectedId],
  );

  const beginAnchorDrag = (
    item: ChartAnnotationView,
    handle: "start" | "end" | "channel",
    event: React.PointerEvent<SVGCircleElement>,
  ) => {
    if (!interactive || item.locked || event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      // Synthetic events may not support pointer capture.
    }
    const anchor = resolveAnchorFromClient(event.clientX, event.clientY);
    if (!anchor) return;
    onSelect(item.id);
    setDragState({ id: item.id, handle, x: anchor.x, y: anchor.y, anchor });
  };

  const moveAnchorDrag = (event: React.PointerEvent<SVGCircleElement>) => {
    const active = dragRef.current;
    if (!active) return;
    event.stopPropagation();
    const anchor = resolveAnchorFromClient(event.clientX, event.clientY);
    if (!anchor) return;
    setDragState({ ...active, x: anchor.x, y: anchor.y, anchor });
  };

  const endAnchorDrag = (
    item: ChartAnnotationView,
    event: React.PointerEvent<SVGCircleElement>,
  ) => {
    const active = dragRef.current;
    if (!active) return;
    event.stopPropagation();
    try {
      event.currentTarget.releasePointerCapture(event.pointerId);
    } catch {
      // Synthetic events may not support pointer capture.
    }
    setDragState(null);
    if (!active.anchor) return;
    if (active.handle === "start") {
      void onPatch(item.id, { price: active.anchor.price, ts_start: active.anchor.tsIso });
    } else if (active.handle === "end") {
      void onPatch(item.id, { price_end: active.anchor.price, ts_end: active.anchor.tsIso });
    } else {
      void onPatch(item.id, {
        price_channel: active.anchor.price,
        ts_channel: active.anchor.tsIso,
      });
    }
  };

  const renderPreview = () => {
    if (!activeTool || pendingPoints.length === 0 || !previewPoint) return null;
    const p1 = pendingPoints[0]!;
    const p2 = pendingPoints[1] ?? previewPoint;
    if (activeTool === "trendline") {
      return (
        <line
          data-testid="drawing-preview-line"
          x1={p1.x}
          y1={p1.y}
          x2={previewPoint.x}
          y2={previewPoint.y}
          stroke="var(--color-accent)"
          strokeWidth={1.5}
          strokeDasharray="4 4"
        />
      );
    }
    if (activeTool === "rectangle") {
      const left = Math.min(p1.x, previewPoint.x);
      const top = Math.min(p1.y, previewPoint.y);
      const width = Math.abs(previewPoint.x - p1.x);
      const height = Math.abs(previewPoint.y - p1.y);
      return (
        <rect
          data-testid="drawing-preview-rect"
          x={left}
          y={top}
          width={Math.max(1, width)}
          height={Math.max(1, height)}
          fill="var(--color-accent-tint)"
          stroke="var(--color-accent)"
          strokeWidth={1}
          strokeDasharray="4 4"
        />
      );
    }
    if (activeTool === "parallel_channel") {
      if (pendingPoints.length === 1) {
        return (
          <line
            data-testid="drawing-preview-channel-base"
            x1={p1.x}
            y1={p1.y}
            x2={previewPoint.x}
            y2={previewPoint.y}
            stroke="var(--color-accent)"
            strokeWidth={1.5}
            strokeDasharray="4 4"
          />
        );
      }
      // Pure pixel-offset preview before persistence (zero price math in TS).
      const dy = previewPoint.y - p1.y;
      return (
        <g data-testid="drawing-preview-channel">
          <polygon
            points={`${p1.x},${p1.y} ${p2.x},${p2.y} ${p2.x},${p2.y + dy} ${p1.x},${p1.y + dy}`}
            fill="var(--color-accent-tint)"
          />
          <line x1={p1.x} y1={p1.y} x2={p2.x} y2={p2.y} stroke="var(--color-accent)" strokeWidth={1.5} />
          <line
            x1={p1.x}
            y1={p1.y + dy}
            x2={p2.x}
            y2={p2.y + dy}
            stroke="var(--color-accent)"
            strokeWidth={1.2}
            strokeDasharray="4 4"
          />
        </g>
      );
    }
    if (activeTool === "fib_retracement") {
      // Pure pixel-space guide lines during drawing preview; exact prices come from backend after POST.
      const left = Math.min(p1.x, previewPoint.x);
      const right = Math.max(p1.x, previewPoint.x);
      const spanY = p1.y - previewPoint.y;
      return (
        <g data-testid="drawing-preview-fib">
          {PREVIEW_FIB_RATIOS.map((ratio) => {
            const y = previewPoint.y + spanY * ratio;
            const pct = `${(ratio * 100).toFixed(1).replace(/\.0$/, "").replace(".", ",")}%`;
            return (
              <g key={ratio}>
                <line
                  x1={left}
                  y1={y}
                  x2={Math.max(left + 40, right)}
                  y2={y}
                  stroke="var(--color-accent)"
                  strokeWidth={1}
                  strokeDasharray="3 3"
                  opacity={0.75}
                />
                <text x={left + 4} y={y - 3} fontSize={9.5} fill="var(--text-secondary)">
                  {pct}
                </text>
              </g>
            );
          })}
        </g>
      );
    }
    return null;
  };

  if (drawableAnnotations.length === 0 && !activeTool) {
    return null;
  }

  return (
    <>
      <svg
        ref={svgRef}
        data-testid="chart-drawing-overlay"
        width={Math.max(1, containerWidth)}
        height={Math.max(1, containerHeight)}
        className="pointer-events-none absolute inset-0 z-[8] overflow-hidden"
      >
        {drawableAnnotations.map((item) => {
          const isSelected = selectedId === item.id;
          const dragging = dragState?.id === item.id ? dragState : null;
          let x1 = projectPoint.projectTime(item.ts_start);
          let y1 = projectPoint.projectPrice(item.price);
          let x2 = projectPoint.projectTime(item.ts_end);
          let y2 = projectPoint.projectPrice(item.price_end);
          if (dragging?.handle === "start") {
            x1 = dragging.x;
            y1 = dragging.y;
          } else if (dragging?.handle === "end") {
            x2 = dragging.x;
            y2 = dragging.y;
          }
          if (x1 === null || y1 === null || x2 === null || y2 === null) {
            return null;
          }
          const stroke = COLOR_STROKE[item.color] ?? "var(--color-accent)";
          const fill = COLOR_FILL[item.color] ?? "var(--color-accent-tint)";
          const dash = dashArray(item.style);
          const pointerClass = interactive ? "pointer-events-auto cursor-pointer" : "pointer-events-none";
          const selectSelf = (event: React.MouseEvent<SVGElement>) => {
            if (!interactive) return;
            event.stopPropagation();
            onSelect(item.id);
          };

          if (item.type === "trendline" || item.type === "ray") {
            let lineX2 = x2;
            let lineY2 = y2;
            if (item.type === "ray" && x2 !== x1) {
              const targetX = containerWidth;
              const slope = (y2 - y1) / (x2 - x1);
              lineX2 = targetX;
              lineY2 = y1 + slope * (targetX - x1);
            }
            return (
              <g key={item.id} data-testid={`drawing-shape-${item.id}`} data-annotation-id={item.id} data-annotation-anchors={JSON.stringify(item)} data-shape-type={item.type}>
                <line
                  x1={x1}
                  y1={y1}
                  x2={lineX2}
                  y2={lineY2}
                  stroke="transparent"
                  strokeWidth={10}
                  className={pointerClass}
                  onClick={selectSelf}
                />
                <line
                  x1={x1}
                  y1={y1}
                  x2={lineX2}
                  y2={lineY2}
                  stroke={stroke}
                  strokeWidth={isSelected ? 2 : 1.5}
                  strokeDasharray={dash}
                />
                {isSelected && !item.locked && interactive && (
                  <>
                    <circle
                      cx={x1}
                      cy={y1}
                      r={5}
                      fill="var(--bg-surface)"
                      stroke={stroke}
                      strokeWidth={1.5}
                      data-testid={`drawing-handle-start-${item.id}`}
                      className="pointer-events-auto cursor-move"
                      onPointerDown={(e) => beginAnchorDrag(item, "start", e)}
                      onPointerMove={moveAnchorDrag}
                      onPointerUp={(e) => endAnchorDrag(item, e)}
                    />
                    <circle
                      cx={x2}
                      cy={y2}
                      r={5}
                      fill="var(--bg-surface)"
                      stroke={stroke}
                      strokeWidth={1.5}
                      data-testid={`drawing-handle-end-${item.id}`}
                      className="pointer-events-auto cursor-move"
                      onPointerDown={(e) => beginAnchorDrag(item, "end", e)}
                      onPointerMove={moveAnchorDrag}
                      onPointerUp={(e) => endAnchorDrag(item, e)}
                    />
                  </>
                )}
              </g>
            );
          }

          if (item.type === "rectangle") {
            const left = Math.min(x1, x2);
            const top = Math.min(y1, y2);
            const width = Math.max(2, Math.abs(x2 - x1));
            const height = Math.max(2, Math.abs(y2 - y1));
            return (
              <g key={item.id} data-testid={`drawing-shape-${item.id}`} data-annotation-id={item.id} data-annotation-anchors={JSON.stringify(item)} data-shape-type="rectangle">
                <rect
                  x={left}
                  y={top}
                  width={width}
                  height={height}
                  fill={fill}
                  stroke={stroke}
                  strokeWidth={isSelected ? 1.8 : 1.2}
                  strokeDasharray={dash}
                  className={pointerClass}
                  onClick={selectSelf}
                />
                {isSelected && !item.locked && interactive && (
                  <>
                    <circle
                      cx={x1}
                      cy={y1}
                      r={5}
                      fill="var(--bg-surface)"
                      stroke={stroke}
                      strokeWidth={1.5}
                      data-testid={`drawing-handle-start-${item.id}`}
                      className="pointer-events-auto cursor-nwse-resize"
                      onPointerDown={(e) => beginAnchorDrag(item, "start", e)}
                      onPointerMove={moveAnchorDrag}
                      onPointerUp={(e) => endAnchorDrag(item, e)}
                    />
                    <circle
                      cx={x2}
                      cy={y2}
                      r={5}
                      fill="var(--bg-surface)"
                      stroke={stroke}
                      strokeWidth={1.5}
                      data-testid={`drawing-handle-end-${item.id}`}
                      className="pointer-events-auto cursor-nwse-resize"
                      onPointerDown={(e) => beginAnchorDrag(item, "end", e)}
                      onPointerMove={moveAnchorDrag}
                      onPointerUp={(e) => endAnchorDrag(item, e)}
                    />
                  </>
                )}
              </g>
            );
          }

          if (item.type === "parallel_channel") {
            let cy1 = projectPoint.projectPrice(item.channel_price_start ?? item.price_channel);
            let cy2 = projectPoint.projectPrice(item.channel_price_end ?? item.price_channel);
            const chX = projectPoint.projectTime(item.ts_channel ?? item.ts_start) ?? x1;
            const chY = projectPoint.projectPrice(item.price_channel);
            if (dragging?.handle === "channel") {
              const offset = dragging.y - y1;
              cy1 = y1 + offset;
              cy2 = y2 + offset;
            }
            if (cy1 === null || cy2 === null) return null;
            return (
              <g
                key={item.id}
                data-testid={`drawing-shape-${item.id}`} data-annotation-id={item.id} data-annotation-anchors={JSON.stringify(item)}
                data-shape-type="parallel_channel"
              >
                <polygon
                  points={`${x1},${y1} ${x2},${y2} ${x2},${cy2} ${x1},${cy1}`}
                  fill={fill}
                  className={pointerClass}
                  onClick={selectSelf}
                />
                <line
                  x1={x1}
                  y1={y1}
                  x2={x2}
                  y2={y2}
                  stroke={stroke}
                  strokeWidth={isSelected ? 2 : 1.5}
                  strokeDasharray={dash}
                />
                <line
                  x1={x1}
                  y1={cy1}
                  x2={x2}
                  y2={cy2}
                  stroke={stroke}
                  strokeWidth={isSelected ? 2 : 1.5}
                  strokeDasharray={dash}
                />
                {isSelected && !item.locked && interactive && (
                  <>
                    <circle
                      cx={x1}
                      cy={y1}
                      r={5}
                      fill="var(--bg-surface)"
                      stroke={stroke}
                      strokeWidth={1.5}
                      data-testid={`drawing-handle-start-${item.id}`}
                      className="pointer-events-auto cursor-move"
                      onPointerDown={(e) => beginAnchorDrag(item, "start", e)}
                      onPointerMove={moveAnchorDrag}
                      onPointerUp={(e) => endAnchorDrag(item, e)}
                    />
                    <circle
                      cx={x2}
                      cy={y2}
                      r={5}
                      fill="var(--bg-surface)"
                      stroke={stroke}
                      strokeWidth={1.5}
                      data-testid={`drawing-handle-end-${item.id}`}
                      className="pointer-events-auto cursor-move"
                      onPointerDown={(e) => beginAnchorDrag(item, "end", e)}
                      onPointerMove={moveAnchorDrag}
                      onPointerUp={(e) => endAnchorDrag(item, e)}
                    />
                    <circle
                      cx={chX}
                      cy={dragging?.handle === "channel" ? dragging.y : (chY ?? cy1)}
                      r={5}
                      fill="var(--bg-surface)"
                      stroke={stroke}
                      strokeWidth={1.5}
                      data-testid={`drawing-handle-channel-${item.id}`}
                      className="pointer-events-auto cursor-ns-resize"
                      onPointerDown={(e) => beginAnchorDrag(item, "channel", e)}
                      onPointerMove={moveAnchorDrag}
                      onPointerUp={(e) => endAnchorDrag(item, e)}
                    />
                  </>
                )}
              </g>
            );
          }

          if (item.type === "fib_retracement") {
            const left = Math.min(x1, x2);
            const right = Math.max(left + 80, Math.max(x1, x2));
            // Strictly render server-computed Decimal Fibonacci levels (zero TS math).
            const levels = item.levels ?? [];
            return (
              <g
                key={item.id}
                data-testid={`drawing-shape-${item.id}`} data-annotation-id={item.id} data-annotation-anchors={JSON.stringify(item)}
                data-shape-type="fib_retracement"
              >
                <line
                  x1={x1}
                  y1={y1}
                  x2={x2}
                  y2={y2}
                  stroke={stroke}
                  strokeWidth={1}
                  strokeDasharray="3 3"
                  opacity={0.5}
                />
                {levels.map((level) => {
                  const ly = projectPoint.projectPrice(level.price);
                  if (ly === null) return null;
                  const ratioLabel = formatRatioPercent(level.ratio);
                  const priceLabel = formatPrice(level.price);
                  const isGolden = level.ratio === "0.618" || level.ratio === "0.5";
                  return (
                    <g key={level.ratio} data-testid={`fib-level-${item.id}-${level.ratio}`}>
                      <line
                        x1={left}
                        y1={ly}
                        x2={right}
                        y2={ly}
                        stroke="transparent"
                        strokeWidth={8}
                        className={pointerClass}
                        onClick={selectSelf}
                      />
                      <line
                        x1={left}
                        y1={ly}
                        x2={right}
                        y2={ly}
                        stroke={isGolden ? "var(--color-warn)" : stroke}
                        strokeWidth={isSelected ? 1.5 : 1}
                        opacity={isGolden ? 0.9 : 0.72}
                      />
                      <text
                        x={left + 4}
                        y={ly - 3}
                        fontSize={10}
                        fill="var(--text-primary)"
                        style={{
                          fontFamily: "var(--font-sans)",
                          fontVariantNumeric: "tabular-nums",
                        }}
                      >
                        {`${ratioLabel} · ${priceLabel}`}
                      </text>
                    </g>
                  );
                })}
                {isSelected && !item.locked && interactive && (
                  <>
                    <circle
                      cx={x1}
                      cy={y1}
                      r={5}
                      fill="var(--bg-surface)"
                      stroke={stroke}
                      strokeWidth={1.5}
                      data-testid={`drawing-handle-start-${item.id}`}
                      className="pointer-events-auto cursor-move"
                      onPointerDown={(e) => beginAnchorDrag(item, "start", e)}
                      onPointerMove={moveAnchorDrag}
                      onPointerUp={(e) => endAnchorDrag(item, e)}
                    />
                    <circle
                      cx={x2}
                      cy={y2}
                      r={5}
                      fill="var(--bg-surface)"
                      stroke={stroke}
                      strokeWidth={1.5}
                      data-testid={`drawing-handle-end-${item.id}`}
                      className="pointer-events-auto cursor-move"
                      onPointerDown={(e) => beginAnchorDrag(item, "end", e)}
                      onPointerMove={moveAnchorDrag}
                      onPointerUp={(e) => endAnchorDrag(item, e)}
                    />
                  </>
                )}
              </g>
            );
          }

          return null;
        })}
        {renderPreview()}
      </svg>

      {selectedAnnotation && interactive && !activeTool && (
        <div
          data-testid="drawing-selection-bar"
          className="absolute bottom-2 left-1/2 z-30 -translate-x-1/2 flex items-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)]/95 px-2 py-1 text-[10.5px] text-[var(--text-primary)] shadow-lg backdrop-blur-sm"
        >
          <span className="text-[var(--text-secondary)]">
            {selectedAnnotation.label || selectedAnnotation.type}
          </span>
          <button
            type="button"
            data-testid="drawing-toggle-lock-btn"
            aria-label={selectedAnnotation.locked ? "Разблокировать фигуру" : "Заблокировать фигуру"}
            onClick={() =>
              void onPatch(selectedAnnotation.id, { locked: !selectedAnnotation.locked })
            }
            className="h-5 w-5 rounded hover:bg-white/[0.08] flex items-center justify-center cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
          >
            {selectedAnnotation.locked ? (
              <Lock className="h-3 w-3" strokeWidth={1.5} />
            ) : (
              <Unlock className="h-3 w-3" strokeWidth={1.5} />
            )}
          </button>
          <button
            type="button"
            data-testid="drawing-delete-btn"
            aria-label="Удалить фигуру"
            onClick={() => void onDelete(selectedAnnotation.id)}
            className="h-5 w-5 rounded hover:bg-[var(--color-down-tint)] flex items-center justify-center cursor-pointer text-[var(--text-secondary)] hover:text-[var(--color-down)]"
          >
            <Trash2 className="h-3 w-3" strokeWidth={1.5} />
          </button>
        </div>
      )}
    </>
  );
}
