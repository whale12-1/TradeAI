import { useMemo, useState } from "react";
import { formatPrice } from "../../lib/format";
import type { AiTone, ChartSpecPayload } from "../../types/aiWorkspace";

function strokeForTone(tone?: AiTone): string {
  switch (tone) {
    case "positive":
      return "var(--color-up)";
    case "negative":
      return "var(--color-down)";
    case "warning":
      return "var(--color-warn)";
    case "neutral":
      return "var(--text-secondary)";
    default:
      return "var(--color-accent)";
  }
}

export function AiWidgetChartSvg({
  spec,
  widgetId,
}: {
  spec: ChartSpecPayload;
  widgetId: string;
}) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const geometry = useMemo(() => {
    const width = 460;
    const height = 200;
    const padL = 52;
    const padR = 14;
    const padT = 14;
    const padB = 30;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;

    const allSeries = Array.isArray(spec.series) ? spec.series : [];
    const maxLen = Math.max(1, ...allSeries.map((s) => s.points.length));
    const labels: string[] = allSeries[0]?.points.map((p) => p.x) ?? [];

    const yValues: number[] = [];
    for (const s of allSeries) {
      for (const pt of s.points) {
        const n = Number(pt.y);
        if (Number.isFinite(n)) yValues.push(n);
      }
    }
    const minY = yValues.length > 0 ? Math.min(...yValues) : 0;
    const maxY = yValues.length > 0 ? Math.max(...yValues) : 1;
    const span = maxY - minY || 1;
    const xOf = (idx: number) =>
      maxLen <= 1 ? padL + plotW / 2 : padL + (idx / (maxLen - 1)) * plotW;
    const yOf = (val: number) => padT + plotH - ((val - minY) / span) * plotH;

    const rawMinStr =
      allSeries
        .flatMap((s) => s.points)
        .find((p) => Number(p.y) === minY)?.y ?? String(minY);
    const rawMaxStr =
      allSeries
        .flatMap((s) => s.points)
        .find((p) => Number(p.y) === maxY)?.y ?? String(maxY);

    return {
      width,
      height,
      padL,
      padR,
      padT,
      padB,
      plotW,
      plotH,
      maxLen,
      labels,
      minY,
      maxY,
      rawMinStr,
      rawMaxStr,
      xOf,
      yOf,
      allSeries,
    };
  }, [spec]);

  if (geometry.allSeries.length === 0) {
    return <div className="text-[11px] text-[var(--text-muted)]">Нет точек для графика.</div>;
  }

  return (
    <div data-testid={`ai-widget-chart-${widgetId}`} className="space-y-1.5">
      <div className="relative w-full">
        <svg
          viewBox={`0 0 ${geometry.width} ${geometry.height}`}
          className="w-full h-44 select-none overflow-visible"
          role="img"
          aria-label={spec.y_label || "AI Chart"}
        >
          {/* Horizontal grid lines */}
          <line
            x1={geometry.padL}
            y1={geometry.padT}
            x2={geometry.width - geometry.padR}
            y2={geometry.padT}
            stroke="rgba(255,255,255,0.06)"
          />
          <line
            x1={geometry.padL}
            y1={geometry.padT + geometry.plotH / 2}
            x2={geometry.width - geometry.padR}
            y2={geometry.padT + geometry.plotH / 2}
            stroke="rgba(255,255,255,0.05)"
            strokeDasharray="3 3"
          />
          <line
            x1={geometry.padL}
            y1={geometry.padT + geometry.plotH}
            x2={geometry.width - geometry.padR}
            y2={geometry.padT + geometry.plotH}
            stroke="rgba(255,255,255,0.12)"
          />

          {/* Y axis labels formatted with Russian comma locale */}
          <text
            x={geometry.padL - 6}
            y={geometry.padT + 4}
            textAnchor="end"
            fontSize="9"
            fill="#A1A1AA"
            className="font-num"
          >
            {formatPrice(geometry.rawMaxStr)}
          </text>
          <text
            x={geometry.padL - 6}
            y={geometry.padT + geometry.plotH}
            textAnchor="end"
            fontSize="9"
            fill="#A1A1AA"
            className="font-num"
          >
            {formatPrice(geometry.rawMinStr)}
          </text>

          {/* Series geometry */}
          {geometry.allSeries.map((series, sIdx) => {
            const color = strokeForTone(series.tone);
            const coords = series.points.map((pt, idx) => ({
              x: geometry.xOf(idx),
              y: geometry.yOf(Number.isFinite(Number(pt.y)) ? Number(pt.y) : geometry.minY),
              rawX: pt.x,
              rawY: pt.y,
            }));

            if (spec.chart_type === "bar") {
              const groupW = Math.max(4, (geometry.plotW / Math.max(geometry.maxLen, 1)) * 0.7);
              const barW = Math.max(2, groupW / Math.max(geometry.allSeries.length, 1));
              return (
                <g key={sIdx}>
                  {coords.map((c, idx) => {
                    const barH = Math.max(1, geometry.padT + geometry.plotH - c.y);
                    const offset = (sIdx - (geometry.allSeries.length - 1) / 2) * barW;
                    return (
                      <rect
                        key={idx}
                        x={c.x + offset - barW / 2}
                        y={c.y}
                        width={barW}
                        height={barH}
                        rx={1.5}
                        fill={color}
                        fillOpacity={hoverIdx === idx ? 0.95 : 0.75}
                        onMouseEnter={() => setHoverIdx(idx)}
                        onMouseLeave={() => setHoverIdx(null)}
                      />
                    );
                  })}
                </g>
              );
            }

            if (spec.chart_type === "scatter") {
              return (
                <g key={sIdx}>
                  {coords.map((c, idx) => (
                    <circle
                      key={idx}
                      cx={c.x}
                      cy={c.y}
                      r={hoverIdx === idx ? 4.5 : 3}
                      fill={color}
                      onMouseEnter={() => setHoverIdx(idx)}
                      onMouseLeave={() => setHoverIdx(null)}
                    />
                  ))}
                </g>
              );
            }

            const linePath = coords
              .map((c, idx) => `${idx === 0 ? "M" : "L"}${c.x.toFixed(1)},${c.y.toFixed(1)}`)
              .join(" ");
            const areaPath =
              coords.length > 0
                ? `${linePath} L${coords[coords.length - 1]!.x.toFixed(1)},${(geometry.padT + geometry.plotH).toFixed(1)} L${coords[0]!.x.toFixed(1)},${(geometry.padT + geometry.plotH).toFixed(1)} Z`
                : "";

            return (
              <g key={sIdx}>
                {spec.chart_type === "area" && areaPath && (
                  <path d={areaPath} fill={color} fillOpacity={0.14} />
                )}
                {linePath && (
                  <path
                    d={linePath}
                    fill="none"
                    stroke={color}
                    strokeWidth={1.75}
                    strokeLinejoin="round"
                    strokeLinecap="round"
                  />
                )}
                {coords.map((c, idx) => (
                  <circle
                    key={idx}
                    cx={c.x}
                    cy={c.y}
                    r={hoverIdx === idx ? 3.5 : 2}
                    fill={color}
                    fillOpacity={hoverIdx === idx ? 1 : 0.01}
                    onMouseEnter={() => setHoverIdx(idx)}
                    onMouseLeave={() => setHoverIdx(null)}
                  />
                ))}
              </g>
            );
          })}

          {/* X-axis start/end labels */}
          {geometry.labels.length > 0 && (
            <>
              <text
                x={geometry.padL}
                y={geometry.height - 8}
                textAnchor="start"
                fontSize="9"
                fill="#71717A"
              >
                {geometry.labels[0]}
              </text>
              {geometry.labels.length > 1 && (
                <text
                  x={geometry.width - geometry.padR}
                  y={geometry.height - 8}
                  textAnchor="end"
                  fontSize="9"
                  fill="#71717A"
                >
                  {geometry.labels[geometry.labels.length - 1]}
                </text>
              )}
            </>
          )}
        </svg>

        {hoverIdx !== null && geometry.labels[hoverIdx] !== undefined && (
          <div className="pointer-events-none absolute top-1 right-1 rounded-md border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-2 py-1 text-[9.5px] shadow-lg">
            <div className="font-medium text-[var(--text-primary)]">
              {geometry.labels[hoverIdx]}
            </div>
            {geometry.allSeries.map((s, idx) => {
              const pt = s.points[hoverIdx];
              if (!pt) return null;
              return (
                <div key={idx} className="flex items-center gap-1.5 font-num tabular-nums">
                  <span
                    className="h-1.5 w-1.5 rounded-full"
                    style={{ backgroundColor: strokeForTone(s.tone) }}
                  />
                  <span className="text-[var(--text-secondary)]">{s.name}:</span>
                  <span className="text-[var(--text-primary)]">{formatPrice(pt.y)}</span>
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-[9.5px] text-[var(--text-muted)]">
        <div className="flex flex-wrap items-center gap-2">
          {geometry.allSeries.map((s, idx) => (
            <span key={idx} className="inline-flex items-center gap-1">
              <span
                className="h-1.5 w-1.5 rounded-full"
                style={{ backgroundColor: strokeForTone(s.tone) }}
              />
              <span>{s.name}</span>
            </span>
          ))}
        </div>
        {(spec.x_label || spec.y_label) && (
          <span>
            {spec.y_label}
            {spec.y_label && spec.x_label ? " / " : ""}
            {spec.x_label}
          </span>
        )}
      </div>
    </div>
  );
}
