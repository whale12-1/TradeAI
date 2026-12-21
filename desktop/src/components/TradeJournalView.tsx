import { Fragment, useCallback, useEffect, useState, type ReactNode } from "react";
import { ChevronDown, ChevronRight, Loader2, Save, Sparkles } from "lucide-react";
import {
  fetchJournal,
  generateJournalAiReview,
  upsertJournalEntry,
} from "../lib/api";
import {
  formatPercent,
  formatPrice,
  formatRub,
  formatTimeShort,
} from "../lib/format";
import type { JournalTradeView, TradeRecordView } from "../types/api";

export interface TradeJournalViewProps {
  trades?: TradeRecordView[];
  refreshToken?: number;
  onEvent?: (level: "info" | "warn" | "ok", text: string) => void;
}

const PRESET_TAGS = [
  "по плану",
  "пробой",
  "откат",
  "FOMO",
  "ранний выход",
  "усреднение",
] as const;

const CAUTION_TAGS = new Set(["FOMO", "ранний выход", "усреднение"]);

interface RowDraft {
  tags: string[];
  note: string;
}

function mapTradeRecordToJournalView(tr: TradeRecordView): JournalTradeView {
  return {
    trade_id: tr.id,
    account_id: tr.account_id,
    ticker: tr.ticker,
    ticker_name: tr.ticker,
    side: tr.side,
    lots: tr.lots,
    quantity: tr.quantity,
    lot_size: tr.lot_size,
    price: tr.price,
    notional_rub: tr.notional_rub,
    commission_rub: tr.commission_rub,
    executed_at: tr.executed_at,
    order_diff_id: null,
    stop_loss: null,
    take_profit: null,
    risk_pct: null,
    risk_rub: null,
    risk_reward_ratio: null,
    tags: [],
    note: "",
    ai_review_markdown: null,
    discipline_score: null,
    journal_updated_at: null,
  };
}

function scoreBadgeClass(score: number): string {
  if (score >= 80) {
    return "border-emerald-500/40 bg-emerald-500/12 text-emerald-300";
  }
  if (score >= 55) {
    return "border-amber-500/40 bg-amber-500/12 text-amber-300";
  }
  return "border-rose-500/40 bg-rose-500/12 text-rose-300";
}

function tagChipClass(tag: string, active: boolean): string {
  const isCaution = CAUTION_TAGS.has(tag);
  if (active) {
    return isCaution
      ? "border-rose-500/45 bg-rose-500/15 text-rose-200"
      : "border-emerald-500/45 bg-emerald-500/15 text-emerald-200";
  }
  return "border-[#27272A] bg-[#09090B] text-[#A1A1AA] hover:text-[#FAFAFA] hover:border-[#27272A]";
}

