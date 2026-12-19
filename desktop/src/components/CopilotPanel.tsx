import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";
import {
  AlertTriangle,
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  Image as ImageIcon,
  Layers,
  Loader2,
  PanelRightClose,
  Scissors,
  SendHorizontal,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  Wrench,
  X,
  XCircle,
} from "lucide-react";
import { captureActiveScreen, fetchHardware, submitCopilotFeedback } from "../lib/api";
import { formatGb, formatPercent, formatTimeShort } from "../lib/format";
import type {
  AttachmentMeta,
  ChartAnnotation,
  ChartContext,
  CopilotFeedbackView,
  CopilotMessageView,
  HardwareTelemetry,
  MlDiagnosticsStatus,
  ModelHubMode,
  ModelHubStatus,
  OrderDiffView,
  Quote,
  Timeframe,
  ToolTraceEntry,
} from "../types/api";
import { OrderDiffCard } from "./OrderDiffCard";

export interface CopilotPendingAttachment {
  base64: string;
  mimeType: string;
  meta: AttachmentMeta;
}

export interface CopilotPanelProps {
  open: boolean;
  activeTicker: string;
  timeframe: Timeframe;
  hardware: HardwareTelemetry | null;
  mlStatus: MlDiagnosticsStatus | null;
  inputRef: RefObject<HTMLTextAreaElement>;
  onClose: () => void;
  tickers?: Quote[];
  messages?: CopilotMessageView[];
  loading?: boolean;
  tradingHalted?: boolean;
  modelHubStatus?: ModelHubStatus | null;
  pendingAttachment?: CopilotPendingAttachment | null;
  onClearAttachment?: () => void;
  onAttachScreenshot?: (attachment: CopilotPendingAttachment) => void;
  onSendMessage?: (text: string, mentions: string[]) => Promise<void>;
  onClearHistory?: () => Promise<void>;
  onOpenModelHub?: () => void;
  onShowDiffOnChart?: (diff: OrderDiffView) => void;
  onApproveDiff?: (diffId: string) => Promise<void>;
  onRejectDiff?: (diffId: string) => Promise<void>;
  diffBusyId?: string | null;
  chartContext?: ChartContext | null;
  onClearSelection?: () => void;
  onShowAnnotations?: (annotations: ChartAnnotation[]) => void;
  onFeedbackSaved?: (feedback: CopilotFeedbackView) => void;
  activeToolsCount?: number;
  totalToolsCount?: number;
}

interface MentionCandidate {
  token: string;
  label: string;
  group: "system" | "ticker";
}

interface ActiveMentionQuery {
  start: number;
  end: number;
  query: string;
}

const SYSTEM_MENTIONS: MentionCandidate[] = [
  { token: "@portfolio", label: "Портфель и кэш", group: "system" },
  { token: "@risk", label: "Лимиты и RiskEngine", group: "system" },
  { token: "@orderbook", label: "Стакан активного тикера", group: "system" },
  { token: "@journal", label: "Журнал сделок", group: "system" },
  { token: "@ml", label: "ML-аналоги паттерна", group: "system" },
  { token: "@regimes", label: "Режимы рынка", group: "system" },
  { token: "@selection", label: "Выделенный участок графика", group: "system" },
  { token: "@backtest", label: "Бэктест стратегии", group: "system" },
  { token: "@intraday", label: "Интрадей-сканер (VWAP/ORB/RVOL)", group: "system" },
  { token: "@micro", label: "Микроструктура, плотности и лента", group: "system" },
  { token: "@session", label: "Сессия MOEX и анти-тильт", group: "system" },
  { token: "@xray", label: "Рентген счёта и утечки P&L", group: "system" },
  { token: "@news", label: "Новости и шоки MOEX/ЦБ/ЦРКИ", group: "system" },
  { token: "@recorder", label: "Статус Чёрного ящика и Event-Study", group: "system" },
  { token: "@bonds", label: "Скринер облигаций ОФЗ и ВДО (YTM/НКД)", group: "system" },
  { token: "@screener", label: "Таблица текущих торгов QUIK", group: "system" },
];

const PINNED_FUTURES_MENTIONS: MentionCandidate[] = [
  { token: "@IMOEXF", label: "Фьючерс Индекс МосБиржи", group: "ticker" },
  { token: "@CNYRUBF", label: "Фьючерс Юань / Рубль", group: "ticker" },
  { token: "@USDRUBF", label: "Фьючерс Доллар / Рубль", group: "ticker" },
  { token: "@GLDRUBF", label: "Фьючерс Золото / Рубль", group: "ticker" },
];

function formatLevelsCountRu(count: number): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) {
    return `${count} уровень`;
  }
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) {
    return `${count} уровня`;
  }
  return `${count} уровней`;
}

const SLOT_BADGE_MAP: Record<ModelHubMode, { label: string; className: string }> = {
  fallback: {
    label: "Fallback",
    className: "border-[#1e2937] bg-[#090c10] text-[#8b9bb0]",
  },
  local_gguf: {
    label: "Vulkan",
    className: "border-emerald-500/40 bg-emerald-500/12 text-emerald-300",
  },
  ollama: {
    label: "Ollama",
    className: "border-sky-500/40 bg-sky-500/12 text-sky-300",
  },
  cloud_byok: {
    label: "BYOK",
    className: "border-amber-500/40 bg-amber-500/12 text-amber-300",
  },
};

function findActiveMention(text: string, caret: number): ActiveMentionQuery | null {
  const before = text.slice(0, caret);
  const match = before.match(/(^|\s)@([a-zA-Zа-яА-Я0-9._-]*)$/);
  if (!match) {
    return null;
  }
  const query = match[2] ?? "";
  return {
    start: caret - query.length - 1,
    end: caret,
    query,
  };
}

function extractMentionsFromText(text: string): string[] {
  const matches = text.match(/(?:^|\s)(@[a-zA-Z0-9._-]+)/g);
  if (!matches) {
    return [];
  }
  return matches.map((raw) => raw.trim());
}

