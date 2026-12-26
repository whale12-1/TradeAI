import { useCallback, useEffect, useRef, useState } from "react";
import { ExternalLink, Loader2, Pencil, RefreshCw, Save, Sparkles } from "lucide-react";
import {
  fetchAiWidget,
  fetchAiWidgets,
  patchAiWidget,
  refreshAiWidget,
} from "../../lib/aiWorkspaceApi";
import { formatPercent, formatPrice, formatRub, formatTimeShort } from "../../lib/format";
import { AiWidgetChartSvg } from "./AiWidgetChartSvg";
import type {
  AiTone,
  AiWidgetSpecV1,
  BriefCardPayload,
  ChartSpecPayload,
  DataTableColumn,
  DataTableRow,
  KpiGridItem,
  NoteCardPayload,
} from "../../types/aiWorkspace";
import type { WidgetType } from "../../lib/workspaceLayoutApi";

export interface AiWidgetPanelProps {
  instanceId: string;
  aiWidgetId?: string | null;
  onSelectWidgetId?: (widgetId: string) => void;
  onFocusOrOpenWidget?: (widgetType: WidgetType, ticker?: string | null) => void;
}

function toneTextClass(tone?: AiTone | null): string {
  switch (tone) {
    case "positive":
      return "text-[var(--color-up)]";
    case "negative":
      return "text-[var(--color-down)]";
    case "warning":
      return "text-[var(--color-warn)]";
    case "accent":
      return "text-[var(--color-accent)]";
    default:
      return "text-[var(--text-primary)]";
  }
}

function toneTintClass(tone?: AiTone | null): string {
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
      return "bg-white/[0.05] text-[var(--text-secondary)]";
  }
}

function formatCellValue(raw: string | null | undefined, col: DataTableColumn): string {
  if (raw === null || raw === undefined || raw === "") {
    return "—";
  }
  switch (col.format) {
    case "price":
      return formatPrice(raw);
    case "rub":
      return formatRub(raw);
    case "percent":
      return formatPercent(raw, true);
    case "number": {
      const f = formatPercent(raw, false);
      return f === "—" ? "—" : f.replace(/%$/, "");
    }
    default:
      return raw;
  }
}

