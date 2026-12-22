import { useCallback, useEffect, useMemo, useRef, useState, type JSX } from "react";
import { Download, Save, Search, X } from "lucide-react";
import {
  fetchUnifiedJournalTrades,
  getUnifiedJournalExportUrl,
  patchUnifiedJournalNote,
} from "../../lib/api";
import { formatPercent, formatPrice, formatRub, formatSignedRub, formatTimeShort } from "../../lib/format";
import type { UnifiedJournalResponse, UnifiedJournalTrade } from "../../types/api";
import { Badge, Button, Input, SegmentedControl } from "../ui";
import { JournalAiReviewCard } from "../ai/JournalAiReviewCard";

export interface TradeJournalPanelProps {
  open: boolean;
  onClose: () => void;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
}

const PRESET_TAGS = ["По плану", "FOMO", "Ранний выход", "Новость"] as const;

type SourceFilter = "ALL" | "MANUAL" | "AUTOPILOT";

export function TradeJournalPanel({
  open,
  onClose,
  onJournalEvent,
}: TradeJournalPanelProps): JSX.Element | null {
  const [data, setData] = useState<UnifiedJournalResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [sourceFilter, setSourceFilter] = useState<SourceFilter>("ALL");
  const [tickerFilter, setTickerFilter] = useState("");
  const [tagFilter, setTagFilter] = useState("");

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [draftTags, setDraftTags] = useState<string[]>([]);
  const [draftNote, setDraftNote] = useState("");
  const [saving, setSaving] = useState(false);

  const abortRef = useRef<AbortController | null>(null);

  const loadTrades = useCallback(async () => {
    if (!open) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      const res = await fetchUnifiedJournalTrades(
        {
          source: sourceFilter === "ALL" ? undefined : sourceFilter,
          ticker: tickerFilter.trim() || undefined,
          tag: tagFilter.trim() || undefined,
          limit: 200,
        },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setData(res);
    } catch (err) {
      if (controller.signal.aborted) return;
      setError(err instanceof Error ? err.message : "Не удалось загрузить журнал сделок");
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [open, sourceFilter, tickerFilter, tagFilter]);

  useEffect(() => {
    if (!open) return;
    void loadTrades();
    return () => abortRef.current?.abort();
  }, [open, loadTrades]);

  const selectedTrade: UnifiedJournalTrade | null = useMemo(
    () => (data?.items ?? []).find((t) => t.id === selectedId) ?? null,
    [data, selectedId],
  );

  const handleSelectRow = (row: UnifiedJournalTrade) => {
    setSelectedId(row.id);
    setDraftTags([...row.tags]);
    setDraftNote(row.note || "");
  };

  const handleToggleTag = (tag: string) => {
    setDraftTags((prev) =>
      prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag],
    );
  };

  const handleSaveNote = async () => {
    if (!selectedTrade || selectedTrade.trade_id === null) return;
    setSaving(true);
    setError(null);
    try {
      const updated = await patchUnifiedJournalNote(selectedTrade.trade_id, {
        tags: draftTags,
        note: draftNote,
      });
      setData((prev) =>
        prev
          ? {
              ...prev,
              items: prev.items.map((item) => (item.id === updated.id ? updated : item)),
            }
          : prev,
      );
      onJournalEvent?.("ok", `Заметка сохранена для сделки #${updated.trade_id} (${updated.ticker})`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сохранить заметку");
    } finally {
      setSaving(false);
    }
  };

  if (!open) return null;

  const summary = data?.summary;
  const exportUrl = getUnifiedJournalExportUrl({
    source: sourceFilter === "ALL" ? undefined : sourceFilter,
    ticker: tickerFilter.trim() || undefined,
    tag: tagFilter.trim() || undefined,
  });

  return (
    <div
      data-testid="unified-journal-panel"
      className="fixed inset-0 z-[85] flex items-center justify-center bg-black/70 backdrop-blur-sm p-4"
    >
      <div className="w-full max-w-5xl max-h-[85vh] flex flex-col rounded-xl bg-[#111113] border border-white/[0.1] shadow-2xl overflow-hidden text-[#FAFAFA]">
        {/* Header */}
        <div className="h-11 px-4 border-b border-white/[0.07] flex items-center justify-between gap-2 shrink-0">
          <div className="flex items-center gap-2">
            <span className="text-[13px] font-semibold">Единый журнал сделок</span>
            <Badge variant="neutral">Ручные + Автопилот</Badge>
          </div>
          <div className="flex items-center gap-2">
            <a
              href={exportUrl}
              download="tradecursor_journal.csv"
              data-testid="journal-export-csv-btn"
              className="h-7 px-2.5 rounded-md border border-white/[0.1] bg-[#18181B] hover:bg-[#222226] text-[11px] text-[#FAFAFA] inline-flex items-center gap-1.5"
            >
              <Download className="h-3.5 w-3.5" strokeWidth={1.5} />
              <span>CSV (UTF-8)</span>
            </a>
            <button
              type="button"
              onClick={onClose}
              aria-label="Закрыть журнал сделок"
              data-testid="journal-close-btn"
              className="h-7 w-7 rounded-md hover:bg-white/[0.08] flex items-center justify-center text-[#A1A1AA] cursor-pointer"
            >
              <X className="h-4 w-4" strokeWidth={1.5} />
            </button>
          </div>
        </div>

        <div className="px-4 pt-3 shrink-0">
          <JournalAiReviewCard />
        </div>

        {/* Summary KPI Strip */}
        <div
          data-testid="journal-summary-strip"
          className="px-4 py-2 border-b border-white/[0.07] bg-[#09090B] flex flex-wrap items-center gap-5 text-[11px] font-num shrink-0"
        >
          <div>
            <span className="text-[#71717A]">Сделок: </span>
            <span className="font-semibold text-[#FAFAFA]">{summary?.total_trades ?? 0}</span>
          </div>
          <div>
            <span className="text-[#71717A]">Winrate: </span>
            <span className="font-semibold text-[#FAFAFA]">
              {summary?.winrate_pct ? formatPercent(summary.winrate_pct, false, 1) : "—"}
            </span>
          </div>
          <div>
            <span className="text-[#71717A]">Profit Factor: </span>
            <span className="font-semibold text-[#FAFAFA]">
              {summary?.profit_factor ? summary.profit_factor.replace(".", ",") : "—"}
            </span>
          </div>
          <div>
            <span className="text-[#71717A]">Реализ. P&L: </span>
            <span
              className={
                summary && summary.realized_pnl_rub.startsWith("-")
                  ? "font-semibold text-[#EF4444]"
                  : "font-semibold text-[#22C55E]"
              }
            >
              {summary ? formatSignedRub(summary.realized_pnl_rub) : "—"}
            </span>
          </div>
          <div>
            <span className="text-[#71717A]">Комиссии: </span>
            <span className="font-semibold text-[#A1A1AA]">
              {summary ? formatRub(summary.total_commission_rub, 2) : "—"}
            </span>
          </div>
          <div>
            <span className="text-[#71717A]">Средний R: </span>
            <span className="font-semibold text-[#FAFAFA]">
              {summary?.avg_r_multiple ? `${summary.avg_r_multiple.replace(".", ",")}R` : "—"}
            </span>
          </div>
        </div>

        {/* Filters */}
        <div className="px-4 py-2 border-b border-white/[0.07] flex flex-wrap items-center gap-2 shrink-0">
          <SegmentedControl
            size="xs"
            value={sourceFilter}
            onChange={setSourceFilter}
            options={[
              { value: "ALL", label: "Все", testId: "journal-filter-all" },
              { value: "MANUAL", label: "Ручные", testId: "journal-filter-manual" },
              { value: "AUTOPILOT", label: "Автопилот", testId: "journal-filter-autopilot" },
            ]}
          />
          <div className="relative flex items-center">
            <Search className="h-3.5 w-3.5 text-[#71717A] absolute left-2 pointer-events-none" />
            <Input
              type="text"
              uiSize="sm"
              value={tickerFilter}
              onChange={(e) => setTickerFilter(e.target.value)}
              placeholder="Тикер…"
              data-testid="journal-filter-ticker"
              className="w-28 pl-7 h-6 text-[11px]"
            />
          </div>
          <Input
            type="text"
            uiSize="sm"
            value={tagFilter}
            onChange={(e) => setTagFilter(e.target.value)}
            placeholder="Тег (напр. По плану)"
            data-testid="journal-filter-tag"
            className="w-40 h-6 text-[11px]"
          />
        </div>

        {error && (
          <div className="mx-4 mt-2 px-3 py-1.5 rounded bg-red-500/10 border border-red-500/25 text-[11px] text-red-300">
            {error}
          </div>
        )}

        {/* Body: Table + Note Drawer */}
        <div className="flex-1 min-h-0 flex divide-x divide-white/[0.07] overflow-hidden">
          <div className="flex-1 min-w-0 overflow-auto">
            {loading && !data ? (
              <div className="p-8 text-center text-[12px] text-[#71717A]">Загрузка сделок…</div>
            ) : (data?.items ?? []).length === 0 ? (
              <div
                data-testid="journal-empty-state"
                className="p-8 text-center text-[12px] text-[#71717A]"
              >
                Сделок по заданным фильтрам пока нет.
              </div>
            ) : (
              <table className="w-full border-collapse text-[11px]" data-testid="journal-trades-table">
                <thead className="sticky top-0 bg-[#111113] text-[9.5px] uppercase tracking-wider text-[#71717A] border-b border-white/[0.07]">
                  <tr>
                    <th className="h-8 px-3 text-left">Время</th>
                    <th className="h-8 px-2 text-left">Ист.</th>
                    <th className="h-8 px-2 text-left">Тикер</th>
                    <th className="h-8 px-2 text-center">Напр.</th>
                    <th className="h-8 px-2 text-right">Лоты</th>
                    <th className="h-8 px-2 text-right">Вход</th>
                    <th className="h-8 px-2 text-right">Комис.</th>
                    <th className="h-8 px-2 text-right">P&L ₽</th>
                    <th className="h-8 px-2 text-right">R</th>
                    <th className="h-8 px-3 text-left">Теги</th>
                  </tr>
                </thead>
                <tbody>
                  {(data?.items ?? []).map((row) => {
                    const isSel = row.id === selectedId;
                    const pnlNeg = row.realized_pnl_rub?.startsWith("-");
                    return (
                      <tr
                        key={row.id}
                        data-testid={`journal-row-${row.id}`}
                        onClick={() => handleSelectRow(row)}
                        className={`h-9 border-b border-white/[0.05] cursor-pointer transition-colors ${
                          isSel
                            ? "bg-[#18181B] shadow-[inset_2px_0_0_#3B82F6]"
                            : "hover:bg-white/[0.03]"
                        }`}
                      >
                        <td className="px-3 font-num text-[#A1A1AA] whitespace-nowrap">
                          {formatTimeShort(row.executed_at)}
                        </td>
                        <td className="px-2">
                          <Badge variant={row.source === "AUTOPILOT" ? "accent" : "neutral"}>
                            {row.source === "AUTOPILOT" ? "Бот" : "Ручн."}
                          </Badge>
                        </td>
                        <td className="px-2 font-semibold text-[#FAFAFA]">{row.ticker}</td>
                        <td className="px-2 text-center">
                          <span
                            className={
                              row.side === "buy" ? "text-[#22C55E]" : "text-[#EF4444]"
                            }
                          >
                            {row.side === "buy" ? "BUY" : "SELL"}
                          </span>
                        </td>
                        <td className="px-2 text-right font-num">{row.lots}</td>
                        <td className="px-2 text-right font-num">{formatPrice(row.entry_price)}</td>
                        <td className="px-2 text-right font-num text-[#71717A]">
                          {formatRub(row.commission_rub, 2)}
                        </td>
                        <td
                          className={`px-2 text-right font-num font-medium ${
                            row.realized_pnl_rub === null
                              ? "text-[#71717A]"
                              : pnlNeg
                                ? "text-[#EF4444]"
                                : "text-[#22C55E]"
                          }`}
                        >
                          {row.realized_pnl_rub !== null
                            ? formatSignedRub(row.realized_pnl_rub)
                            : "—"}
                        </td>
                        <td className="px-2 text-right font-num text-[#A1A1AA]">
                          {row.r_multiple ? `${row.r_multiple.replace(".", ",")}R` : "—"}
                        </td>
                        <td className="px-3 truncate max-w-[160px] text-[#A1A1AA]">
                          {row.tags.join(", ") || "—"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>

          {/* Right: Tag & Note Editor */}
          <aside className="w-[260px] shrink-0 bg-[#09090B] p-3 flex flex-col gap-3">
            {!selectedTrade ? (
              <div className="py-8 text-center text-[11px] text-[#71717A]">
                Выберите сделку для редактирования тегов и заметки
              </div>
            ) : (
              <>
                <div>
                  <div className="text-[12px] font-semibold text-[#FAFAFA]">
                    {selectedTrade.ticker} · {selectedTrade.source}
                  </div>
                  <div className="text-[10px] text-[#71717A] font-num">
                    {formatPrice(selectedTrade.entry_price)} ₽ · {selectedTrade.lots} л.
                    {selectedTrade.slippage_bps
                      ? ` · проск. ${selectedTrade.slippage_bps.replace(".", ",")} б.п.`
                      : ""}
                  </div>
                </div>

                <div className="space-y-1.5">
                  <div className="text-[10px] uppercase tracking-wider text-[#71717A]">Теги</div>
                  <div className="flex flex-wrap gap-1.5">
                    {PRESET_TAGS.map((tag) => {
                      const active = draftTags.includes(tag);
                      return (
                        <button
                          key={tag}
                          type="button"
                          data-testid={`journal-tag-chip-${tag}`}
                          onClick={() => handleToggleTag(tag)}
                          className={`px-2 py-0.5 rounded border text-[10px] cursor-pointer transition-colors ${
                            active
                              ? "border-[#3B82F6]/45 bg-[#3B82F6]/20 text-[#FAFAFA]"
                              : "border-white/[0.08] bg-[#18181B] text-[#A1A1AA] hover:text-[#FAFAFA]"
                          }`}
                        >
                          {tag}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="space-y-1.5 flex-1 flex flex-col min-h-0">
                  <label
                    htmlFor="journal-note-textarea"
                    className="text-[10px] uppercase tracking-wider text-[#71717A]"
                  >
                    Заметка трейдера
                  </label>
                  <textarea
                    id="journal-note-textarea"
                    data-testid="journal-note-input"
                    value={draftNote}
                    onChange={(e) => setDraftNote(e.target.value)}
                    placeholder="Опишите логику входа, соблюдение риска и выводы…"
                    className="flex-1 min-h-[100px] w-full rounded-md bg-[#18181B] border border-white/[0.08] p-2 text-[11px] text-[#FAFAFA] focus:outline-none focus:border-[#3B82F6]"
                  />
                </div>

                <Button
                  variant="primary"
                  size="sm"
                  disabled={saving || selectedTrade.trade_id === null}
                  onClick={() => void handleSaveNote()}
                  data-testid="journal-save-note-btn"
                  className="w-full"
                >
                  <Save className="h-3.5 w-3.5" strokeWidth={1.5} />
                  <span>{saving ? "Сохранение…" : "Сохранить заметку"}</span>
                </Button>
              </>
            )}
          </aside>
        </div>
      </div>
    </div>
  );
}
