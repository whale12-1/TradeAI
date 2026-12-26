import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
  Filter,
  LayoutGrid,
  LineChart,
  Loader2,
  Paintbrush,
  ShoppingBag,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { applyAiArtifact } from "../../lib/aiOperatorApi";
import { formatPrice, formatRub } from "../../lib/format";
import type {
  AiActionArtifact,
  AiArtifactKind,
  AiOperatorApplyResponse,
} from "../../types/aiOperator";
import type { BrokerMode } from "../../types/api";

export interface AiArtifactCardProps {
  artifact: AiActionArtifact;
  brokerMode?: BrokerMode;
  onApplied?: (response: AiOperatorApplyResponse, artifact: AiActionArtifact) => void;
}

const KIND_LABELS: Record<AiArtifactKind, { badge: string; button: string }> = {
  screener_filter: {
    badge: "Фильтр скринера",
    button: "Применить на скринер",
  },
  screener_format_rule: {
    badge: "Подсветка",
    button: "Сохранить правило",
  },
  alert_draft: {
    badge: "Алерт",
    button: "Создать алерт",
  },
  chart_annotation_draft: {
    badge: "Разметка графика",
    button: "Нанести на график",
  },
  pocket_draft_bundle: {
    badge: "Корзина (DRAFT)",
    button: "Добавить в карман",
  },
  python_plugin_draft: {
    badge: "Python SDK плагин",
    button: "Сохранить плагин",
  },
  workspace_action: {
    badge: "Действие на доске",
    button: "Выполнить на доске",
  },
};

function KindIcon({ kind }: { kind: AiArtifactKind }) {
  const cls = "h-3.5 w-3.5 shrink-0";
  switch (kind) {
    case "screener_filter":
      return <Filter className={cls} strokeWidth={1.5} />;
    case "screener_format_rule":
      return <Paintbrush className={cls} strokeWidth={1.5} />;
    case "alert_draft":
      return <Bell className={cls} strokeWidth={1.5} />;
    case "chart_annotation_draft":
      return <LineChart className={cls} strokeWidth={1.5} />;
    case "pocket_draft_bundle":
      return <ShoppingBag className={cls} strokeWidth={1.5} />;
    case "python_plugin_draft":
      return <Code2 className={cls} strokeWidth={1.5} />;
    case "workspace_action":
      return <LayoutGrid className={cls} strokeWidth={1.5} />;
  }
}

function verdictPillClass(verdict: string): string {
  switch (verdict) {
    case "ALLOW":
      return "bg-[var(--color-up-tint)] text-[var(--color-up)]";
    case "WARN":
      return "bg-[var(--color-warn-tint)] text-[var(--color-warn)]";
    case "BLOCK":
      return "bg-[var(--color-down-tint)] text-[var(--color-down)]";
    default:
      return "bg-white/[0.06] text-[var(--text-secondary)]";
  }
}

function tonePillClass(tone: string): string {
  switch (tone) {
    case "positive":
      return "bg-[var(--color-up-tint)] text-[var(--color-up)]";
    case "negative":
      return "bg-[var(--color-down-tint)] text-[var(--color-down)]";
    case "warning":
      return "bg-[var(--color-warn-tint)] text-[var(--color-warn)]";
    case "accent":
      return "bg-[var(--color-accent-tint)] text-[var(--color-accent)]";
    default:
      return "bg-white/[0.06] text-[var(--text-secondary)]";
  }
}

