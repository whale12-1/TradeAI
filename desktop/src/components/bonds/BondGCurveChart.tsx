import { useMemo, useState, type JSX } from "react";
import { RefreshCw } from "lucide-react";
import { formatPercent, toChartNumber } from "../../lib/format";
import type { GCurveBondPoint, GCurveResponse } from "../../types/api";
import { Badge, Button } from "../ui";

export interface BondGCurveChartProps {
  data: GCurveResponse | null;
  loading?: boolean;
  selectedSecid?: string | null;
  onSelectBond: (secid: string) => void;
  onRefresh?: () => void;
}

const SVG_W = 680;
const SVG_H = 190;
const PAD_L = 44;
const PAD_R = 18;
const PAD_T = 16;
const PAD_B = 28;

function formatSpreadRu(bps: number): string {
  if (bps > 0) return `+${bps} б.п.`;
  if (bps < 0) return `−${Math.abs(bps)} б.п.`;
  return "0 б.п.";
}

function sourceLabelRu(src: GCurveResponse["source"]): string {
  if (src === "moex_zcyc") return "MOEX ZCYC";
  if (src === "ofz_fit_fallback") return "ОФЗ-аппрокс.";
  return "Базовая кривая";
}

export function BondGCurveChart({
  data,
  loading = false,
  selectedSecid = null,
  onSelectBond,
  onRefresh,
}: BondGCurveChartProps): JSX.Element {
  const [hovered, setHovered] = useState<GCurveBondPoint | null>(null);

  const chart = useMemo(() => {
    const curvePts = (data?.points ?? [])
      .map((p) => ({ x: toChartNumber(p.tenor_years) ?? 0, y: toChartNumber(p.ytm_pct) ?? 0 }))
      .filter((p) => p.x > 0 && p.y > 0);
    const bondPts = (data?.bonds ?? [])
      .map((b) => ({
        raw: b,
        x: toChartNumber(b.duration_years) ?? 0,
        y: toChartNumber(b.ytm_pct) ?? 0,
      }))
      .filter((p) => p.x > 0 && p.y > 0);

    const curveYs = curvePts.map((p) => p.y);
    const curveMaxY = curveYs.length ? Math.max(...curveYs) : 20;
    const curveMinY = curveYs.length ? Math.min(...curveYs) : 12;
    const outlierCap = Math.max(40, curveMaxY * 2.2);
    const normalBondYs = bondPts.map((p) => p.y).filter((y) => y <= outlierCap);
    const allX = [...curvePts.map((p) => p.x), ...bondPts.map((p) => p.x)];
    const allY = [...curveYs, ...normalBondYs];
    const minX = 0;
    const maxX = Math.max(10, allX.length ? Math.ceil(Math.max(...allX)) : 15);
    const minY = allY.length ? Math.max(0, Math.floor(Math.min(...allY, curveMinY) - 1)) : 10;
    const rawMaxY = allY.length ? Math.ceil(Math.max(...allY, curveMaxY) + 1) : 24;
    const maxY = Math.max(minY + 4, rawMaxY);
    const spanX = Math.max(1, maxX - minX);
    const spanY = Math.max(1, maxY - minY);

    const mapX = (x: number) => PAD_L + ((x - minX) / spanX) * (SVG_W - PAD_L - PAD_R);
    const mapY = (y: number) => {
      const clamped = Math.min(maxY, Math.max(minY, y));
      return SVG_H - PAD_B - ((clamped - minY) / spanY) * (SVG_H - PAD_T - PAD_B);
    };

    const pathD = curvePts
      .sort((a, b) => a.x - b.x)
      .map((p, idx) => `${idx === 0 ? "M" : "L"}${mapX(p.x).toFixed(1)},${mapY(p.y).toFixed(1)}`)
      .join(" ");

    const rawStep = spanY / 5;
    const yStep =
      rawStep <= 1 ? 1 : rawStep <= 2 ? 2 : rawStep <= 5 ? 5 : rawStep <= 10 ? 10 : Math.ceil(rawStep / 5) * 5;
    const yTicks: number[] = [];
    for (let v = minY; v <= maxY && yTicks.length < 8; v += yStep) {
      yTicks.push(v);
    }
    const xTicks: number[] = [0, 2, 5, 8, 10, 12, 15].filter((v) => v <= maxX);

    return { curvePts, bondPts, pathD, mapX, mapY, yTicks, xTicks, maxY };
  }, [data]);

  return (
    <div
      data-testid="bond-gcurve-chart"
      className="shrink-0 border-b border-white/[0.07] bg-[#09090B] px-3 py-2"
    >
      <div className="flex items-center justify-between gap-2 mb-1.5">
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-[11px] font-semibold text-[#FAFAFA] whitespace-nowrap">
            Кривая доходности ОФЗ (G-Curve)
          </span>
          {data && (
            <Badge variant="neutral" className="text-[9.5px]">
              {sourceLabelRu(data.source)}
            </Badge>
          )}
          <span className="hidden sm:inline text-[10px] text-[#71717A] whitespace-nowrap">
            Зелёные точки: премия к кривой (G-spread &gt; 0)
          </span>
        </div>
        <div className="flex items-center gap-2">
          {hovered && (
            <span
              data-testid="gcurve-hover-tooltip"
              className="text-[10.5px] font-num text-[#FAFAFA] bg-[#18181B] border border-white/[0.1] rounded px-2 py-0.5 whitespace-nowrap"
            >
              {hovered.short_name} · YTM {formatPercent(hovered.ytm_pct, false, 2)} · Дюр.{" "}
              {hovered.duration_years.replace(".", ",")} л. ·{" "}
              <span className={hovered.g_spread_bps >= 0 ? "text-[#22C55E]" : "text-[#EF4444]"}>
                {formatSpreadRu(hovered.g_spread_bps)}
              </span>
            </span>
          )}
          {onRefresh && (
            <Button
              variant="ghost"
              size="xs"
              disabled={loading}
              onClick={onRefresh}
              data-testid="gcurve-refresh-btn"
              title="Обновить G-Curve"
            >
              <RefreshCw
                className={`h-3 w-3 ${loading ? "animate-spin" : ""}`}
                strokeWidth={1.5}
              />
            </Button>
          )}
        </div>
      </div>

      <div className="w-full overflow-hidden">
        <svg
          viewBox={`0 0 ${SVG_W} ${SVG_H}`}
          className="w-full h-[170px] block"
          role="img"
          aria-label="Кривая доходности ОФЗ G-Curve"
        >
          {/* Grid lines */}
          {chart.yTicks.map((t) => (
            <g key={`y-${t}`}>
              <line
                x1={PAD_L}
                x2={SVG_W - PAD_R}
                y1={chart.mapY(t)}
                y2={chart.mapY(t)}
                stroke="rgba(255,255,255,0.06)"
                strokeDasharray="3 3"
              />
              <text
                x={PAD_L - 6}
                y={chart.mapY(t) + 3}
                textAnchor="end"
                fill="#71717A"
                fontSize="9.5"
              >
                {t}%
              </text>
            </g>
          ))}
          {chart.xTicks.map((t) => (
            <text
              key={`x-${t}`}
              x={chart.mapX(t)}
              y={SVG_H - 8}
              textAnchor="middle"
              fill="#71717A"
              fontSize="9.5"
            >
              {t}л
            </text>
          ))}

          {/* G-Curve smooth line */}
          {chart.pathD && (
            <path
              d={chart.pathD}
              fill="none"
              stroke="#3B82F6"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              data-testid="gcurve-svg-line"
            />
          )}

          {/* Bond scatter dots */}
          {chart.bondPts.map(({ raw, x, y }) => {
            const isSel = raw.secid === selectedSecid;
            const isOutlier = y > chart.maxY;
            const fill =
              raw.g_spread_bps >= 50
                ? "#22C55E"
                : raw.g_spread_bps >= 0
                  ? "#F59E0B"
                  : "#EF4444";
            return (
              <circle
                key={raw.secid}
                cx={chart.mapX(x)}
                cy={chart.mapY(y)}
                r={isSel ? 6 : 4}
                fill={isOutlier ? "#09090B" : fill}
                fillOpacity={isSel ? 1 : 0.85}
                stroke={isSel ? "#FAFAFA" : isOutlier ? fill : "#09090B"}
                strokeWidth={isSel || isOutlier ? 2 : 1}
                className="cursor-pointer"
                data-testid={`gcurve-dot-${raw.secid}`}
                onMouseEnter={() => setHovered(raw)}
                onMouseLeave={() => setHovered(null)}
                onClick={() => onSelectBond(raw.secid)}
              />
            );
          })}
        </svg>
      </div>
    </div>
  );
}
