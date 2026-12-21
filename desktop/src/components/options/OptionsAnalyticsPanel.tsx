import { formatPrice } from "../../lib/format";
import type { OptionSmilePoint, OptionStrategyAnalysis } from "../../types/options";

export interface OptionsAnalyticsPanelProps {
  smile: OptionSmilePoint[];
  underlyingPrice: string | null;
  analysis: OptionStrategyAnalysis | null;
  ivShiftPct: number;
  onIvShiftChange: (nextShift: number) => void;
}

const CHART_W = 460;
const CHART_H = 165;
const PAD_L = 44;
const PAD_R = 14;
const PAD_T = 14;
const PAD_B = 24;

function buildPolyline(points: Array<[number, number]>): string {
  return points.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
}

export function OptionsAnalyticsPanel({
  smile,
  underlyingPrice,
  analysis,
  ivShiftPct,
  onIvShiftChange,
}: OptionsAnalyticsPanelProps) {
  const innerW = CHART_W - PAD_L - PAD_R;
  const innerH = CHART_H - PAD_T - PAD_B;

  const renderSmileChart = () => {
    const valid = smile
      .map((pt) => ({
        x: Number(pt.strike),
        iv: Number(pt.iv_pct),
        callIv: pt.call_iv_pct != null ? Number(pt.call_iv_pct) : null,
        putIv: pt.put_iv_pct != null ? Number(pt.put_iv_pct) : null,
      }))
      .filter((pt) => Number.isFinite(pt.x) && Number.isFinite(pt.iv));

    if (valid.length < 2) {
      return (
        <div className="h-[165px] flex items-center justify-center text-[11px] text-[var(--text-muted)]">
          Недостаточно страйков для построения улыбки IV.
        </div>
      );
    }

    const xs = valid.map((p) => p.x);
    const ys = valid.flatMap((p) => [p.iv, p.callIv ?? p.iv, p.putIv ?? p.iv]);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.max(0, Math.min(...ys) - 2);
    const maxY = Math.max(...ys) + 2;
    const spanX = Math.max(1e-6, maxX - minX);
    const spanY = Math.max(1e-6, maxY - minY);

    const sx = (v: number) => PAD_L + ((v - minX) / spanX) * innerW;
    const sy = (v: number) => PAD_T + innerH - ((v - minY) / spanY) * innerH;

    const mainLine = buildPolyline(valid.map((p) => [sx(p.x), sy(p.iv)]));
    const callPts = valid
      .filter((p): p is typeof p & { callIv: number } => p.callIv != null)
      .map((p) => [sx(p.x), sy(p.callIv)] as [number, number]);
    const putPts = valid
      .filter((p): p is typeof p & { putIv: number } => p.putIv != null)
      .map((p) => [sx(p.x), sy(p.putIv)] as [number, number]);

    const uNum = underlyingPrice != null ? Number(underlyingPrice) : null;
    const uX = uNum != null && uNum >= minX && uNum <= maxX ? sx(uNum) : null;

    return (
      <svg
        data-testid="iv-smile-svg"
        viewBox={`0 0 ${CHART_W} ${CHART_H}`}
        className="w-full h-[165px] block select-none"
      >
        {[0, 0.5, 1].map((t) => {
          const yVal = minY + t * spanY;
          const yPos = sy(yVal);
          return (
            <g key={t}>
              <line
                x1={PAD_L}
                y1={yPos}
                x2={CHART_W - PAD_R}
                y2={yPos}
                stroke="rgba(255,255,255,0.06)"
                strokeWidth="1"
              />
              <text
                x={PAD_L - 6}
                y={yPos + 3}
                textAnchor="end"
                fontSize="9"
                fill="#71717A"
              >
                {yVal.toFixed(0)}%
              </text>
            </g>
          );
        })}
        {uX != null && (
          <line
            x1={uX}
            y1={PAD_T}
            x2={uX}
            y2={CHART_H - PAD_B}
            stroke="#3B82F6"
            strokeDasharray="3 3"
            strokeWidth="1"
          />
        )}
        {callPts.length > 1 && (
          <polyline
            fill="none"
            stroke="rgba(34,197,94,0.45)"
            strokeWidth="1"
            points={buildPolyline(callPts)}
          />
        )}
        {putPts.length > 1 && (
          <polyline
            fill="none"
            stroke="rgba(239,68,68,0.45)"
            strokeWidth="1"
            points={buildPolyline(putPts)}
          />
        )}
        <polyline fill="none" stroke="#FAFAFA" strokeWidth="1.75" points={mainLine} />
        <text x={PAD_L} y={CHART_H - 6} fontSize="9" fill="#71717A">
          {formatPrice(String(minX))}
        </text>
        <text x={CHART_W - PAD_R} y={CHART_H - 6} textAnchor="end" fontSize="9" fill="#71717A">
          {formatPrice(String(maxX))}
        </text>
      </svg>
    );
  };

  const renderPayoffChart = () => {
    const curve = analysis?.payoff_curve ?? [];
    if (!analysis || curve.length < 2) {
      return (
        <div className="h-[165px] flex items-center justify-center text-[11px] text-[var(--text-muted)]">
          Добавьте ноги или выберите пресет стратегии для графика P&amp;L.
        </div>
      );
    }

    const pts = curve.map((p) => ({
      x: Number(p.underlying_price),
      exp: Number(p.expiry_pnl_rub),
      t0: Number(p.t0_pnl_rub),
      half: Number(p.half_life_pnl_rub),
    }));
    const xs = pts.map((p) => p.x);
    const ys = pts.flatMap((p) => [p.exp, p.t0, p.half, 0]);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const rawMinY = Math.min(...ys);
    const rawMaxY = Math.max(...ys);
    const padY = Math.max(100, (rawMaxY - rawMinY) * 0.12);
    const minY = rawMinY - padY;
    const maxY = rawMaxY + padY;
    const spanX = Math.max(1e-6, maxX - minX);
    const spanY = Math.max(1e-6, maxY - minY);

    const sx = (v: number) => PAD_L + ((v - minX) / spanX) * innerW;
    const sy = (v: number) => PAD_T + innerH - ((v - minY) / spanY) * innerH;
    const zeroY = sy(0);

    const expLine = buildPolyline(pts.map((p) => [sx(p.x), sy(p.exp)]));
    const t0Line = buildPolyline(pts.map((p) => [sx(p.x), sy(p.t0)]));
    const halfLine = buildPolyline(pts.map((p) => [sx(p.x), sy(p.half)]));
    const uX = sx(Number(analysis.underlying_price));

    const firstPt = pts[0];
    const lastPt = pts[pts.length - 1];
    const areaPath =
      firstPt && lastPt
        ? `M ${sx(firstPt.x).toFixed(1)},${zeroY.toFixed(1)} L ${pts
            .map((p) => `${sx(p.x).toFixed(1)},${sy(p.exp).toFixed(1)}`)
            .join(" L ")} L ${sx(lastPt.x).toFixed(1)},${zeroY.toFixed(1)} Z`
        : "";

    return (
      <svg
        data-testid="payoff-profile-svg"
        viewBox={`0 0 ${CHART_W} ${CHART_H}`}
        className="w-full h-[165px] block select-none"
      >
        <defs>
          <clipPath id="opt-payoff-pos">
            <rect x={PAD_L} y={PAD_T} width={innerW} height={Math.max(0, zeroY - PAD_T)} />
          </clipPath>
          <clipPath id="opt-payoff-neg">
            <rect
              x={PAD_L}
              y={zeroY}
              width={innerW}
              height={Math.max(0, PAD_T + innerH - zeroY)}
            />
          </clipPath>
        </defs>

        <line
          x1={PAD_L}
          y1={zeroY}
          x2={CHART_W - PAD_R}
          y2={zeroY}
          stroke="rgba(255,255,255,0.22)"
          strokeWidth="1"
        />
        <line
          x1={uX}
          y1={PAD_T}
          x2={uX}
          y2={CHART_H - PAD_B}
          stroke="#3B82F6"
          strokeDasharray="3 3"
          strokeWidth="1"
        />
        <path d={areaPath} fill="rgba(34,197,94,0.16)" clipPath="url(#opt-payoff-pos)" />
        <path d={areaPath} fill="rgba(239,68,68,0.16)" clipPath="url(#opt-payoff-neg)" />

        <polyline
          fill="none"
          stroke="rgba(245,158,11,0.55)"
          strokeDasharray="2 3"
          strokeWidth="1"
          points={halfLine}
        />
        <polyline
          fill="none"
          stroke="#3B82F6"
          strokeDasharray="4 3"
          strokeWidth="1.4"
          points={t0Line}
        />
        <polyline fill="none" stroke="#FAFAFA" strokeWidth="1.75" points={expLine} />

        {analysis.breakevens.map((be) => {
          const beX = sx(Number(be));
          return (
            <circle
              key={be}
              cx={beX}
              cy={zeroY}
              r="3"
              fill="#F59E0B"
              stroke="#09090B"
              strokeWidth="1"
            />
          );
        })}

        <text x={PAD_L - 6} y={PAD_T + 8} textAnchor="end" fontSize="9" fill="#22C55E">
          {formatPrice(String(Math.round(rawMaxY)))}
        </text>
        <text x={PAD_L - 6} y={zeroY + 3} textAnchor="end" fontSize="9" fill="#71717A">
          0
        </text>
        <text x={PAD_L - 6} y={CHART_H - PAD_B} textAnchor="end" fontSize="9" fill="#EF4444">
          {formatPrice(String(Math.round(rawMinY)))}
        </text>
        <text x={PAD_L} y={CHART_H - 6} fontSize="9" fill="#71717A">
          {formatPrice(String(Math.round(minX)))}
        </text>
        <text x={CHART_W - PAD_R} y={CHART_H - 6} textAnchor="end" fontSize="9" fill="#71717A">
          {formatPrice(String(Math.round(maxX)))}
        </text>
      </svg>
    );
  };

  return (
    <div
      data-testid="options-analytics-panel"
      className="flex flex-col border-b border-[var(--border-subtle)] bg-[var(--bg-canvas)]"
    >
      <div className="border-b border-[var(--border-subtle)] px-3 py-2">
        <div className="flex items-center justify-between mb-1">
          <span className="text-[11px] font-medium text-[var(--text-primary)]">
            Улыбка волатильности (IV Smile)
          </span>
          <div className="flex items-center gap-2 text-[10px] text-[var(--text-muted)]">
            <span className="inline-flex items-center gap-1">
              <span className="w-2 h-0.5 bg-[#22C55E] inline-block" /> Call
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="w-2 h-0.5 bg-[#EF4444] inline-block" /> Put
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="w-2 h-0.5 bg-[#FAFAFA] inline-block" /> Итого
            </span>
          </div>
        </div>
        {renderSmileChart()}
      </div>

      <div className="px-3 py-2">
        <div className="flex items-center justify-between gap-2 mb-1">
          <span className="text-[11px] font-medium text-[var(--text-primary)]">
            Профиль P&amp;L (Экспирация / T+0 / T/2)
          </span>
          <label className="inline-flex items-center gap-2 text-[10px] text-[var(--text-secondary)] font-num">
            <span>
              Сдвиг IV: {ivShiftPct > 0 ? `+${ivShiftPct}` : ivShiftPct}%
            </span>
            <input
              data-testid="iv-shift-slider"
              type="range"
              min={-10}
              max={20}
              step={1}
              value={ivShiftPct}
              onChange={(e) => onIvShiftChange(Number(e.target.value))}
              className="w-24 accent-[#3B82F6]"
            />
          </label>
        </div>
        {renderPayoffChart()}
        <div className="flex items-center justify-between text-[10px] text-[var(--text-muted)] mt-1">
          <div className="flex items-center gap-3">
            <span className="inline-flex items-center gap-1">
              <span className="w-2.5 h-0.5 bg-[#FAFAFA] inline-block" /> Экспирация
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="w-2.5 h-0.5 bg-[#3B82F6] inline-block" /> T+0 (Black-76)
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="w-2.5 h-0.5 bg-[#F59E0B] inline-block" /> T/2
            </span>
          </div>
          {analysis && analysis.breakevens.length > 0 && (
            <span className="font-num text-[var(--text-secondary)]">
              BE: {analysis.breakevens.map((b) => formatPrice(b)).join(" / ")}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