export function AiArtifactCard({ artifact, brokerMode, onApplied }: AiArtifactCardProps) {
  const [busy, setBusy] = useState(false);
  const [appliedDetail, setAppliedDetail] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [codeExpanded, setCodeExpanded] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const meta = KIND_LABELS[artifact.kind];
  const isValid = artifact.validation_status === "VALID";
  const isReadonlyPocketBlocked =
    artifact.kind === "pocket_draft_bundle" && brokerMode === "tinvest_readonly";
  const applyDisabled = busy || !isValid || Boolean(appliedDetail) || isReadonlyPocketBlocked;

  const handleApply = async () => {
    if (applyDisabled) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setBusy(true);
    setErrorMsg(null);
    try {
      const response = await applyAiArtifact(
        {
          artifact,
          confirm: true,
          source: "manual",
        },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setAppliedDetail(response.detail);
      onApplied?.(response, artifact);
    } catch (err) {
      if (controller.signal.aborted) return;
      const isAbort =
        (err instanceof DOMException && err.name === "AbortError") ||
        (typeof err === "object" &&
          err !== null &&
          (err as { name?: string }).name === "AbortError");
      if (isAbort) return;
      setErrorMsg(err instanceof Error ? err.message : "Не удалось применить артефакт");
    } finally {
      if (!controller.signal.aborted) {
        setBusy(false);
      }
    }
  };

  const payload = artifact.payload ?? {};
  const pocketItems = Array.isArray(payload.items)
    ? (payload.items as Array<Record<string, unknown>>)
    : [];
  const riskPreview =
    payload.risk_preview && typeof payload.risk_preview === "object"
      ? (payload.risk_preview as Record<string, unknown>)
      : null;
  const anchors = Array.isArray(payload.anchors)
    ? (payload.anchors as Array<Record<string, unknown>>)
    : [];
  const pluginSource = typeof payload.source === "string" ? payload.source : "";
  const sandboxStatus =
    typeof payload.sandbox_status === "string" ? payload.sandbox_status : "UNKNOWN";
  const astValid = Boolean(payload.ast_valid);

  return (
    <div
      data-testid={`ai-artifact-card-${artifact.kind}`}
      className="rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-subtle)] p-2.5 space-y-2 text-[11px]"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-1.5 min-w-0 text-[var(--text-primary)] font-medium">
          <KindIcon kind={artifact.kind} />
          <span className="truncate">{artifact.title}</span>
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <span className="px-1.5 py-0.5 rounded text-[9.5px] bg-white/[0.06] text-[var(--text-secondary)]">
            {meta.badge}
          </span>
          <span
            data-testid={`ai-artifact-status-${artifact.artifact_id}`}
            className={`px-1.5 py-0.5 rounded text-[9.5px] font-medium flex items-center gap-0.5 ${
              isValid
                ? "bg-[var(--color-up-tint)] text-[var(--color-up)]"
                : "bg-[var(--color-down-tint)] text-[var(--color-down)]"
            }`}
          >
            {isValid ? (
              <CheckCircle2 className="h-2.5 w-2.5" strokeWidth={1.75} />
            ) : (
              <XCircle className="h-2.5 w-2.5" strokeWidth={1.75} />
            )}
            {artifact.validation_status}
          </span>
        </div>
      </div>

      <p className="text-[10.5px] text-[var(--text-secondary)] leading-snug">{artifact.summary}</p>

      {artifact.kind === "screener_filter" && typeof payload.expr === "string" && (
        <div className="rounded bg-[var(--bg-canvas)] px-2 py-1.5 font-mono text-[10.5px] text-[var(--text-primary)] break-all">
          {payload.expr}
        </div>
      )}

      {artifact.kind === "screener_format_rule" && (
        <div className="space-y-1">
          <div className="rounded bg-[var(--bg-canvas)] px-2 py-1.5 font-mono text-[10.5px] text-[var(--text-primary)] break-all">
            {String(payload.expr ?? "—")}
          </div>
          <div className="flex items-center gap-2 text-[10px] text-[var(--text-secondary)]">
            <span>Колонка: {String(payload.target_column ?? "*")}</span>
            <span className={`px-1.5 py-0.5 rounded ${tonePillClass(String(payload.tone ?? ""))}`}>
              {String(payload.tone ?? "neutral")}
            </span>
          </div>
        </div>
      )}

      {artifact.kind === "alert_draft" && (
        <div className="grid grid-cols-3 gap-1.5 text-[10px] bg-[var(--bg-canvas)] rounded px-2 py-1.5">
          <div>
            <div className="text-[var(--text-muted)]">Тикер</div>
            <div className="font-medium text-[var(--text-primary)]">
              {String(payload.ticker ?? "—")}
            </div>
          </div>
          <div>
            <div className="text-[var(--text-muted)]">Условие</div>
            <div className="font-mono text-[var(--text-primary)]">
              {String(payload.condition_type ?? "—")}
            </div>
          </div>
          <div className="text-right">
            <div className="text-[var(--text-muted)]">Порог</div>
            <div className="font-num text-[var(--text-primary)]">
              {payload.threshold != null ? formatPrice(String(payload.threshold)) : "VWAP"}
            </div>
          </div>
        </div>
      )}

      {artifact.kind === "chart_annotation_draft" && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 bg-[var(--bg-canvas)] rounded px-2 py-1.5 text-[10px] text-[var(--text-secondary)]">
          <span>
            {String(payload.ticker ?? "—")} · {String(payload.timeframe ?? "1d")}
          </span>
          <span className="font-mono">{String(payload.kind ?? "—")}</span>
          {anchors.map((a, idx) => (
            <span key={idx} className="font-num text-[var(--text-primary)]">
              P{idx + 1}: {a.price != null ? formatPrice(String(a.price)) : "—"}
            </span>
          ))}
        </div>
      )}

      {artifact.kind === "pocket_draft_bundle" && (
        <div className="space-y-1.5">
          <div className="space-y-1 bg-[var(--bg-canvas)] rounded p-1.5">
            {pocketItems.map((item, idx) => (
              <div key={idx} className="flex items-center justify-between gap-2 text-[10px]">
                <span className="text-[var(--text-primary)] font-medium">
                  {String(item.side ?? "buy").toUpperCase()} {String(item.ticker ?? "—")} ×{" "}
                  <span className="font-num">{String(item.lots ?? "—")}</span>
                </span>
                <span className="font-num text-[var(--text-secondary)]">
                  {item.price != null ? formatPrice(String(item.price)) : "MARKET"}
                </span>
                <span className={`px-1.5 py-0.5 rounded font-medium ${verdictPillClass(String(item.verdict ?? "ALLOW"))}`}>
                  {String(item.verdict ?? "ALLOW")}
                </span>
              </div>
            ))}
          </div>
          {riskPreview && (
            <div className="flex items-center justify-between text-[10px] text-[var(--text-muted)] px-0.5">
              <span>
                Оценка:{" "}
                <span className="font-num text-[var(--text-secondary)]">
                  {formatRub(
                    typeof riskPreview.total_estimated_notional_rub === "string"
                      ? riskPreview.total_estimated_notional_rub
                      : null,
                  )}
                </span>
              </span>
              <span>
                Комиссия:{" "}
                <span className="font-num text-[var(--text-secondary)]">
                  {formatRub(
                    typeof riskPreview.total_estimated_fees_rub === "string"
                      ? riskPreview.total_estimated_fees_rub
                      : null,
                  )}
                </span>
              </span>
            </div>
          )}
        </div>
      )}

      {artifact.kind === "python_plugin_draft" && (
        <div className="space-y-1.5">
          <div className="flex items-center flex-wrap gap-1.5 text-[10px]">
            <span
              data-testid={`ai-plugin-ast-${artifact.artifact_id}`}
              className={`px-1.5 py-0.5 rounded flex items-center gap-0.5 ${
                astValid
                  ? "bg-[var(--color-up-tint)] text-[var(--color-up)]"
                  : "bg-[var(--color-down-tint)] text-[var(--color-down)]"
              }`}
            >
              <ShieldCheck className="h-2.5 w-2.5" strokeWidth={1.5} />
              AST: {astValid ? "OK" : "BLOCKED"}
            </span>
            <span
              data-testid={`ai-plugin-sandbox-${artifact.artifact_id}`}
              className={`px-1.5 py-0.5 rounded ${
                sandboxStatus === "OK"
                  ? "bg-[var(--color-up-tint)] text-[var(--color-up)]"
                  : "bg-[var(--color-warn-tint)] text-[var(--color-warn)]"
              }`}
            >
              Sandbox: {sandboxStatus}
            </span>
            <button
              type="button"
              onClick={() => setCodeExpanded((prev) => !prev)}
              className="ml-auto inline-flex items-center gap-0.5 text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              {codeExpanded ? (
                <ChevronDown className="h-3 w-3" strokeWidth={1.5} />
              ) : (
                <ChevronRight className="h-3 w-3" strokeWidth={1.5} />
              )}
              <span>Код</span>
            </button>
          </div>
          {codeExpanded && pluginSource && (
            <pre className="rounded bg-[var(--bg-canvas)] p-2 overflow-x-auto max-h-48 text-[9.5px] font-mono text-[var(--text-primary)] leading-relaxed">
              {pluginSource}
            </pre>
          )}
        </div>
      )}

      {artifact.validation_errors.length > 0 && (
        <div className="rounded bg-[var(--color-down-tint)] text-[var(--color-down)] px-2 py-1 text-[10px] space-y-0.5">
          {artifact.validation_errors.map((err, idx) => (
            <div key={idx} className="flex items-start gap-1">
              <AlertTriangle className="h-3 w-3 shrink-0 mt-0.5" strokeWidth={1.5} />
              <span>{err}</span>
            </div>
          ))}
        </div>
      )}

      {appliedDetail && (
        <div
          data-testid="ai-artifact-applied-notice"
          className="rounded bg-[var(--color-up-tint)] text-[var(--color-up)] px-2 py-1 text-[10px] flex items-center gap-1"
        >
          <CheckCircle2 className="h-3 w-3 shrink-0" strokeWidth={1.75} />
          <span>{appliedDetail}</span>
        </div>
      )}

      {errorMsg && (
        <div className="rounded bg-[var(--color-down-tint)] text-[var(--color-down)] px-2 py-1 text-[10px]">
          {errorMsg}
        </div>
      )}

      <div className="flex items-center justify-between gap-2 pt-0.5">
        <span className="text-[9.5px] text-[var(--text-muted)]">
          AI-to-Money: только ручное подтверждение
        </span>
        <button
          type="button"
          data-testid="ai-artifact-apply-btn"
          disabled={applyDisabled}
          title={
            isReadonlyPocketBlocked
              ? "Недоступно в режиме tinvest_readonly"
              : !isValid
                ? "Артефакт не прошёл проверку"
                : undefined
          }
          onClick={() => void handleApply()}
          className="h-7 px-2.5 rounded-md bg-[var(--color-accent)] hover:opacity-90 disabled:opacity-40 disabled:cursor-not-allowed text-[var(--text-primary)] text-[10.5px] font-medium inline-flex items-center gap-1.5 transition-opacity cursor-pointer"
        >
          {busy && <Loader2 className="h-3 w-3 animate-spin" strokeWidth={1.5} />}
          <span>{appliedDetail ? "Применено" : meta.button}</span>
        </button>
      </div>
    </div>
  );
}