const INLINE_MARKDOWN_PATTERN =
  /(\*\*[^*]+\*\*|`[^`]+`|(?<![\p{L}\p{N}_])_(?:[^\s_](?:[^_]*[^\s_])?)_(?![\p{L}\p{N}_]))/gu;

function renderInlineFormatting(line: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = new RegExp(INLINE_MARKDOWN_PATTERN.source, INLINE_MARKDOWN_PATTERN.flags);
  let lastIndex = 0;
  let match: RegExpExecArray | null = pattern.exec(line);
  let partIdx = 0;

  while (match !== null) {
    if (match.index > lastIndex) {
      nodes.push(line.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith("**") && token.endsWith("**") && token.length >= 4) {
      nodes.push(
        <strong key={`${keyPrefix}-b-${partIdx}`} className="font-semibold text-[#e6edf3]">
          {renderInlineFormatting(token.slice(2, -2), `${keyPrefix}-b-${partIdx}`)}
        </strong>,
      );
    } else if (token.startsWith("`") && token.endsWith("`") && token.length >= 2) {
      nodes.push(
        <code
          key={`${keyPrefix}-c-${partIdx}`}
          className="px-1 py-0.25 rounded bg-[#090c10] border border-[#1e2937] font-mono text-[10px] text-teal-300"
        >
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith("_") && token.endsWith("_") && token.length >= 3) {
      nodes.push(
        <em key={`${keyPrefix}-i-${partIdx}`} className="italic text-[#cbd5e1]">
          {token.slice(1, -1)}
        </em>,
      );
    } else {
      nodes.push(token);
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

function FormattedMessageText({ text }: { text: string }) {
  const lines = text.split("\n");
  return (
    <div className="space-y-1 text-[11.5px] leading-relaxed text-[#d7e0ea] break-words">
      {lines.map((rawLine, idx) => {
        const trimmed = rawLine.trim();
        if (!trimmed) {
          return <div key={`sp-${idx}`} className="h-1" />;
        }
        const bulletMatch = rawLine.match(/^\s*([-*•])\s+(.*)$/);
        if (bulletMatch) {
          return (
            <div key={`bl-${idx}`} className="flex items-start gap-1.5 pl-1">
              <span className="mt-1.5 h-1 w-1 rounded-full bg-teal-400 shrink-0" />
              <span className="min-w-0">
                {renderInlineFormatting(bulletMatch[2] ?? "", `bl-${idx}`)}
              </span>
            </div>
          );
        }
        return <div key={`ln-${idx}`}>{renderInlineFormatting(rawLine, `ln-${idx}`)}</div>;
      })}
    </div>
  );
}

function ToolTraceStatusIcon({ status }: { status: ToolTraceEntry["status"] }) {
  if (status === "ok") {
    return <CheckCircle2 className="h-3 w-3 shrink-0 text-emerald-400" />;
  }
  if (status === "blocked") {
    return <AlertTriangle className="h-3 w-3 shrink-0 text-amber-400" />;
  }
  return <XCircle className="h-3 w-3 shrink-0 text-rose-400" />;
}

function ToolTraceBar({ entries }: { entries: ToolTraceEntry[] }) {
  const [expanded, setExpanded] = useState(false);

  const uniqueLabels = useMemo(() => {
    const seen = new Set<string>();
    const labels: string[] = [];
    for (const entry of entries) {
      const label = entry.label || entry.tool;
      if (!seen.has(label)) {
        seen.add(label);
        labels.push(label);
      }
    }
    return labels;
  }, [entries]);

  const hasError = entries.some((e) => e.status === "error");
  const hasBlocked = entries.some((e) => e.status === "blocked");

  return (
    <div className="rounded border border-[#1e2937] bg-[#090c10] overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        data-testid="tool-trace-toggle"
        aria-expanded={expanded}
        className="w-full px-2 py-1 flex items-center gap-1.5 text-left text-[10px] text-[#8b9bb0] hover:text-[#e6edf3] hover:bg-[#141b24]/60 transition-colors cursor-pointer"
      >
        {expanded ? (
          <ChevronDown className="h-3 w-3 shrink-0 text-[#5d6d82]" />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 text-[#5d6d82]" />
        )}
        <Wrench
          className={`h-3 w-3 shrink-0 ${
            hasError ? "text-rose-400" : hasBlocked ? "text-amber-400" : "text-teal-400"
          }`}
        />
        <span className="truncate">
          Инструменты: {uniqueLabels.join(", ")}
        </span>
      </button>

      {expanded && (
        <div className="border-t border-[#1e2937] divide-y divide-[#1e2937]/70 px-2 py-1 space-y-0.5">
          {entries.map((entry, idx) => (
            <div key={`${entry.tool}-${idx}`} className="py-1 flex items-start gap-1.5 text-[10px]">
              <ToolTraceStatusIcon status={entry.status} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="font-medium text-[#e6edf3]">{entry.label}</span>
                  <span className="font-mono text-[9px] text-[#5d6d82]">{entry.tool}</span>
                </div>
                <div className="text-[#8b9bb0] leading-snug break-words">{entry.summary}</div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function CopilotPanel({
  open,
  activeTicker,
  timeframe,
  hardware,
  mlStatus,
  inputRef,
  onClose,
  tickers = [],
  messages = [],
  loading = false,
  tradingHalted = false,
  modelHubStatus = null,
  pendingAttachment = null,
  onClearAttachment,
  onAttachScreenshot,
  onSendMessage,
  onClearHistory,
  onOpenModelHub,
  onShowDiffOnChart,
  onApproveDiff,
  onRejectDiff,
  diffBusyId = null,
  chartContext = null,
  onClearSelection,
  onShowAnnotations,
  onFeedbackSaved,
  activeToolsCount,
  totalToolsCount,
}: CopilotPanelProps) {
  const [selectedChips, setSelectedChips] = useState<Record<string, boolean>>({
    ticker: true,
    timeframe: true,
    orderbook: true,
    portfolio: false,
  });
  const [prompt, setPrompt] = useState("");
  const [mentionQuery, setMentionQuery] = useState<ActiveMentionQuery | null>(null);
  const [mentionIndex, setMentionIndex] = useState(0);
  const [snipBusy, setSnipBusy] = useState(false);
  const [inlineNotice, setInlineNotice] = useState<string | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  const [localClearing, setLocalClearing] = useState(false);
  const [feedbackByMsg, setFeedbackByMsg] = useState<Record<string, CopilotFeedbackView>>({});
  const [feedbackBusyId, setFeedbackBusyId] = useState<string | null>(null);
  const [feedbackErrorByMsg, setFeedbackErrorByMsg] = useState<Record<string, string>>({});
  const [badEditorMsgId, setBadEditorMsgId] = useState<string | null>(null);
  const [badCorrectionDraft, setBadCorrectionDraft] = useState("");
  const [badNoteDraft, setBadNoteDraft] = useState("");
  const [fallbackHardware, setFallbackHardware] = useState<HardwareTelemetry | null>(null);
  const [telemetryError, setTelemetryError] = useState(false);
  const scrollEndRef = useRef<HTMLDivElement | null>(null);

  const activeMode: ModelHubMode = modelHubStatus?.active_mode ?? "fallback";
  const slotBadge = SLOT_BADGE_MAP[activeMode];
  const effectiveHardware = modelHubStatus?.hardware ?? hardware ?? fallbackHardware;
  const primaryGpu = effectiveHardware?.gpus[0] ?? null;
  const ramPct = effectiveHardware
    ? Math.min(100, Math.max(0, effectiveHardware.ram_percent))
    : 0;

  useEffect(() => {
    if (!open || modelHubStatus?.hardware || hardware || fallbackHardware) {
      if (modelHubStatus?.hardware || hardware || fallbackHardware) {
        setTelemetryError(false);
      }
      return;
    }
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const delays = [900, 2500, 5000];

    const attempt = async (idx: number) => {
      if (cancelled) return;
      try {
        const res = await fetchHardware();
        if (!cancelled && res?.hardware) {
          setFallbackHardware(res.hardware);
          setTelemetryError(false);
          return;
        }
      } catch {
        // Retry below if attempts remain
      }
      if (cancelled) return;
      if (idx + 1 < delays.length) {
        timer = setTimeout(() => {
          void attempt(idx + 1);
        }, delays[idx + 1]);
      } else {
        setTelemetryError(true);
      }
    };

    timer = setTimeout(() => {
      void attempt(0);
    }, delays[0]);

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [open, modelHubStatus?.hardware, hardware, fallbackHardware]);

  useEffect(() => {
    const el = scrollEndRef.current;
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ behavior: "smooth", block: "end" });
    }
  }, [messages.length, loading]);

  const mentionCandidates = useMemo<MentionCandidate[]>(() => {
    const tickerItems: MentionCandidate[] =
      tickers.length > 0
        ? tickers.map((q) => ({
            token: `@${q.ticker}`,
            label: q.name,
            group: "ticker" as const,
          }))
        : [{ token: `@${activeTicker}`, label: "Активный тикер", group: "ticker" as const }];
    const seen = new Set<string>();
    const all: MentionCandidate[] = [];
    for (const item of [...SYSTEM_MENTIONS, ...PINNED_FUTURES_MENTIONS, ...tickerItems]) {
      const key = item.token.toUpperCase();
      if (!seen.has(key)) {
        seen.add(key);
        all.push(item);
      }
    }
    if (!mentionQuery) {
      return [];
    }
    const q = mentionQuery.query.trim().toLowerCase();
    if (!q) {
      return all.slice(0, 16);
    }
    return all
      .filter(
        (item) =>
          item.token.toLowerCase().includes(q) || item.label.toLowerCase().includes(q),
      )
      .slice(0, 16);
  }, [tickers, activeTicker, mentionQuery]);

  const autocompleteOpen = Boolean(mentionQuery && mentionCandidates.length > 0);

  const updateMentionState = useCallback((value: string, caret: number | null) => {
    const pos = caret ?? value.length;
    const found = findActiveMention(value, pos);
    setMentionQuery(found);
    setMentionIndex(0);
  }, []);

  const insertMention = useCallback(
    (candidate: MentionCandidate) => {
      if (!mentionQuery) {
        return;
      }
      const before = prompt.slice(0, mentionQuery.start);
      const after = prompt.slice(mentionQuery.end);
      const needsSpace = after.length === 0 || !/^\s/.test(after);
      const inserted = `${candidate.token}${needsSpace ? " " : ""}`;
      const nextValue = `${before}${inserted}${after}`;
      const nextCaret = before.length + inserted.length;
      setPrompt(nextValue);
      setMentionQuery(null);
      setMentionIndex(0);
      requestAnimationFrame(() => {
        const el = inputRef.current;
        if (el) {
          el.focus();
          el.setSelectionRange(nextCaret, nextCaret);
        }
      });
    },
    [inputRef, mentionQuery, prompt],
  );

  const collectMentions = useCallback(
    (text: string): string[] => {
      const set = new Set<string>();
      if (selectedChips.ticker) set.add(`@${activeTicker}`);
      if (selectedChips.timeframe) set.add(`@${timeframe.toUpperCase()}`);
      if (selectedChips.orderbook) set.add("@orderbook");
      if (selectedChips.portfolio) set.add("@portfolio");
      for (const m of extractMentionsFromText(text)) {
        set.add(m);
      }
      return Array.from(set);
    },
    [activeTicker, selectedChips, timeframe],
  );

  const handleSend = useCallback(async () => {
    const trimmed = prompt.trim();
    if ((!trimmed && !pendingAttachment) || loading) {
      return;
    }
    if (!onSendMessage) {
      setInlineNotice("Отправка подключится после инициализации обработчика Copilot.");
      return;
    }
    setSendError(null);
    setInlineNotice(null);
    setMentionQuery(null);
    const mentions = collectMentions(trimmed);
    const messageText = trimmed || `Разбери прикреплённый скриншот по @${activeTicker}`;
    try {
      setPrompt("");
      await onSendMessage(messageText, mentions);
    } catch (err) {
      setPrompt(trimmed);
      setSendError(err instanceof Error ? err.message : "Не удалось отправить запрос Copilot");
    }
  }, [activeTicker, collectMentions, loading, onSendMessage, pendingAttachment, prompt]);

  const handleKeyDown = (e: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (autocompleteOpen) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setMentionIndex((prev) => (prev + 1) % mentionCandidates.length);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setMentionIndex((prev) => (prev - 1 + mentionCandidates.length) % mentionCandidates.length);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        const chosen = mentionCandidates[mentionIndex] ?? mentionCandidates[0];
        if (chosen) {
          e.preventDefault();
          insertMention(chosen);
          return;
        }
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setMentionQuery(null);
        return;
      }
    }

    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void handleSend();
    }
  };

  const handleSnip = async () => {
    if (snipBusy) {
      return;
    }
    setSnipBusy(true);
    setInlineNotice(null);
    try {
      const result = await captureActiveScreen();
      if (result && result.supported && result.data_base64) {
        if (onAttachScreenshot) {
          onAttachScreenshot({
            base64: result.data_base64,
            mimeType: result.mime_type || "image/png",
            meta: {
              ticker: activeTicker,
              timeframe,
              source: "screen_snip",
              has_screenshot: true,
              mime_type: result.mime_type || "image/png",
              width: result.width,
              height: result.height,
            },
          });
        } else {
          setInlineNotice("Скриншот получен, но обработчик вложений не подключён.");
        }
      } else {
        setInlineNotice(
          result?.message ||
            "Нативный захват экрана доступен в desktop-версии Tauri. Используйте кнопку «📷 В Copilot» на панели графика.",
        );
      }
    } catch {
      setInlineNotice(
        "Не удалось выполнить захват экрана. Используйте кнопку «📷 В Copilot» на панели графика.",
      );
    } finally {
      setSnipBusy(false);
    }
  };

  const handleClear = async () => {
    if (!onClearHistory || localClearing) {
      return;
    }
    setLocalClearing(true);
    setSendError(null);
    try {
      await onClearHistory();
    } catch (err) {
      setSendError(err instanceof Error ? err.message : "Не удалось очистить историю");
    } finally {
      setLocalClearing(false);
    }
  };

  const handleFeedbackGood = async (msgId: string) => {
    setFeedbackBusyId(msgId);
    setFeedbackErrorByMsg((prev) => {
      if (!prev[msgId]) {
        return prev;
      }
      const next = { ...prev };
      delete next[msgId];
      return next;
    });
    try {
      const saved = await submitCopilotFeedback(msgId, { rating: "good" });
      setFeedbackByMsg((prev) => ({ ...prev, [msgId]: saved }));
      if (badEditorMsgId === msgId) {
        setBadEditorMsgId(null);
        setBadCorrectionDraft("");
        setBadNoteDraft("");
      }
      onFeedbackSaved?.(saved);
    } catch (err) {
      setFeedbackErrorByMsg((prev) => ({
        ...prev,
        [msgId]: err instanceof Error ? err.message : "Не удалось сохранить оценку",
      }));
    } finally {
      setFeedbackBusyId(null);
    }
  };

  const handleOpenBadEditor = (msgId: string) => {
    if (badEditorMsgId === msgId) {
      setBadEditorMsgId(null);
      return;
    }
    const existing = feedbackByMsg[msgId];
    setBadEditorMsgId(msgId);
    setBadCorrectionDraft(existing?.corrected_answer ?? "");
    setBadNoteDraft(existing?.note ?? "");
    setFeedbackErrorByMsg((prev) => {
      if (!prev[msgId]) {
        return prev;
      }
      const next = { ...prev };
      delete next[msgId];
      return next;
    });
  };

  const handleSaveBadFeedback = async (msgId: string) => {
    setFeedbackBusyId(msgId);
    setFeedbackErrorByMsg((prev) => {
      if (!prev[msgId]) {
        return prev;
      }
      const next = { ...prev };
      delete next[msgId];
      return next;
    });
    try {
      const saved = await submitCopilotFeedback(msgId, {
        rating: "bad",
        corrected_answer: badCorrectionDraft.trim() || null,
        note: badNoteDraft.trim() || null,
      });
      setFeedbackByMsg((prev) => ({ ...prev, [msgId]: saved }));
      setBadEditorMsgId(null);
      setBadCorrectionDraft("");
      setBadNoteDraft("");
      onFeedbackSaved?.(saved);
    } catch (err) {
      setFeedbackErrorByMsg((prev) => ({
        ...prev,
        [msgId]: err instanceof Error ? err.message : "Не удалось сохранить исправление",
      }));
    } finally {
      setFeedbackBusyId(null);
    }
  };

  if (!open) {
    return null;
  }

  const chips = [
    { key: "ticker", label: `@${activeTicker}` },
    { key: "timeframe", label: `@${timeframe.toUpperCase()}` },
    { key: "orderbook", label: "@orderbook" },
    { key: "portfolio", label: "@portfolio" },
  ];

  const suggestions = [
    `Разбери @portfolio`,
    `Стакан и уровни @${activeTicker}`,
    `Проверь лимиты @risk`,
    `Собери заявку на покупку @${activeTicker} с риском 1%`,
  ];

  const canSend = (prompt.trim().length > 0 || Boolean(pendingAttachment)) && !loading;

  return (
    <aside
      className="w-[360px] shrink-0 border-l border-[#1e2937] bg-[#10151d] flex flex-col min-h-0 overflow-hidden"
      data-testid="copilot-panel"
    >
      {/* Header */}
      <div className="h-[38px] shrink-0 border-b border-[#1e2937] px-2.5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 min-w-0">
          <Sparkles className="h-3.5 w-3.5 text-teal-400 shrink-0" />
          <span className="text-[12px] font-semibold text-[#e6edf3] truncate">AI Copilot</span>
          {activeToolsCount !== undefined && totalToolsCount !== undefined && (
            <span
              data-testid="copilot-tools-budget-badge"
              title={`Активно инструментов ИИ: ${activeToolsCount} из ${totalToolsCount} (экономия контекста LLM)`}
              className="px-1.5 py-0.5 rounded bg-teal-500/10 border border-teal-500/25 text-[9px] font-mono tabular-nums text-teal-300 shrink-0 whitespace-nowrap"
            >
              {activeToolsCount}/{totalToolsCount}
            </span>
          )}
          <span className="px-1 py-0.5 rounded bg-[#090c10] border border-[#1e2937] text-[9px] font-mono text-[#8b9bb0] shrink-0">
            Ctrl+K
          </span>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={onOpenModelHub}
            data-testid="copilot-provider-badge"
            title={
              activeMode === "fallback"
                ? "Сейчас базовый анализатор — нажмите, чтобы подключить Ollama / GGUF"
                : modelHubStatus?.active_model_name
                  ? `Model Hub · ${modelHubStatus.active_model_name}`
                  : "Открыть Model Hub (1 активный слот)"
            }
            className={`h-6 px-1.5 rounded border text-[10px] font-medium flex items-center gap-1 transition-colors cursor-pointer ${slotBadge.className} hover:border-teal-500/60 hover:text-[#e6edf3] hover:bg-teal-500/10`}
          >
            <Cpu className="h-3 w-3 shrink-0" />
            <span>{slotBadge.label}</span>
          </button>

          {onClearHistory && (
            <button
              type="button"
              onClick={() => void handleClear()}
              disabled={localClearing || messages.length === 0}
              data-testid="copilot-clear-history-btn"
              title="Очистить историю диалога"
              aria-label="Очистить историю диалога"
              className="h-6 w-6 rounded hover:bg-[#141b24] flex items-center justify-center text-[#8b9bb0] hover:text-rose-300 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          )}

          <button
            type="button"
            onClick={onClose}
            className="h-6 w-6 rounded hover:bg-[#141b24] flex items-center justify-center text-[#8b9bb0] hover:text-[#e6edf3] cursor-pointer"
            title="Свернуть панель Copilot"
            aria-label="Свернуть панель Copilot"
          >
            <PanelRightClose className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Compact Context Chips + Hardware Summary */}
      <div className="shrink-0 border-b border-[#1e2937] px-2.5 py-2 space-y-2 bg-[#0d1219]">
        <div className="flex flex-wrap gap-1">
          {chips.map((chip) => {
            const active = Boolean(selectedChips[chip.key]);
            return (
              <button
                key={chip.key}
                type="button"
                aria-pressed={active}
                onClick={() =>
                  setSelectedChips((prev) => ({ ...prev, [chip.key]: !prev[chip.key] }))
                }
                data-testid={`context-chip-${chip.key}`}
                className={`px-1.5 py-0.5 rounded text-[10px] font-mono border transition-colors cursor-pointer ${
                  active
                    ? "border-emerald-500/40 bg-emerald-500/12 text-emerald-300"
                    : "border-[#1e2937] bg-[#090c10] text-[#5d6d82] hover:text-[#8b9bb0]"
                }`}
              >
                {chip.label}
              </button>
            );
          })}
        </div>

        {/* Compact Model Hub / Hardware summary card */}
        <div
          className={`rounded border border-[#1e2937] bg-[#090c10] px-2 py-1.5 space-y-1 ${
            onOpenModelHub ? "hover:border-teal-500/40 cursor-pointer transition-colors" : ""
          }`}
          data-testid="model-hub-card"
          onClick={onOpenModelHub}
          role={onOpenModelHub ? "button" : undefined}
          tabIndex={onOpenModelHub ? 0 : undefined}
          onKeyDown={
            onOpenModelHub
              ? (e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onOpenModelHub();
                  }
                }
              : undefined
          }
        >
          <div className="flex items-center justify-between gap-2 text-[10px]">
            <div className="flex items-center gap-1.5 text-[#e6edf3] font-medium min-w-0">
              <Cpu className="h-3 w-3 text-teal-400 shrink-0" />
              <span className="truncate">
                {modelHubStatus?.active_model_name ??
                  effectiveHardware?.cpu_model ??
                  "Model Hub"}
              </span>
            </div>
            <span className="px-1 py-0.25 rounded bg-teal-500/10 border border-teal-500/30 text-[9px] font-medium text-teal-300 shrink-0">
              {effectiveHardware?.max_active_llm_slots ?? 1} слот LLM
            </span>
          </div>

          {effectiveHardware ? (
            <div className="space-y-1 text-[9.5px] text-[#8b9bb0]">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate" title={effectiveHardware.cpu_model}>
                  {effectiveHardware.cpu_model}
                  {primaryGpu ? ` · ${primaryGpu.name.replace(" Graphics", "")}` : ""}
                </span>
                <span className="font-num text-[#e6edf3] shrink-0">
                  {formatGb(effectiveHardware.ram_used_gb)} /{" "}
                  {formatGb(effectiveHardware.ram_total_gb)}
                </span>
              </div>
              <div className="h-1 rounded-full bg-[#141b24] overflow-hidden">
                <div
                  className={`h-full rounded-full ${ramPct > 85 ? "bg-amber-500" : "bg-teal-500"}`}
                  style={{ width: `${ramPct}%` }}
                />
              </div>
              <div className="flex items-center justify-between gap-2 text-[9px] text-[#5d6d82] font-num">
                <span>RAM {formatPercent(effectiveHardware.ram_percent)}</span>
                <span>
                  PyTorch {mlStatus?.torch_version ?? effectiveHardware.torch_version ?? "—"} (
                  {effectiveHardware.ml_device_policy})
                </span>
              </div>
            </div>
          ) : (
            <div className="text-[10px] text-[#5d6d82]">
              {telemetryError ? "Телеметрия недоступна — откройте Model Hub" : "Загрузка телеметрии…"}
            </div>
          )}
        </div>
      </div>

      {/* Messages area */}
      <div className="flex-1 min-h-0 overflow-y-auto px-2.5 py-2.5 space-y-2.5">
        {messages.length === 0 && !loading && (
          <div className="space-y-2.5 pt-1">
            <div className="rounded-md border border-[#1e2937] bg-[#141b24]/50 p-2.5 space-y-1">
              <div className="text-[11px] font-semibold text-[#e6edf3]">
                Готов к работе с {activeTicker}
              </div>
              <p className="text-[10.5px] text-[#8b9bb0] leading-relaxed">
                Используйте <span className="font-mono text-teal-300">@</span> для контекста
                (тикеры, <span className="font-mono text-teal-300">@portfolio</span>,{" "}
                <span className="font-mono text-teal-300">@risk</span>,{" "}
                <span className="font-mono text-teal-300">@orderbook</span>,{" "}
                <span className="font-mono text-teal-300">@journal</span>) или прикрепите снимок
                графика.
              </p>
            </div>

            <div className="space-y-1.5">
              <div className="text-[9.5px] uppercase tracking-wider text-[#5d6d82]">
                Быстрые запросы
              </div>
              <div className="flex flex-col gap-1">
                {suggestions.map((text) => (
                  <button
                    key={text}
                    type="button"
                    onClick={() => {
                      setPrompt(text);
                      inputRef.current?.focus();
                    }}
                    className="w-full text-left px-2.5 py-1.5 rounded border border-[#1e2937] bg-[#090c10] hover:border-teal-500/45 hover:bg-[#141b24] text-[11px] text-[#d7e0ea] transition-colors cursor-pointer"
                  >
                    {text}
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}

        {messages.map((msg) => {
          const isUser = msg.role === "user";
          if (isUser) {
            return (
              <div key={msg.id} className="flex flex-col items-end gap-1">
                <div className="max-w-[92%] rounded-md border border-teal-500/35 bg-teal-950/35 px-2.5 py-2 space-y-1.5">
                  {(msg.mentions.length > 0 || msg.attachment_meta?.has_screenshot) && (
                    <div className="flex flex-wrap gap-1">
                      {msg.mentions.map((mention) => (
                        <span
                          key={`${msg.id}-${mention}`}
                          className="px-1.5 py-0.25 rounded bg-[#090c10]/80 border border-teal-500/30 font-mono text-[9.5px] text-teal-300"
                        >
                          {mention.startsWith("@") ? mention : `@${mention}`}
                        </span>
                      ))}
                      {msg.attachment_meta?.has_screenshot && (
                        <span className="px-1.5 py-0.25 rounded bg-[#090c10]/80 border border-sky-500/30 text-[9.5px] text-sky-300 flex items-center gap-1">
                          <ImageIcon className="h-2.5 w-2.5" />
                          {msg.attachment_meta.source === "screen_snip" ? "Экран" : "График"}
                          {msg.attachment_meta.width && msg.attachment_meta.height
                            ? ` · ${msg.attachment_meta.width}×${msg.attachment_meta.height}`
                            : ""}
                        </span>
                      )}
                    </div>
                  )}
                  <div className="text-[11.5px] text-[#e6edf3] whitespace-pre-wrap break-words leading-snug">
                    {msg.content}
                  </div>
                </div>
                <span className="text-[9px] text-[#5d6d82] font-num px-1">
                  {formatTimeShort(msg.created_at)}
                </span>
              </div>
            );
          }

          return (
            <div key={msg.id} className="space-y-1.5">
              <div className="rounded-md border border-[#1e2937] bg-[#141b24]/65 px-2.5 py-2 space-y-2">
                {msg.tool_trace.length > 0 && <ToolTraceBar entries={msg.tool_trace} />}

                {msg.content && <FormattedMessageText text={msg.content} />}

                {msg.order_diff && (
                  <OrderDiffCard
                    diff={msg.order_diff}
                    tradingHalted={tradingHalted}
                    busy={diffBusyId === msg.order_diff.id}
                    onShowOnChart={onShowDiffOnChart}
                    onApprove={onApproveDiff}
                    onReject={onRejectDiff}
                  />
                )}

                {msg.chart_annotations && msg.chart_annotations.length > 0 && onShowAnnotations && (
                  <button
                    type="button"
                    onClick={() => onShowAnnotations(msg.chart_annotations!)}
                    data-testid="copilot-show-annotations-btn"
                    className="w-full h-6 px-2 rounded border border-teal-500/35 bg-teal-500/10 hover:bg-teal-500/20 text-teal-200 text-[10px] font-medium flex items-center justify-center gap-1.5 transition-colors cursor-pointer"
                  >
                    <Layers className="h-3 w-3 shrink-0" />
                    <span>Показать уровни на графике</span>
                  </button>
                )}

                <div className="flex items-center justify-between gap-2 pt-0.5 border-t border-[#1e2937]/60 text-[9px] text-[#5d6d82]">
                  <span className="font-mono truncate">
                    {msg.provider ?? "fallback_deterministic"}
                  </span>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {msg.role === "assistant" && (
                      <div className="flex items-center gap-0.5">
                        <button
                          type="button"
                          onClick={() => void handleFeedbackGood(msg.id)}
                          disabled={feedbackBusyId === msg.id}
                          data-testid={`feedback-good-${msg.id}`}
                          aria-label="Полезный ответ"
                          aria-pressed={feedbackByMsg[msg.id]?.rating === "good"}
                          title="Полезный ответ (в датасет LoRA)"
                          className={`h-5 w-5 rounded flex items-center justify-center border transition-colors cursor-pointer disabled:opacity-50 ${
                            feedbackByMsg[msg.id]?.rating === "good"
                              ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
                              : "border-transparent text-[#5d6d82] hover:text-emerald-300 hover:bg-[#090c10]"
                          }`}
                        >
                          <ThumbsUp className="h-2.5 w-2.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() => handleOpenBadEditor(msg.id)}
                          disabled={feedbackBusyId === msg.id}
                          data-testid={`feedback-bad-${msg.id}`}
                          aria-label="Нужно улучшить"
                          aria-pressed={feedbackByMsg[msg.id]?.rating === "bad"}
                          title="Нужно улучшить (исправление для LoRA)"
                          className={`h-5 w-5 rounded flex items-center justify-center border transition-colors cursor-pointer disabled:opacity-50 ${
                            feedbackByMsg[msg.id]?.rating === "bad"
                              ? "border-rose-500/50 bg-rose-500/15 text-rose-300"
                              : "border-transparent text-[#5d6d82] hover:text-rose-300 hover:bg-[#090c10]"
                          }`}
                        >
                          <ThumbsDown className="h-2.5 w-2.5" />
                        </button>
                      </div>
                    )}
                    <span className="font-num shrink-0">{formatTimeShort(msg.created_at)}</span>
                  </div>
                </div>

                {msg.role === "assistant" && feedbackErrorByMsg[msg.id] && (
                  <div className="text-[10px] text-rose-300">{feedbackErrorByMsg[msg.id]}</div>
                )}

                {msg.role === "assistant" && badEditorMsgId === msg.id && (
                  <div
                    data-testid={`feedback-editor-${msg.id}`}
                    className="rounded border border-[#1e2937] bg-[#090c10] p-2 space-y-1.5"
                  >
                    <textarea
                      rows={2}
                      value={badCorrectionDraft}
                      onChange={(e) => setBadCorrectionDraft(e.target.value)}
                      placeholder="Как было бы лучше ответить? (для LoRA)"
                      data-testid={`feedback-correction-${msg.id}`}
                      className="w-full resize-none rounded border border-[#1e2937] bg-[#10151d] px-2 py-1 text-[10.5px] text-[#e6edf3] placeholder:text-[#5d6d82] focus:border-teal-500/60 focus:outline-none leading-snug"
                    />
                    <input
                      type="text"
                      value={badNoteDraft}
                      onChange={(e) => setBadNoteDraft(e.target.value)}
                      placeholder="Короткий комментарий (необязательно)"
                      data-testid={`feedback-note-${msg.id}`}
                      className="w-full h-6 rounded border border-[#1e2937] bg-[#10151d] px-2 text-[10px] text-[#e6edf3] placeholder:text-[#5d6d82] focus:border-teal-500/60 focus:outline-none"
                    />
                    <div className="flex items-center justify-end gap-1.5">
                      <button
                        type="button"
                        onClick={() => {
                          setBadEditorMsgId(null);
                          setBadCorrectionDraft("");
                          setBadNoteDraft("");
                        }}
                        className="h-6 px-2 rounded border border-[#1e2937] bg-[#141b24] text-[10px] text-[#8b9bb0] hover:text-[#e6edf3] cursor-pointer"
                      >
                        Отмена
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleSaveBadFeedback(msg.id)}
                        disabled={feedbackBusyId === msg.id}
                        data-testid={`feedback-save-${msg.id}`}
                        className="h-6 px-2.5 rounded border border-teal-500/45 bg-teal-500/15 hover:bg-teal-500/25 text-[10px] font-medium text-teal-200 cursor-pointer disabled:opacity-50"
                      >
                        {feedbackBusyId === msg.id ? "…" : "Сохранить"}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </div>
          );
        })}

        {loading && (
          <div className="rounded-md border border-[#1e2937] bg-[#141b24]/50 px-2.5 py-2 flex items-center gap-2 text-[11px] text-[#8b9bb0]">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-400 shrink-0" />
            <span>Анализирую контекст и вызываю инструменты…</span>
          </div>
        )}

        <div ref={scrollEndRef} />
      </div>

      {/* Notices / Errors */}
      {(inlineNotice || sendError) && (
        <div className="shrink-0 px-2.5 pb-1.5 space-y-1">
          {inlineNotice && (
            <div className="rounded border border-amber-500/35 bg-amber-500/10 px-2 py-1 text-[10px] text-amber-200 flex items-start justify-between gap-1.5">
              <span className="leading-snug">{inlineNotice}</span>
              <button
                type="button"
                onClick={() => setInlineNotice(null)}
                className="text-amber-300/80 hover:text-amber-100 shrink-0 cursor-pointer"
                aria-label="Закрыть уведомление"
              >
                <X className="h-3 w-3" />
              </button>
            </div>
          )}
          {sendError && (
            <div className="rounded border border-rose-500/40 bg-rose-500/12 px-2 py-1 text-[10px] text-rose-200 flex items-start justify-between gap-1.5">
              <span className="leading-snug">{sendError}</span>
              <button
                type="button"
                onClick={() => setSendError(null)}
                className="text-rose-300/80 hover:text-rose-100 shrink-0 cursor-pointer"
                aria-label="Закрыть ошибку"
              >
                <X className="h-3 w-3" />
              </button>
            </div>
          )}
        </div>
      )}

      {/* Prompt Input Area */}
      <div className="relative p-2.5 border-t border-[#1e2937] bg-[#090c10] shrink-0 space-y-1.5">
        {/* @-autocomplete dropdown */}
        {autocompleteOpen && (
          <div
            data-testid="mention-autocomplete"
            className="absolute bottom-full left-2.5 right-2.5 mb-1 max-h-48 overflow-y-auto rounded-md border border-[#2f4054] bg-[#10151d] shadow-xl shadow-black/50 z-30 py-1"
          >
            {mentionCandidates.map((item, idx) => {
              const selected = idx === mentionIndex;
              return (
                <button
                  key={item.token}
                  type="button"
                  onMouseDown={(e) => {
                    e.preventDefault();
                    insertMention(item);
                  }}
                  onMouseEnter={() => setMentionIndex(idx)}
                  className={`w-full px-2.5 py-1.5 flex items-center justify-between gap-2 text-left text-[11px] cursor-pointer ${
                    selected
                      ? "bg-teal-500/18 text-[#e6edf3]"
                      : "text-[#8b9bb0] hover:bg-[#141b24]"
                  }`}
                >
                  <span className="font-mono font-medium text-teal-300">{item.token}</span>
                  <span className="text-[10px] text-[#5d6d82] truncate">{item.label}</span>
                </button>
              );
            })}
          </div>
        )}

        {/* Live chart context chips */}
        {chartContext && (
          <div
            className="flex flex-wrap items-center gap-1"
            data-testid="copilot-chart-context-chips"
          >
            <span className="px-1.5 py-0.5 rounded border border-[#1e2937] bg-[#10151d] text-[9.5px] font-mono text-[#8b9bb0]">
              График: {chartContext.ticker} {chartContext.timeframe.toUpperCase()}
              {chartContext.user_levels.length > 0
                ? ` · ${formatLevelsCountRu(chartContext.user_levels.length)}`
                : ""}
            </span>
            {chartContext.selection && (
              <span
                data-testid="copilot-selection-chip"
                className="px-1.5 py-0.5 rounded border border-teal-500/40 bg-teal-500/12 text-[9.5px] font-mono text-teal-200 inline-flex items-center gap-1"
              >
                <span>Выделено: {chartContext.selection.bars_count} баров</span>
                {onClearSelection && (
                  <button
                    type="button"
                    onClick={onClearSelection}
                    aria-label="Убрать выделение из контекста"
                    className="text-teal-300/80 hover:text-white cursor-pointer"
                  >
                    <X className="h-2.5 w-2.5" />
                  </button>
                )}
              </span>
            )}
          </div>
        )}

        {/* Screenshot attachment preview */}
        {pendingAttachment && (
          <div
            data-testid="copilot-attachment-preview"
            className="rounded border border-[#1e2937] bg-[#10151d] p-1.5 flex items-center gap-2"
          >
            <img
              src={`data:${pendingAttachment.mimeType};base64,${pendingAttachment.base64}`}
              alt="Предпросмотр скриншота"
              className="h-10 w-16 object-cover rounded border border-[#1e2937] bg-[#090c10] shrink-0"
            />
            <div className="min-w-0 flex-1 text-[10px]">
              <div className="flex items-center gap-1.5 text-[#e6edf3] font-medium">
                <Camera className="h-3 w-3 text-teal-400 shrink-0" />
                <span>
                  {pendingAttachment.meta.source === "screen_snip" ? "Экран" : "График"}
                </span>
              </div>
              <div className="text-[#5d6d82] font-num truncate">
                {pendingAttachment.meta.width && pendingAttachment.meta.height
                  ? `${pendingAttachment.meta.width}×${pendingAttachment.meta.height}`
                  : "Снимок прикреплён"}
                {pendingAttachment.meta.ticker ? ` · ${pendingAttachment.meta.ticker}` : ""}
              </div>
            </div>
            <button
              type="button"
              onClick={onClearAttachment}
              aria-label="Удалить снимок"
              className="h-6 w-6 rounded hover:bg-[#141b24] flex items-center justify-center text-[#8b9bb0] hover:text-rose-300 shrink-0 cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {/* Compact wrapping quick chips */}
        <div
          data-testid="copilot-quick-chips"
          className="flex flex-wrap items-center gap-1 pb-0.5"
        >
          <button
            type="button"
            data-testid="chip-xray-audit"
            disabled={loading}
            onClick={() => {
              const text = "Где я теряю деньги @xray?";
              if (onSendMessage) {
                setSendError(null);
                setInlineNotice(null);
                setMentionQuery(null);
                void onSendMessage(text, collectMentions(text)).catch((err) => {
                  setSendError(
                    err instanceof Error ? err.message : "Не удалось отправить запрос Copilot",
                  );
                });
              } else {
                setPrompt(text);
                setMentionQuery(null);
                inputRef.current?.focus();
              }
            }}
            className="shrink-0 px-2 py-0.5 rounded-full border border-teal-500/40 bg-teal-500/10 hover:border-teal-400/70 hover:bg-teal-500/20 text-[10px] text-teal-200 transition-colors cursor-pointer disabled:opacity-50"
          >
            Где я теряю деньги @xray?
          </button>
          {[
            { id: "news", text: "Что по новостям @news?" },
            { id: "intraday", text: "Что в игре @intraday?" },
            { id: "micro", text: "Плотности и VWAP @micro" },
          ].map((chip) => (
            <button
              key={chip.id}
              type="button"
              data-testid={`quick-chip-${chip.id}`}
              onClick={() => {
                setPrompt(chip.text);
                setMentionQuery(null);
                inputRef.current?.focus();
              }}
              className="shrink-0 px-2 py-0.5 rounded-full border border-[#1e2937] bg-[#10151d] hover:border-teal-500/50 hover:text-teal-200 text-[10px] text-[#8b9bb0] transition-colors cursor-pointer"
            >
              {chip.text}
            </button>
          ))}
        </div>

        <div className="rounded-md border border-[#1e2937] focus-within:border-teal-500/60 bg-[#10151d] p-2">
          <textarea
            ref={inputRef}
            rows={2}
            value={prompt}
            onChange={(e) => {
              const val = e.target.value;
              setPrompt(val);
              updateMentionState(val, e.target.selectionStart);
              if (sendError) {
                setSendError(null);
              }
            }}
            onClick={(e) =>
              updateMentionState(e.currentTarget.value, e.currentTarget.selectionStart)
            }
            onKeyDown={handleKeyDown}
            placeholder={`Спросить про ${activeTicker} или ввести @…`}
            data-testid="copilot-input"
            className="w-full resize-none bg-transparent text-[12px] text-[#e6edf3] placeholder:text-[#5d6d82] focus:outline-none leading-snug"
          />
          <div className="mt-1.5 flex items-center justify-between gap-2">
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => void handleSnip()}
                disabled={snipBusy}
                data-testid="copilot-snip-btn"
                title="Snip-to-Copilot: захватить экран (в desktop-версии Tauri)"
                className="h-6 px-1.5 rounded border border-[#1e2937] bg-[#141b24] hover:border-teal-500/45 text-[10px] text-[#8b9bb0] hover:text-[#e6edf3] flex items-center gap-1 transition-colors cursor-pointer disabled:opacity-50"
              >
                {snipBusy ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Scissors className="h-3 w-3 text-teal-400" />
                )}
                <span>Снимок</span>
              </button>
              <span className="text-[9.5px] text-[#5d6d82] hidden sm:inline">
                Enter — отправить
              </span>
            </div>

            <button
              type="button"
              disabled={!canSend}
              onClick={() => void handleSend()}
              data-testid="copilot-send-btn"
              title="Отправить запрос Copilot"
              className={`h-6 px-2.5 rounded border text-[10px] font-semibold flex items-center gap-1 transition-colors ${
                canSend
                  ? "border-teal-500/60 bg-teal-600/85 hover:bg-teal-500 text-white cursor-pointer"
                  : "border-[#1e2937] bg-[#141b24] text-[#5d6d82] cursor-not-allowed"
              }`}
            >
              {loading ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <SendHorizontal className="h-3 w-3" />
              )}
              <span>Отправить</span>
            </button>
          </div>
        </div>
      </div>
    </aside>
  );
}