function renderInlineMarkdown(line: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null = pattern.exec(line);
  let partIdx = 0;

  while (match !== null) {
    if (match.index > lastIndex) {
      nodes.push(line.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith("**") && token.endsWith("**")) {
      nodes.push(
        <strong key={`${keyPrefix}-b-${partIdx}`} className="font-semibold text-[#FAFAFA]">
          {token.slice(2, -2)}
        </strong>,
      );
    } else if (token.startsWith("`") && token.endsWith("`")) {
      nodes.push(
        <code
          key={`${keyPrefix}-c-${partIdx}`}
          className="px-1 rounded bg-[#09090B] border border-[#27272A] font-mono text-[10px] text-[#FAFAFA]"
        >
          {token.slice(1, -1)}
        </code>,
      );
    }
    lastIndex = match.index + token.length;
    partIdx += 1;
    match = pattern.exec(line);
  }

  if (lastIndex < line.length) {
    nodes.push(line.slice(lastIndex));
  }
  return nodes;
}

function SafeMarkdownBlock({ markdown }: { markdown: string }) {
  const lines = markdown.split("\n");
  return (
    <div className="space-y-1 text-[11px] leading-relaxed text-[#E4E4E7] break-words">
      {lines.map((rawLine, idx) => {
        const trimmed = rawLine.trim();
        if (!trimmed) {
          return <div key={`sp-${idx}`} className="h-0.5" />;
        }
        const headingMatch = trimmed.match(/^#{1,3}\s+(.*)$/);
        if (headingMatch) {
          return (
            <div key={`hd-${idx}`} className="text-[11px] font-semibold text-[#FAFAFA] pt-0.5">
              {renderInlineMarkdown(headingMatch[1] ?? "", `hd-${idx}`)}
            </div>
          );
        }
        const bulletMatch = rawLine.match(/^\s*([-*•])\s+(.*)$/);
        if (bulletMatch) {
          return (
            <div key={`bl-${idx}`} className="flex items-start gap-1.5 pl-1">
              <span className="mt-1.5 h-1 w-1 rounded-full bg-white/[0.08] shrink-0" />
              <span className="min-w-0">
                {renderInlineMarkdown(bulletMatch[2] ?? "", `bl-${idx}`)}
              </span>
            </div>
          );
        }
        return <div key={`ln-${idx}`}>{renderInlineMarkdown(rawLine, `ln-${idx}`)}</div>;
      })}
    </div>
  );
}

export function TradeJournalView({
  trades = [],
  refreshToken = 0,
  onEvent,
}: TradeJournalViewProps) {
  const [entries, setEntries] = useState<JournalTradeView[]>([]);
  const [usingFallback, setUsingFallback] = useState(false);
  const [loading, setLoading] = useState(false);
  const [expandedTradeId, setExpandedTradeId] = useState<number | null>(null);
  const [drafts, setDrafts] = useState<Record<number, RowDraft>>({});
  const [busySaveId, setBusySaveId] = useState<number | null>(null);
  const [busyReviewId, setBusyReviewId] = useState<number | null>(null);
  const [statusById, setStatusById] = useState<
    Record<number, { kind: "ok" | "err"; text: string }>
  >({});

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    fetchJournal(100)
      .then((data) => {
        if (cancelled) {
          return;
        }
        setEntries(data);
        setUsingFallback(false);
      })
      .catch(() => {
        if (cancelled) {
          return;
        }
        setUsingFallback(true);
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [refreshToken]);

  const rows: JournalTradeView[] = usingFallback
    ? trades.map(mapTradeRecordToJournalView)
    : entries;

  const ensureDraft = useCallback((row: JournalTradeView): RowDraft => {
    return {
      tags: [...row.tags],
      note: row.note,
    };
  }, []);

  const toggleExpand = (row: JournalTradeView) => {
    setExpandedTradeId((prev) => {
      if (prev === row.trade_id) {
        return null;
      }
      setDrafts((old) =>
        old[row.trade_id] ? old : { ...old, [row.trade_id]: ensureDraft(row) },
      );
      return row.trade_id;
    });
  };

  const getDraft = (row: JournalTradeView): RowDraft =>
    drafts[row.trade_id] ?? { tags: row.tags, note: row.note };

  const handleToggleTag = (row: JournalTradeView, tag: string) => {
    setDrafts((prev) => {
      const current = prev[row.trade_id] ?? ensureDraft(row);
      const exists = current.tags.includes(tag);
      const nextTags = exists
        ? current.tags.filter((t) => t !== tag)
        : [...current.tags, tag];
      return {
        ...prev,
        [row.trade_id]: { ...current, tags: nextTags },
      };
    });
    setStatusById((prev) => {
      if (!prev[row.trade_id]) {
        return prev;
      }
      const next = { ...prev };
      delete next[row.trade_id];
      return next;
    });
  };

  const handleNoteChange = (row: JournalTradeView, note: string) => {
    setDrafts((prev) => {
      const current = prev[row.trade_id] ?? ensureDraft(row);
      return {
        ...prev,
        [row.trade_id]: { ...current, note },
      };
    });
  };

  const handleSave = async (row: JournalTradeView) => {
    const draft = getDraft(row);
    setBusySaveId(row.trade_id);
    setStatusById((prev) => {
      const next = { ...prev };
      delete next[row.trade_id];
      return next;
    });
    try {
      const updated = await upsertJournalEntry(row.trade_id, {
        tags: draft.tags,
        note: draft.note,
        order_diff_id: row.order_diff_id,
      });
      setUsingFallback(false);
      setEntries((prev) => {
        const exists = prev.some((item) => item.trade_id === updated.trade_id);
        if (exists) {
          return prev.map((item) =>
            item.trade_id === updated.trade_id ? updated : item,
          );
        }
        return rows.map((item) =>
          item.trade_id === updated.trade_id ? updated : item,
        );
      });
      setDrafts((prev) => ({
        ...prev,
        [updated.trade_id]: { tags: [...updated.tags], note: updated.note },
      }));
      setStatusById((prev) => ({
        ...prev,
        [updated.trade_id]: { kind: "ok", text: "Сохранено" },
      }));
      onEvent?.("ok", `Журнал: сохранена запись по сделке ${updated.ticker}`);
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "Не удалось сохранить запись журнала";
      setStatusById((prev) => ({
        ...prev,
        [row.trade_id]: { kind: "err", text: msg },
      }));
      onEvent?.("warn", msg);
    } finally {
      setBusySaveId(null);
    }
  };

  const handleAiReview = async (row: JournalTradeView) => {
    setBusyReviewId(row.trade_id);
    setStatusById((prev) => {
      const next = { ...prev };
      delete next[row.trade_id];
      return next;
    });
    try {
      const review = await generateJournalAiReview(row.trade_id);
      setUsingFallback(false);
      setEntries((prev) => {
        const source = prev.length > 0 ? prev : rows;
        return source.map((item) =>
          item.trade_id === review.trade_id
            ? {
                ...item,
                discipline_score: review.discipline_score,
                ai_review_markdown: review.ai_review_markdown,
                journal_updated_at: review.updated_at,
              }
            : item,
        );
      });
      setStatusById((prev) => ({
        ...prev,
        [review.trade_id]: {
          kind: "ok",
          text: `AI-разбор готов (${review.discipline_score}/100)`,
        },
      }));
      onEvent?.(
        "ok",
        `AI-разбор ${row.ticker}: оценка дисциплины ${review.discipline_score}/100`,
      );
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : "Не удалось выполнить AI-разбор сделки";
      setStatusById((prev) => ({
        ...prev,
        [row.trade_id]: { kind: "err", text: msg },
      }));
      onEvent?.("warn", msg);
    } finally {
      setBusyReviewId(null);
    }
  };

  return (
    <div className="flex-1 min-h-0 overflow-auto" data-testid="trade-journal-view">
      {rows.length === 0 ? (
        <div className="px-3 py-3 text-[11px] text-[#71717A]">
          {loading ? "Загрузка журнала сделок…" : "Сделок пока нет"}
        </div>
      ) : (
        <table className="w-full text-[11px] border-collapse">
          <thead className="sticky top-0 bg-[#111113] z-10 border-b border-[#27272A]/70 text-[10px] uppercase tracking-wider text-[#71717A]">
            <tr>
              <th className="py-1 px-2 text-left font-medium">Время</th>
              <th className="py-1 px-2 text-left font-medium">Тикер</th>
              <th className="py-1 px-2 text-left font-medium">Сторона</th>
              <th className="py-1 px-2 text-right font-medium">Лоты</th>
              <th className="py-1 px-2 text-right font-medium">Цена</th>
              <th className="py-1 px-2 text-right font-medium">Объём</th>
              <th className="py-1 px-1.5 text-right font-medium">Комиссия</th>
              <th className="py-1 px-2 text-left font-medium">Теги</th>
              <th className="py-1 px-2 text-right font-medium">Оценка</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#27272A]/40 font-num">
            {rows.map((row) => {
              const isExpanded = expandedTradeId === row.trade_id;
              const draft = getDraft(row);
              const rowStatus = statusById[row.trade_id];
              const isSaving = busySaveId === row.trade_id;
              const isReviewing = busyReviewId === row.trade_id;

              return (
                <Fragment key={row.trade_id}>
                  <tr
                    onClick={() => toggleExpand(row)}
                    data-testid={`journal-trade-row-${row.trade_id}`}
                    aria-expanded={isExpanded}
                    className={`cursor-pointer transition-colors ${
                      isExpanded ? "bg-[#18181B]" : "hover:bg-[#18181B]/70"
                    }`}
                  >
                    <td className="py-1 px-2 text-[#71717A] whitespace-nowrap">
                      <span className="inline-flex items-center gap-1">
                        {isExpanded ? (
                          <ChevronDown className="h-3 w-3 text-[#FAFAFA] shrink-0" />
                        ) : (
                          <ChevronRight className="h-3 w-3 text-[#71717A] shrink-0" />
                        )}
                        {formatTimeShort(row.executed_at)}
                      </span>
                    </td>
                    <td className="py-1 px-2 font-sans font-medium text-[#FAFAFA]">
                      {row.ticker}
                    </td>
                    <td
                      className={`py-1 px-2 font-sans whitespace-nowrap ${
                        row.side === "buy" ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {row.side === "buy" ? "Покупка" : "Продажа"}
                    </td>
                    <td className="py-1 px-2 text-right text-[#FAFAFA]">{row.lots}</td>
                    <td className="py-1 px-2 text-right text-[#FAFAFA] whitespace-nowrap">
                      {formatPrice(row.price)}
                    </td>
                    <td className="py-1 px-2 text-right text-[#FAFAFA] whitespace-nowrap">
                      {formatRub(row.notional_rub)}
                    </td>
                    <td className="py-1 px-1.5 text-right text-[#A1A1AA] whitespace-nowrap">
                      {formatRub(row.commission_rub)}
                    </td>
                    <td className="py-1 px-2 font-sans">
                      {row.tags.length > 0 ? (
                        <div className="flex items-center gap-1 flex-nowrap overflow-hidden">
                          {row.tags.slice(0, 2).map((tag) => (
                            <span
                              key={tag}
                              className={`px-1 py-px rounded border text-[9px] whitespace-nowrap ${tagChipClass(tag, true)}`}
                            >
                              {tag}
                            </span>
                          ))}
                          {row.tags.length > 2 && (
                            <span className="text-[9px] text-[#A1A1AA]">
                              +{row.tags.length - 2}
                            </span>
                          )}
                        </div>
                      ) : (
                        <span className="text-[#71717A]">—</span>
                      )}
                    </td>
                    <td className="py-1 px-2 text-right whitespace-nowrap">
                      {row.discipline_score !== null ? (
                        <span
                          className={`inline-block px-1.5 py-px rounded border text-[10px] font-medium ${scoreBadgeClass(row.discipline_score)}`}
                        >
                          {row.discipline_score}
                        </span>
                      ) : (
                        <span className="text-[#71717A]">—</span>
                      )}
                    </td>
                  </tr>

                  {isExpanded && (
                    <tr
                      className="bg-[#09090B]"
                      data-testid={`journal-review-card-${row.trade_id}`}
                    >
                      <td colSpan={9} className="px-3 py-2.5 font-sans">
                        <div className="rounded-md border border-[#27272A] bg-[#111113] p-2.5 space-y-2">
                          {/* Header + risk metadata */}
                          <div className="flex items-center justify-between gap-2 flex-wrap">
                            <div className="flex items-center gap-2 text-[11px] font-medium text-[#FAFAFA]">
                              <span>AI-журнал · {row.ticker}</span>
                              {row.stop_loss && (
                                <span className="px-1.5 py-px rounded border border-[#27272A] bg-[#09090B] text-[9.5px] font-num text-rose-300">
                                  SL {formatPrice(row.stop_loss)}
                                </span>
                              )}
                              {row.take_profit && (
                                <span className="px-1.5 py-px rounded border border-[#27272A] bg-[#09090B] text-[9.5px] font-num text-emerald-300">
                                  TP {formatPrice(row.take_profit)}
                                </span>
                              )}
                              {row.risk_pct && (
                                <span className="px-1.5 py-px rounded border border-[#27272A] bg-[#09090B] text-[9.5px] font-num text-[#A1A1AA]">
                                  Риск {formatPercent(row.risk_pct)}
                                </span>
                              )}
                            </div>

                            {row.discipline_score !== null && (
                              <span
                                data-testid={`journal-score-${row.trade_id}`}
                                className={`px-2 py-0.5 rounded border text-[10px] font-num font-semibold ${scoreBadgeClass(row.discipline_score)}`}
                              >
                                Дисциплина: {row.discipline_score}/100
                              </span>
                            )}
                          </div>

                          {/* Tag toggles */}
                          <div className="flex flex-wrap gap-1">
                            {PRESET_TAGS.map((tag) => {
                              const active = draft.tags.includes(tag);
                              return (
                                <button
                                  key={tag}
                                  type="button"
                                  aria-pressed={active}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleToggleTag(row, tag);
                                  }}
                                  data-testid={`journal-tag-${row.trade_id}-${tag}`}
                                  className={`px-2 py-0.5 rounded border text-[10px] font-medium transition-colors cursor-pointer ${tagChipClass(tag, active)}`}
                                >
                                  {tag}
                                </button>
                              );
                            })}
                          </div>

                          {/* Note editor + actions */}
                          <div className="space-y-1.5">
                            <textarea
                              rows={2}
                              value={draft.note}
                              onChange={(e) => handleNoteChange(row, e.target.value)}
                              placeholder="Заметка по сделке: план входа, стоп, эмоции…"
                              data-testid={`journal-note-${row.trade_id}`}
                              className="w-full resize-none rounded border border-[#27272A] bg-[#09090B] px-2 py-1.5 text-[11px] text-[#FAFAFA] placeholder:text-[#71717A] focus:border-white/[0.22] focus:outline-none leading-snug"
                            />
                            <div className="flex items-center justify-between gap-2 flex-wrap">
                              <div className="flex items-center gap-1.5">
                                <button
                                  type="button"
                                  onClick={() => void handleSave(row)}
                                  disabled={isSaving}
                                  data-testid={`journal-save-${row.trade_id}`}
                                  className="h-[24px] px-2.5 rounded border border-emerald-500/40 bg-emerald-500/15 hover:bg-emerald-500/25 text-[10.5px] font-medium text-emerald-200 flex items-center gap-1 cursor-pointer disabled:opacity-50"
                                >
                                  {isSaving ? (
                                    <Loader2 className="h-3 w-3 animate-spin" />
                                  ) : (
                                    <Save className="h-3 w-3" />
                                  )}
                                  <span>Сохранить</span>
                                </button>

                                <button
                                  type="button"
                                  onClick={() => void handleAiReview(row)}
                                  disabled={isReviewing}
                                  data-testid={`journal-ai-review-${row.trade_id}`}
                                  className="h-[24px] px-2.5 rounded border border-white/[0.12] bg-white/[0.08] hover:bg-white/[0.08] text-[10.5px] font-medium text-[#FAFAFA] flex items-center gap-1 cursor-pointer disabled:opacity-50"
                                >
                                  {isReviewing ? (
                                    <Loader2 className="h-3 w-3 animate-spin" />
                                  ) : (
                                    <Sparkles className="h-3 w-3" />
                                  )}
                                  <span>AI-разбор сделки</span>
                                </button>
                              </div>

                              {rowStatus && (
                                <span
                                  className={`text-[10px] ${
                                    rowStatus.kind === "ok"
                                      ? "text-emerald-300"
                                      : "text-rose-300"
                                  }`}
                                >
                                  {rowStatus.text}
                                </span>
                              )}
                            </div>
                          </div>

                          {/* AI Review output */}
                          {row.ai_review_markdown && (
                            <div
                              data-testid={`journal-ai-review-text-${row.trade_id}`}
                              className="rounded border border-[#27272A] bg-[#09090B] px-2.5 py-2 space-y-1.5"
                            >
                              <SafeMarkdownBlock markdown={row.ai_review_markdown} />
                              <div className="pt-1 border-t border-[#27272A]/60 text-[9.5px] text-[#71717A]">
                                Аналитический разбор дисциплины процесса (не является
                                индивидуальной инвестиционной рекомендацией, не ИИР).
                              </div>
                            </div>
                          )}
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