export function AiWidgetPanel({
  instanceId,
  aiWidgetId,
  onSelectWidgetId,
  onFocusOrOpenWidget,
}: AiWidgetPanelProps) {
  const [spec, setSpec] = useState<AiWidgetSpecV1 | null>(null);
  const [savedList, setSavedList] = useState<AiWidgetSpecV1[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editingNote, setEditingNote] = useState(false);
  const [noteDraft, setNoteDraft] = useState("");
  const [savingNote, setSavingNote] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  const loadWidget = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      if (aiWidgetId) {
        const data = await fetchAiWidget(aiWidgetId, controller.signal);
        if (!controller.signal.aborted) {
          setSpec(data);
        }
      } else {
        const list = await fetchAiWidgets(controller.signal);
        if (!controller.signal.aborted) {
          setSavedList(list);
          setSpec(list[0] ?? null);
        }
      }
    } catch (err) {
      if (controller.signal.aborted) return;
      const isAbort =
        (err instanceof DOMException && err.name === "AbortError") ||
        (typeof err === "object" &&
          err !== null &&
          (err as { name?: string }).name === "AbortError");
      if (isAbort) return;
      setError(err instanceof Error ? err.message : "Не удалось загрузить AI-виджет");
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [aiWidgetId]);

  useEffect(() => {
    void loadWidget();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadWidget]);

  const handleRefresh = async () => {
    if (!spec || refreshing) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setRefreshing(true);
    setError(null);
    try {
      const updated = await refreshAiWidget(spec.widget_id, controller.signal);
      if (!controller.signal.aborted) {
        setSpec(updated);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof Error ? err.message : "Не удалось обновить AI-виджет");
      }
    } finally {
      if (!controller.signal.aborted) {
        setRefreshing(false);
      }
    }
  };

  if (loading && !spec) {
    return (
      <div
        data-testid={`ai-widget-card-${instanceId}`}
        className="h-full w-full flex items-center justify-center bg-[var(--bg-surface)] text-[var(--text-muted)] text-[11px] gap-1.5"
      >
        <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={1.5} />
        <span>Загрузка AI-виджета…</span>
      </div>
    );
  }

  if (!spec) {
    return (
      <div
        data-testid={`ai-widget-card-${instanceId}`}
        className="h-full w-full flex flex-col items-center justify-center gap-2 p-4 bg-[var(--bg-surface)] text-center"
      >
        <Sparkles className="h-5 w-5 text-[var(--color-accent)] opacity-75" strokeWidth={1.5} />
        <div className="text-[12px] font-medium text-[var(--text-primary)]">
          AI-виджет (Read-Only)
        </div>
        <div className="text-[11px] text-[var(--text-muted)] max-w-[280px]">
          {error ??
            "Закрепите любой ответ AI Copilot или плейбука кнопкой «На рабочий стол»."}
        </div>
        {savedList.length > 0 && onSelectWidgetId && (
          <div className="flex flex-wrap justify-center gap-1 mt-1">
            {savedList.slice(0, 4).map((w) => (
              <button
                key={w.widget_id}
                type="button"
                onClick={() => onSelectWidgetId(w.widget_id)}
                className="px-2 py-1 rounded-md bg-[var(--bg-elevated)] hover:bg-[var(--bg-hover)] text-[10.5px] text-[var(--text-primary)] cursor-pointer"
              >
                {w.title}
              </button>
            ))}
          </div>
        )}
      </div>
    );
  }

  const payload = spec.payload ?? {};
  const kpiItems = Array.isArray(payload.items) ? (payload.items as KpiGridItem[]) : [];
  const columns = Array.isArray(payload.columns) ? (payload.columns as DataTableColumn[]) : [];
  const rows = Array.isArray(payload.rows) ? (payload.rows as DataTableRow[]) : [];
  const highlightKey =
    typeof payload.highlight_key === "string" ? payload.highlight_key : undefined;
  const briefPayload = payload as unknown as BriefCardPayload;
  const chartPayload = payload as unknown as ChartSpecPayload;
  const notePayload = payload as unknown as NoteCardPayload;

  const handleSaveNote = async () => {
    if (savingNote) return;
    setSavingNote(true);
    setError(null);
    try {
      const updated = await patchAiWidget(spec.widget_id, {
        payload: {
          markdown_body: noteDraft,
          tags: Array.isArray(notePayload.tags) ? notePayload.tags : [],
        },
      });
      setSpec(updated);
      setEditingNote(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сохранить заметку");
    } finally {
      setSavingNote(false);
    }
  };

  return (
    <div
      data-testid={`ai-widget-card-${instanceId}`}
      data-ai-widget-id={spec.widget_id}
      className="h-full w-full flex flex-col bg-[var(--bg-surface)] text-[var(--text-primary)] overflow-hidden"
    >
      <div className="flex items-center justify-between gap-2 px-3 py-1.5 border-b border-[var(--border-subtle)] shrink-0">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <Sparkles className="h-3.5 w-3.5 text-[var(--color-accent)] shrink-0" strokeWidth={1.5} />
            <span className="text-[11.5px] font-medium truncate">{spec.title}</span>
            <span className="px-1.5 py-0.5 rounded text-[9px] bg-white/[0.05] text-[var(--text-muted)] shrink-0">
              Read-Only
            </span>
          </div>
          {spec.subtitle && (
            <div className="text-[9.5px] text-[var(--text-muted)] truncate">{spec.subtitle}</div>
          )}
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <span className="text-[9.5px] font-num text-[var(--text-muted)]">
            {formatTimeShort(spec.updated_at_utc)}
          </span>
          {spec.refresh_descriptor && (
            <button
              type="button"
              data-testid={`ai-widget-refresh-${spec.widget_id}`}
              disabled={refreshing}
              title="Обновить данные виджета"
              onClick={() => void handleRefresh()}
              className="h-6 w-6 rounded-md border border-transparent hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:opacity-40 cursor-pointer"
            >
              <RefreshCw
                className={`h-3 w-3 ${refreshing ? "animate-spin" : ""}`}
                strokeWidth={1.5}
              />
            </button>
          )}
        </div>
      </div>

      <div className="flex-1 min-h-0 overflow-auto p-2.5 space-y-2">
        {error && (
          <div className="rounded bg-[var(--color-down-tint)] text-[var(--color-down)] px-2 py-1 text-[10.5px]">
            {error}
          </div>
        )}

        {spec.renderer === "kpi_grid" && (
          <div
            data-testid={`ai-widget-kpi-${spec.widget_id}`}
            className="grid grid-cols-2 gap-2"
          >
            {kpiItems.map((item, idx) => (
              <div
                key={idx}
                className="rounded-md bg-[var(--bg-elevated)] border border-[var(--border-subtle)] px-2.5 py-2"
              >
                <div className="text-[10px] text-[var(--text-muted)] truncate">{item.label}</div>
                <div
                  className={`text-[14px] font-semibold font-num mt-0.5 ${toneTextClass(item.tone)}`}
                >
                  {item.value !== null && item.value !== undefined && item.value !== ""
                    ? item.value
                    : "—"}
                  {item.unit ? (
                    <span className="text-[10px] font-normal text-[var(--text-muted)] ml-1">
                      {item.unit}
                    </span>
                  ) : null}
                </div>
                {item.subtitle && (
                  <div className="text-[9.5px] text-[var(--text-muted)] truncate mt-0.5">
                    {item.subtitle}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {(spec.renderer === "data_table" || spec.renderer === "comparison_table") && (
          <div
            data-testid={`ai-widget-table-${spec.widget_id}`}
            className="overflow-x-auto rounded-md border border-[var(--border-subtle)]"
          >
            <table className="w-full text-[10.5px] border-collapse">
              <thead className="bg-[var(--bg-elevated)] text-[var(--text-muted)]">
                <tr>
                  {columns.map((col) => (
                    <th
                      key={col.key}
                      className={`px-2 py-1.5 font-medium whitespace-nowrap border-b border-[var(--border-subtle)] ${
                        col.align === "right"
                          ? "text-right"
                          : col.align === "center"
                            ? "text-center"
                            : "text-left"
                      }`}
                    >
                      {col.label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.length === 0 ? (
                  <tr>
                    <td
                      colSpan={Math.max(columns.length, 1)}
                      className="px-2 py-3 text-center text-[var(--text-muted)]"
                    >
                      Нет строк для отображения
                    </td>
                  </tr>
                ) : (
                  rows.map((row) => {
                    const isHighlighted = highlightKey !== undefined && row.row_id === highlightKey;
                    return (
                      <tr
                        key={row.row_id}
                        className={`border-b border-[var(--border-subtle)] last:border-b-0 ${
                          isHighlighted
                            ? "bg-[var(--color-accent-tint)]"
                            : row.tone
                              ? toneTintClass(row.tone)
                              : "hover:bg-white/[0.03]"
                        }`}
                      >
                        {columns.map((col) => (
                          <td
                            key={col.key}
                            className={`px-2 py-1 whitespace-nowrap font-num ${
                              col.align === "right"
                                ? "text-right"
                                : col.align === "center"
                                  ? "text-center"
                                  : "text-left"
                            }`}
                          >
                            {formatCellValue(row.cells?.[col.key], col)}
                          </td>
                        ))}
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        )}

        {spec.renderer === "brief_card" && (
          <div data-testid={`ai-widget-brief-${spec.widget_id}`} className="space-y-2">
            <div className="text-[12px] font-medium text-[var(--text-primary)] leading-snug">
              {briefPayload.headline || "—"}
            </div>
            {Array.isArray(briefPayload.bullets) && briefPayload.bullets.length > 0 && (
              <ul className="space-y-1 text-[11px] text-[var(--text-secondary)]">
                {briefPayload.bullets.map((b, idx) => (
                  <li key={idx} className="flex items-start gap-1.5 leading-snug">
                    <span className="mt-1.5 h-1 w-1 rounded-full bg-[var(--color-accent)] shrink-0" />
                    <span>{b}</span>
                  </li>
                ))}
              </ul>
            )}
            {Array.isArray(briefPayload.tags) && briefPayload.tags.length > 0 && (
              <div className="flex flex-wrap gap-1 pt-0.5">
                {briefPayload.tags.map((tag, idx) => (
                  <span
                    key={idx}
                    className={`px-1.5 py-0.5 rounded text-[9.5px] ${toneTintClass(briefPayload.status_tone)}`}
                  >
                    {tag}
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        {spec.renderer === "chart_spec" && (
          <AiWidgetChartSvg spec={chartPayload} widgetId={spec.widget_id} />
        )}

        {spec.renderer === "note_card" && (
          <div data-testid={`ai-widget-note-${spec.widget_id}`} className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <div className="flex flex-wrap gap-1">
                {(Array.isArray(notePayload.tags) ? notePayload.tags : []).map((tag, idx) => (
                  <span
                    key={idx}
                    className="px-1.5 py-0.5 rounded text-[9.5px] bg-[var(--color-accent-tint)] text-[var(--color-accent)]"
                  >
                    #{tag}
                  </span>
                ))}
              </div>
              {!editingNote ? (
                <button
                  type="button"
                  data-testid={`ai-note-edit-${spec.widget_id}`}
                  onClick={() => {
                    setNoteDraft(String(notePayload.markdown_body ?? ""));
                    setEditingNote(true);
                  }}
                  className="h-5 px-1.5 rounded text-[9.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.06] inline-flex items-center gap-1 cursor-pointer"
                >
                  <Pencil className="h-2.5 w-2.5" strokeWidth={1.5} />
                  <span>Изменить</span>
                </button>
              ) : (
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => setEditingNote(false)}
                    className="h-5 px-1.5 rounded text-[9.5px] text-[var(--text-muted)] hover:bg-white/[0.06] cursor-pointer"
                  >
                    Отмена
                  </button>
                  <button
                    type="button"
                    data-testid={`ai-note-save-${spec.widget_id}`}
                    disabled={savingNote}
                    onClick={() => void handleSaveNote()}
                    className="h-5 px-2 rounded bg-[var(--color-accent)] text-[var(--text-primary)] text-[9.5px] inline-flex items-center gap-1 cursor-pointer disabled:opacity-40"
                  >
                    <Save className="h-2.5 w-2.5" strokeWidth={1.5} />
                    <span>Сохранить</span>
                  </button>
                </div>
              )}
            </div>

            {editingNote ? (
              <textarea
                rows={6}
                value={noteDraft}
                onChange={(e) => setNoteDraft(e.target.value)}
                data-testid={`ai-note-textarea-${spec.widget_id}`}
                className="w-full rounded-md bg-[var(--bg-canvas)] border border-[var(--border-subtle)] focus:border-[var(--border-strong)] p-2 font-mono text-[10.5px] text-[var(--text-primary)] focus:outline-none resize-y"
              />
            ) : (
              <div className="space-y-1 text-[11px] leading-relaxed text-[var(--text-primary)] break-words">
                {String(notePayload.markdown_body ?? "")
                  .split("\n")
                  .map((line, idx) => {
                    const trimmed = line.trim();
                    if (!trimmed) return <div key={idx} className="h-1" />;
                    if (trimmed.startsWith("#")) {
                      return (
                        <div key={idx} className="font-semibold text-[11.5px]">
                          {trimmed.replace(/^#+\s*/, "")}
                        </div>
                      );
                    }
                    if (/^[-*•]\s+/.test(trimmed)) {
                      return (
                        <div key={idx} className="flex items-start gap-1.5 pl-1">
                          <span className="mt-1.5 h-1 w-1 rounded-full bg-[var(--color-accent)] shrink-0" />
                          <span>{trimmed.replace(/^[-*•]\s+/, "")}</span>
                        </div>
                      );
                    }
                    return <div key={idx}>{line}</div>;
                  })}
              </div>
            )}
          </div>
        )}
      </div>

      {spec.source_citations && spec.source_citations.length > 0 && (
        <div className="px-2.5 py-1.5 border-t border-[var(--border-subtle)] flex flex-wrap gap-1 shrink-0 bg-[var(--bg-canvas)]/40">
          {spec.source_citations.map((cit) => (
            <button
              key={cit.id}
              type="button"
              data-testid={`ai-widget-citation-${cit.id}`}
              onClick={() => {
                if (cit.widget_type) {
                  onFocusOrOpenWidget?.(cit.widget_type, cit.ticker);
                }
              }}
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[9.5px] bg-white/[0.05] hover:bg-[var(--color-accent-tint)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
            >
              <ExternalLink className="h-2.5 w-2.5" strokeWidth={1.5} />
              <span>{cit.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
