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
  ArrowUp,
  BookOpen,
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Globe,
  Image as ImageIcon,
  Layers,
  Loader2,
  Maximize2,
  Minimize2,
  PanelRightClose,
  Paperclip,
  Scissors,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  Wrench,
  X,
  XCircle,
} from "lucide-react";
import { captureActiveScreen, submitCopilotFeedback } from "../lib/api";
import { submitAiStructuredFeedback } from "../lib/aiWorkspaceApi";
import { formatTimeShort } from "../lib/format";
import type { WorkspaceAiContext } from "../lib/aiContext";
import type {
  AttachmentMeta,
  ChartAnnotation,
  ChartContext,
  CopilotFeedbackView,
  CopilotMessageView,
  HardwareTelemetry,
  MlDiagnosticsStatus,
  ModelHubStatus,
  OrderDiffView,
  Quote,
  Timeframe,
  ToolTraceEntry,
} from "../types/api";
import { OrderDiffCard } from "./OrderDiffCard";
import { AiArtifactCard } from "./ai/AiArtifactCard";
import { ReasoningStepsTimeline } from "./ai/ReasoningStepsTimeline";
import type { AiActionArtifact, AiOperatorApplyResponse } from "../types/aiOperator";
import type {
  AiCitation,
  AiPlaybookView,
  AiWidgetSpecV1,
  AttachedWidgetContext,
  ReasoningStepEvent,
  ResearchDocView,
  SecondaryWidgetContext,
} from "../types/aiWorkspace";
import type { BrokerMode } from "../types/api";

const FEEDBACK_TAGS: readonly string[] = [
  "Неточные данные",
  "Не тот тикер",
  "Слишком длинно",
  "Галлюцинация",
  "Неуместный инструмент",
];

const DEFAULT_SLASH_PLAYBOOKS: Array<{ slug: string; title: string; description: string }> = [
  { slug: "утро", title: "Утренний брифинг", description: "Daily Brief, News, IV, Basis, портфель" },
  { slug: "разбор-дня", title: "Разбор дня", description: "KPI журнала, manual vs autopilot" },
  { slug: "скринер", title: "Скан скринера", description: "Топ по обороту + формульный фильтр" },
  { slug: "квант", title: "Квант-сводка", description: "Боты, Drift Guard и Walk-Forward" },
  { slug: "тактика", title: "Тактика", description: "Режим рынка и тактические SHADOW-боты" },
  { slug: "альфа", title: "Структурная альфа", description: "Структурные рукава и граница капитала" },
];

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
  workspaceAiContext?: WorkspaceAiContext | null;
  brokerMode?: BrokerMode;
  onArtifactApplied?: (response: AiOperatorApplyResponse, artifact: AiActionArtifact) => void;
  attachedWidgets?: AttachedWidgetContext[];
  onDetachWidget?: (instanceId: string) => void;
  onCitationClick?: (citation: AiCitation) => void;
  onPinWidget?: (spec: AiWidgetSpecV1) => Promise<void> | void;
  playbooks?: AiPlaybookView[];
  onRunPlaybook?: (slug: string) => Promise<void> | void;
  onOpenPlaybooksManager?: () => void;
  // Stage 25A streaming, 3-tier context, rules & full-screen
  streamingSteps?: ReasoningStepEvent[];
  streamingText?: string;
  streamingActiveSkill?: string | null;
  secondaryWidgets?: SecondaryWidgetContext[];
  globalDataEnabled?: boolean;
  onToggleGlobalData?: () => void;
  onOpenTraderRules?: () => void;
  // Stage 25B research documents
  attachedDocs?: ResearchDocView[];
  onDetachDoc?: (docId: string) => void;
  onOpenResearchDocs?: () => void;
  // Stage 29C embedded dockview/detached mode (suppress duplicate header)
  embedded?: boolean;
  onPopOut?: () => void;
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
        <strong key={`${keyPrefix}-b-${partIdx}`} className="font-semibold text-[#FAFAFA]">
          {renderInlineFormatting(token.slice(2, -2), `${keyPrefix}-b-${partIdx}`)}
        </strong>,
      );
    } else if (token.startsWith("`") && token.endsWith("`") && token.length >= 2) {
      nodes.push(
        <code
          key={`${keyPrefix}-c-${partIdx}`}
          className="px-1 py-0.25 rounded bg-[#18181B] border border-white/[0.08] font-mono text-[10px] text-[#FAFAFA]"
        >
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith("_") && token.endsWith("_") && token.length >= 3) {
      nodes.push(
        <em key={`${keyPrefix}-i-${partIdx}`} className="italic text-[#E4E4E7]">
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
    <div className="space-y-1 text-[11.5px] leading-relaxed text-[#E4E4E7] break-words">
      {lines.map((rawLine, idx) => {
        const trimmed = rawLine.trim();
        if (!trimmed) {
          return <div key={`sp-${idx}`} className="h-1" />;
        }
        const bulletMatch = rawLine.match(/^\s*([-*•])\s+(.*)$/);
        if (bulletMatch) {
          return (
            <div key={`bl-${idx}`} className="flex items-start gap-1.5 pl-1">
              <span className="mt-1.5 h-1 w-1 rounded-full bg-[#71717A] shrink-0" />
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
    <div className="rounded-md border border-white/[0.07] bg-[#18181B]/70 overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        data-testid="tool-trace-toggle"
        aria-expanded={expanded}
        className="w-full px-2 py-1 flex items-center gap-1.5 text-left text-[10px] text-[#A1A1AA] hover:text-[#FAFAFA] hover:bg-white/[0.04] transition-colors cursor-pointer"
      >
        {expanded ? (
          <ChevronDown className="h-3 w-3 shrink-0 text-[#71717A]" strokeWidth={1.5} />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 text-[#71717A]" strokeWidth={1.5} />
        )}
        <Wrench
          className={`h-3 w-3 shrink-0 ${
            hasError ? "text-red-400" : hasBlocked ? "text-amber-400" : "text-[#A1A1AA]"
          }`}
          strokeWidth={1.5}
        />
        <span className="truncate">
          Инструменты: {uniqueLabels.join(", ")}
        </span>
      </button>

      {expanded && (
        <div className="border-t border-white/[0.07] divide-y divide-white/[0.05] px-2 py-1 space-y-0.5">
          {entries.map((entry, idx) => (
            <div key={`${entry.tool}-${idx}`} className="py-1 flex items-start gap-1.5 text-[10px]">
              <ToolTraceStatusIcon status={entry.status} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="font-medium text-[#FAFAFA]">{entry.label}</span>
                  <span className="font-mono text-[9px] text-[#71717A]">{entry.tool}</span>
                </div>
                <div className="text-[#A1A1AA] leading-snug break-words">{entry.summary}</div>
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
  hardware: _hardware,
  mlStatus: _mlStatus,
  inputRef,
  onClose,
  tickers = [],
  messages = [],
  loading = false,
  tradingHalted = false,
  modelHubStatus: _modelHubStatus = null,
  pendingAttachment = null,
  onClearAttachment,
  onAttachScreenshot,
  onSendMessage,
  onClearHistory,
  onOpenModelHub: _onOpenModelHub,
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
  workspaceAiContext = null,
  brokerMode,
  onArtifactApplied,
  attachedWidgets = [],
  onDetachWidget,
  onCitationClick,
  onPinWidget,
  playbooks = [],
  onRunPlaybook,
  onOpenPlaybooksManager,
  streamingSteps = [],
  streamingText = "",
  streamingActiveSkill = null,
  secondaryWidgets = [],
  globalDataEnabled = false,
  onToggleGlobalData,
  onOpenTraderRules,
  attachedDocs = [],
  onDetachDoc,
  onOpenResearchDocs,
  embedded = false,
  onPopOut,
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
  const [badTagsDraft, setBadTagsDraft] = useState<string[]>([]);
  const [fullscreen, setFullscreen] = useState(false);
  const [showPromptsDrawer, setShowPromptsDrawer] = useState(false);
  const [previewDocCit, setPreviewDocCit] = useState<AiCitation | null>(null);
  const [expandedStaleDiffIds, setExpandedStaleDiffIds] = useState<Record<string, boolean>>({});
  const scrollEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!fullscreen) return;
    const onEsc = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setFullscreen(false);
      }
    };
    window.addEventListener("keydown", onEsc);
    return () => window.removeEventListener("keydown", onEsc);
  }, [fullscreen]);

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
    if (trimmed.startsWith("/") && onRunPlaybook) {
      const slug = trimmed.slice(1).split(/\s+/)[0]?.toLowerCase() ?? "";
      if (slug) {
        setSendError(null);
        setInlineNotice(null);
        setMentionQuery(null);
        try {
          setPrompt("");
          await onRunPlaybook(slug);
          return;
        } catch (err) {
          setPrompt(trimmed);
          setSendError(err instanceof Error ? err.message : `Не удалось запустить /${slug}`);
          return;
        }
      }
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
  }, [
    activeTicker,
    collectMentions,
    loading,
    onRunPlaybook,
    onSendMessage,
    pendingAttachment,
    prompt,
  ]);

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

  const handleFeedbackGood = async (msgId: string, traceId?: string | null) => {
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
      let saved: CopilotFeedbackView;
      if (traceId) {
        await submitAiStructuredFeedback({
          trace_id: traceId,
          message_id: msgId,
          vote: "thumbs_up",
          tags: [],
          comment: "",
        });
        saved = {
          id: 0,
          message_id: msgId,
          rating: "good",
          corrected_answer: null,
          note: null,
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        };
      } else {
        saved = await submitCopilotFeedback(msgId, { rating: "good" });
      }
      setFeedbackByMsg((prev) => ({ ...prev, [msgId]: saved }));
      if (badEditorMsgId === msgId) {
        setBadEditorMsgId(null);
        setBadCorrectionDraft("");
        setBadNoteDraft("");
        setBadTagsDraft([]);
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
    setBadTagsDraft([]);
    setFeedbackErrorByMsg((prev) => {
      if (!prev[msgId]) {
        return prev;
      }
      const next = { ...prev };
      delete next[msgId];
      return next;
    });
  };

  const handleSaveBadFeedback = async (msgId: string, traceId?: string | null) => {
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
      let saved: CopilotFeedbackView;
      if (traceId) {
        await submitAiStructuredFeedback({
          trace_id: traceId,
          message_id: msgId,
          vote: "thumbs_down",
          tags: badTagsDraft,
          comment: badNoteDraft.trim(),
          corrected_answer: badCorrectionDraft.trim() || null,
        });
        saved = {
          id: 0,
          message_id: msgId,
          rating: "bad",
          corrected_answer: badCorrectionDraft.trim() || null,
          note: badNoteDraft.trim() || null,
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        };
      } else {
        saved = await submitCopilotFeedback(msgId, {
          rating: "bad",
          corrected_answer: badCorrectionDraft.trim() || null,
          note: badNoteDraft.trim() || null,
        });
      }
      setFeedbackByMsg((prev) => ({ ...prev, [msgId]: saved }));
      setBadEditorMsgId(null);
      setBadCorrectionDraft("");
      setBadNoteDraft("");
      setBadTagsDraft([]);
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

  // Keep references used without ESLint unused-var warnings
  void _hardware;
  void _mlStatus;
  void _modelHubStatus;
  void _onOpenModelHub;

  const suggestions = [
    `Разбери @portfolio`,
    `Стакан и уровни @${activeTicker}`,
    `Проверь лимиты @risk`,
    `Собери заявку на покупку @${activeTicker} с риском 1%`,
  ];

  const canSend = (prompt.trim().length > 0 || Boolean(pendingAttachment)) && !loading;

  return (
    <aside
      className={
        fullscreen
          ? "fixed inset-4 z-[95] rounded-xl border border-[var(--border-strong)] shadow-2xl bg-[var(--bg-surface)] flex flex-col min-h-0 overflow-hidden"
          : "w-[360px] shrink-0 bg-[var(--bg-surface)] flex flex-col min-h-0 overflow-hidden"
      }
      data-testid="copilot-panel"
      data-fullscreen={fullscreen ? "true" : "false"}
    >
      {/* Minimal Header (slim utility strip when embedded in Dockview / DetachedWindow) */}
      <div
        className={`${
          embedded ? "h-7 px-2" : "h-9 px-3"
        } shrink-0 border-b border-[var(--border-subtle)] flex items-center justify-between gap-2`}
      >
        {embedded ? (
          <div className="flex items-center gap-1.5 min-w-0">
            <span className="text-[10px] font-mono text-[var(--text-muted)] truncate">
              @{activeTicker} · {timeframe.toUpperCase()}
            </span>
          </div>
        ) : (
          <div className="flex items-center gap-1.5 min-w-0">
            <Sparkles className="h-3.5 w-3.5 text-[var(--text-secondary)] shrink-0" strokeWidth={1.5} />
            <span className="text-[12.5px] font-semibold text-[var(--text-primary)] truncate">AI Copilot</span>
            <kbd className="px-1.5 py-0.5 rounded bg-white/[0.05] text-[9.5px] font-mono text-[var(--text-muted)] shrink-0">
              Ctrl+K
            </kbd>
          </div>
        )}

        <div className="flex items-center gap-0.5 shrink-0">
          {onOpenTraderRules && (
            <button
              type="button"
              onClick={onOpenTraderRules}
              data-testid="copilot-open-rules-btn"
              title="Правила трейдера (.traderules)"
              aria-label="Правила трейдера"
              className="h-5 px-1.5 rounded-md border border-transparent hover:bg-white/[0.06] flex items-center gap-1 text-[10px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <BookOpen className="h-3 w-3" strokeWidth={1.5} />
              <span>Правила</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => setFullscreen((prev) => !prev)}
            data-testid="copilot-fullscreen-btn"
            aria-pressed={fullscreen}
            title={fullscreen ? "Свернуть из полноэкранного режима" : "Развернуть Copilot"}
            aria-label={fullscreen ? "Свернуть Copilot" : "Развернуть Copilot"}
            className="h-5 w-5 rounded-md border border-transparent hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
          >
            {fullscreen ? (
              <Minimize2 className="h-3 w-3" strokeWidth={1.5} />
            ) : (
              <Maximize2 className="h-3 w-3" strokeWidth={1.5} />
            )}
          </button>
          {onClearHistory && (
            <button
              type="button"
              onClick={() => void handleClear()}
              disabled={localClearing || messages.length === 0}
              data-testid="copilot-clear-history-btn"
              title="Очистить историю диалога"
              aria-label="Очистить историю диалога"
              className="h-5 w-5 rounded-md border border-transparent hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[#EF4444] disabled:opacity-35 disabled:cursor-not-allowed cursor-pointer"
            >
              <Trash2 className="h-3 w-3" strokeWidth={1.5} />
            </button>
          )}
          {onPopOut && (
            <button
              type="button"
              onClick={onPopOut}
              data-testid="copilot-popout-btn"
              title="Вынести AI Copilot в отдельное окно"
              aria-label="Вынести AI Copilot в отдельное окно"
              className="h-5 w-5 rounded-md border border-transparent hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <ExternalLink className="h-3 w-3" strokeWidth={1.5} />
            </button>
          )}
          {!embedded && (
            <button
              type="button"
              onClick={onClose}
              className="h-6 w-6 rounded-md border border-transparent hover:bg-white/[0.06] flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
              title="Свернуть панель Copilot"
              aria-label="Свернуть панель Copilot"
            >
              <PanelRightClose className="h-3.5 w-3.5" strokeWidth={1.5} />
            </button>
          )}
        </div>
      </div>

      {/* Spacious Messages area */}
      <div
        data-testid="copilot-messages-scroll"
        className="flex-1 min-h-0 overflow-y-auto px-3 py-2.5 space-y-2.5"
      >
        {messages.length === 0 && !loading && (
          <div className="space-y-3 pt-1">
            <div className="rounded-2xl tc-subtle-surface p-3.5 space-y-1.5">
              <div className="text-[12px] font-semibold text-[#FAFAFA]">
                Готов к работе с {activeTicker}
              </div>
              <p className="text-[11px] text-[#A1A1AA] leading-relaxed">
                Используйте <span className="font-mono text-[#FAFAFA]">@</span> для контекста
                (тикеры, <span className="font-mono text-[#FAFAFA]">@portfolio</span>,{" "}
                <span className="font-mono text-[#FAFAFA]">@risk</span>,{" "}
                <span className="font-mono text-[#FAFAFA]">@orderbook</span>,{" "}
                <span className="font-mono text-[#FAFAFA]">@journal</span>) или прикрепите снимок
                графика.
              </p>
            </div>

            {/* Empty-state Quick Chips */}
            <div className="space-y-1.5">
              <div className="text-[9.5px] uppercase tracking-wider text-[#71717A] px-0.5">
                Быстрый анализ
              </div>
              <div
                data-testid="copilot-quick-chips"
                className="flex flex-wrap items-center gap-1.5"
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
                          err instanceof Error
                            ? err.message
                            : "Не удалось отправить запрос Copilot",
                        );
                      });
                    } else {
                      setPrompt(text);
                      setMentionQuery(null);
                      inputRef.current?.focus();
                    }
                  }}
                  className="shrink-0 px-2.5 py-1 rounded-md bg-white/[0.06] hover:bg-white/[0.1] text-[10.5px] font-medium text-[var(--text-primary)] transition-colors cursor-pointer disabled:opacity-50"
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
                    className="shrink-0 px-2.5 py-1 rounded-full bg-white/[0.04] hover:bg-white/[0.08] text-[10.5px] text-[#E4E4E7] hover:text-[#FAFAFA] transition-colors cursor-pointer"
                  >
                    {chip.text}
                  </button>
                ))}
              </div>
            </div>

            <div className="space-y-1.5">
              <div className="text-[9.5px] uppercase tracking-wider text-[#71717A] px-0.5">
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
                    className="w-full text-left px-3 py-2 rounded-xl bg-white/[0.025] hover:bg-white/[0.06] text-[11px] text-[#E4E4E7] transition-colors cursor-pointer"
                  >
                    {text}
                  </button>
                ))}
              </div>
            </div>

            {workspaceAiContext && (
              <div data-testid="copilot-workspace-context" className="space-y-1.5 pt-1">
                <div
                  data-testid="copilot-workspace-summary"
                  className="text-[10px] text-[var(--text-muted)] truncate font-mono"
                >
                  {workspaceAiContext.summaryLine}
                </div>
                <div className="flex flex-wrap gap-1" data-testid="copilot-quick-prompts">
                  {workspaceAiContext.quickPrompts.map((chip) => (
                    <button
                      key={chip}
                      type="button"
                      onClick={() => {
                        setPrompt(chip);
                        inputRef.current?.focus();
                      }}
                      className="px-2 py-0.5 rounded-md bg-white/[0.04] hover:bg-white/[0.09] border border-[var(--border-subtle)] text-[10px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] transition-colors cursor-pointer text-left"
                    >
                      {chip}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {messages.map((msg) => {
          const isUser = msg.role === "user";
          if (isUser) {
            return (
              <div key={msg.id} className="flex flex-col items-end gap-1">
                <div className="max-w-[92%] rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-subtle)] px-3 py-2 space-y-1.5">
                  {(msg.mentions.length > 0 || msg.attachment_meta?.has_screenshot) && (
                    <div className="flex flex-wrap gap-1">
                      {msg.mentions.map((mention) => (
                        <span
                          key={`${msg.id}-${mention}`}
                          className="px-1.5 py-0.25 rounded bg-white/[0.06] font-mono text-[9.5px] text-[#A1A1AA]"
                        >
                          {mention.startsWith("@") ? mention : `@${mention}`}
                        </span>
                      ))}
                      {msg.attachment_meta?.has_screenshot && (
                        <span className="px-1.5 py-0.25 rounded bg-white/[0.06] text-[9.5px] text-[#A1A1AA] flex items-center gap-1">
                          <ImageIcon className="h-2.5 w-2.5" />
                          {msg.attachment_meta.source === "screen_snip" ? "Экран" : "График"}
                          {msg.attachment_meta.width && msg.attachment_meta.height
                            ? ` · ${msg.attachment_meta.width}×${msg.attachment_meta.height}`
                            : ""}
                        </span>
                      )}
                    </div>
                  )}
                  <div className="text-[11.5px] text-[#FAFAFA] whitespace-pre-wrap break-words leading-snug">
                    {msg.content}
                  </div>
                </div>
                <span className="text-[9px] text-[#71717A] font-num px-1">
                  {formatTimeShort(msg.created_at)}
                </span>
              </div>
            );
          }

          return (
            <div key={msg.id} data-testid={`copilot-assistant-${msg.id}`} className="space-y-1.5">
              <div className="rounded-lg bg-white/[0.025] px-3 py-2.5 space-y-2">
                {msg.reasoning_steps && msg.reasoning_steps.length > 0 && (
                  <ReasoningStepsTimeline
                    steps={msg.reasoning_steps}
                    activeSkill={msg.active_skill ?? null}
                  />
                )}
                {msg.tool_trace.length > 0 && <ToolTraceBar entries={msg.tool_trace} />}

                {msg.content && <FormattedMessageText text={msg.content} />}

                {msg.order_diff && (() => {
                  const diff = msg.order_diff;
                  const normalizedActive = activeTicker.trim().toUpperCase();
                  const isStaleForeignBlockedDraft =
                    diff.status === "DRAFT" &&
                    diff.verdict === "BLOCK" &&
                    Boolean(normalizedActive) &&
                    diff.ticker.trim().toUpperCase() !== normalizedActive;
                  const isExpanded = Boolean(expandedStaleDiffIds[diff.id]);
                  if (isStaleForeignBlockedDraft && !isExpanded) {
                    return (
                      <div
                        data-testid={`stale-diff-collapsed-${diff.id}`}
                        className="flex items-center justify-between gap-2 rounded-md border border-white/[0.06] bg-white/[0.02] px-2.5 py-1.5 text-[10.5px] text-[var(--text-secondary)]"
                      >
                        <span className="truncate">
                          Устаревший черновик{" "}
                          <span className="font-mono text-[var(--text-primary)]">
                            {diff.ticker}
                          </span>{" "}
                          (BLOCK) скрыт — активный тикер{" "}
                          <span className="font-mono text-[var(--text-primary)]">
                            {normalizedActive}
                          </span>
                        </span>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <button
                            type="button"
                            data-testid={`stale-diff-expand-${diff.id}`}
                            onClick={() =>
                              setExpandedStaleDiffIds((prev) => ({ ...prev, [diff.id]: true }))
                            }
                            className="text-[10px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] underline-offset-2 hover:underline cursor-pointer"
                          >
                            Показать
                          </button>
                          {onRejectDiff && (
                            <button
                              type="button"
                              onClick={() => void onRejectDiff(diff.id)}
                              disabled={diffBusyId === diff.id}
                              className="text-[10px] text-[var(--text-muted)] hover:text-[#EF4444] cursor-pointer disabled:opacity-40"
                            >
                              Убрать
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  }
                  return (
                    <OrderDiffCard
                      diff={diff}
                      tradingHalted={tradingHalted}
                      busy={diffBusyId === diff.id}
                      onShowOnChart={onShowDiffOnChart}
                      onApprove={onApproveDiff}
                      onReject={onRejectDiff}
                    />
                  );
                })()}

                {!msg.order_diff &&
                  msg.chart_annotations &&
                  msg.chart_annotations.length > 0 &&
                  onShowAnnotations && (
                    <button
                      type="button"
                      onClick={() => onShowAnnotations(msg.chart_annotations!)}
                      data-testid="copilot-show-annotations-btn"
                      className="w-full h-7 px-2.5 rounded-md bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[#FAFAFA] text-[10.5px] font-medium flex items-center justify-center gap-1.5 transition-colors cursor-pointer"
                    >
                      <Layers className="h-3 w-3 shrink-0" strokeWidth={1.5} />
                      <span>Показать уровни на графике</span>
                    </button>
                  )}

                {msg.role === "assistant" && msg.artifacts && msg.artifacts.length > 0 && (
                  <div className="space-y-1.5" data-testid="copilot-artifacts-list">
                    {msg.artifacts.map((art) => (
                      <AiArtifactCard
                        key={art.artifact_id}
                        artifact={art}
                        brokerMode={brokerMode}
                        onApplied={onArtifactApplied}
                      />
                    ))}
                  </div>
                )}

                {msg.role === "assistant" &&
                  ((msg.citations && msg.citations.length > 0) ||
                    (msg.pinnable_widget && onPinWidget)) && (
                    <div
                      className="flex flex-wrap items-center gap-1 pt-1"
                      data-testid="copilot-citations-row"
                    >
                      {(msg.citations ?? []).map((cit) => (
                        <button
                          key={cit.id}
                          type="button"
                          data-testid={`copilot-citation-${cit.id}`}
                          onClick={() => {
                            if (cit.citation_kind === "document") {
                              setPreviewDocCit((prev) => (prev?.id === cit.id ? null : cit));
                            } else {
                              onCitationClick?.(cit);
                            }
                          }}
                          className="px-1.5 py-0.5 rounded text-[9.5px] bg-white/[0.05] hover:bg-[var(--color-accent-tint)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
                        >
                          [{cit.label}]
                        </button>
                      ))}
                      {msg.pinnable_widget && onPinWidget && (
                        <button
                          type="button"
                          data-testid="copilot-pin-widget-btn"
                          onClick={() => void onPinWidget(msg.pinnable_widget!)}
                          className="ml-auto px-2 py-0.5 rounded text-[9.5px] bg-[var(--color-accent-tint)] hover:bg-[var(--color-accent)] text-[var(--color-accent)] hover:text-[var(--text-primary)] transition-colors cursor-pointer font-medium"
                        >
                          На рабочий стол
                        </button>
                      )}
                    </div>
                  )}

                {msg.role === "assistant" &&
                  previewDocCit &&
                  (msg.citations ?? []).some((c) => c.id === previewDocCit.id) && (
                    <div
                      data-testid="doc-citation-preview"
                      className="rounded-lg bg-[var(--bg-canvas)] border border-[var(--border-strong)] p-2.5 space-y-1 text-[10.5px]"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-[var(--text-primary)] truncate">
                          {previewDocCit.filename || previewDocCit.label}
                          {previewDocCit.page ? ` · стр. ${previewDocCit.page}` : ""}
                        </span>
                        <button
                          type="button"
                          aria-label="Закрыть предпросмотр цитаты"
                          onClick={() => setPreviewDocCit(null)}
                          className="text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                        >
                          <X className="h-3 w-3" strokeWidth={1.5} />
                        </button>
                      </div>
                      <p className="text-[var(--text-secondary)] leading-snug whitespace-pre-wrap break-words">
                        {previewDocCit.excerpt || "Фрагмент недоступен."}
                      </p>
                      {(previewDocCit.metric_hint || previewDocCit.bbox) && (
                        <div className="flex flex-wrap gap-2 text-[9px] font-mono text-[var(--text-muted)]">
                          {previewDocCit.metric_hint && <span>{previewDocCit.metric_hint}</span>}
                          {previewDocCit.bbox && (
                            <span>
                              bbox: x0={previewDocCit.bbox.x0} top={previewDocCit.bbox.top}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  )}

                <div className="flex items-center justify-between gap-2 pt-1 border-t border-white/[0.05] text-[9px] text-[#71717A]">
                  <span className="font-mono truncate">
                    {msg.provider ?? "fallback_deterministic"}
                  </span>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {msg.role === "assistant" && (
                      <div className="flex items-center gap-0.5">
                        <button
                          type="button"
                          onClick={() => void handleFeedbackGood(msg.id, msg.trace_id)}
                          disabled={feedbackBusyId === msg.id}
                          data-testid={`feedback-good-${msg.id}`}
                          aria-label="Полезный ответ"
                          aria-pressed={feedbackByMsg[msg.id]?.rating === "good"}
                          title="Полезный ответ (в датасет LoRA)"
                          className={`h-5 w-5 rounded-md flex items-center justify-center transition-colors cursor-pointer disabled:opacity-50 ${
                            feedbackByMsg[msg.id]?.rating === "good"
                              ? "bg-emerald-500/18 text-emerald-300"
                              : "text-[#71717A] hover:text-emerald-300 hover:bg-white/[0.06]"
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
                          className={`h-5 w-5 rounded-md flex items-center justify-center transition-colors cursor-pointer disabled:opacity-50 ${
                            feedbackByMsg[msg.id]?.rating === "bad"
                              ? "bg-rose-500/18 text-rose-300"
                              : "text-[#71717A] hover:text-rose-300 hover:bg-white/[0.06]"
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
                    className="rounded-xl bg-black/30 p-2.5 space-y-1.5"
                  >
                    <div className="flex flex-wrap gap-1" data-testid={`feedback-tags-${msg.id}`}>
                      {FEEDBACK_TAGS.map((tag) => {
                        const active = badTagsDraft.includes(tag);
                        return (
                          <button
                            key={tag}
                            type="button"
                            aria-pressed={active}
                            onClick={() =>
                              setBadTagsDraft((prev) =>
                                prev.includes(tag)
                                  ? prev.filter((t) => t !== tag)
                                  : [...prev, tag],
                              )
                            }
                            className={`px-1.5 py-0.5 rounded text-[9.5px] cursor-pointer transition-colors ${
                              active
                                ? "bg-[var(--color-down-tint)] text-[var(--color-down)]"
                                : "bg-white/[0.05] text-[var(--text-secondary)] hover:bg-white/[0.1]"
                            }`}
                          >
                            {tag}
                          </button>
                        );
                      })}
                    </div>
                    <textarea
                      rows={2}
                      value={badCorrectionDraft}
                      onChange={(e) => setBadCorrectionDraft(e.target.value)}
                      placeholder="Как было бы лучше ответить? (для LoRA)"
                      data-testid={`feedback-correction-${msg.id}`}
                      className="w-full resize-none rounded-md border border-white/[0.08] bg-[#18181B] px-2 py-1.5 text-[10.5px] text-[#FAFAFA] placeholder:text-[#71717A] focus:border-white/[0.22] focus:outline-none leading-snug"
                    />
                    <input
                      type="text"
                      value={badNoteDraft}
                      onChange={(e) => setBadNoteDraft(e.target.value)}
                      placeholder="Короткий комментарий (необязательно)"
                      data-testid={`feedback-note-${msg.id}`}
                      className="w-full h-7 rounded-md border border-white/[0.08] bg-[#18181B] px-2 text-[10px] text-[#FAFAFA] placeholder:text-[#71717A] focus:border-white/[0.22] focus:outline-none"
                    />
                    <div className="flex items-center justify-end gap-1.5">
                      <button
                        type="button"
                        onClick={() => {
                          setBadEditorMsgId(null);
                          setBadCorrectionDraft("");
                          setBadNoteDraft("");
                          setBadTagsDraft([]);
                        }}
                        className="h-6 px-2.5 rounded-md bg-transparent hover:bg-white/[0.06] text-[10px] text-[#A1A1AA] hover:text-[#FAFAFA] cursor-pointer"
                      >
                        Отмена
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleSaveBadFeedback(msg.id, msg.trace_id)}
                        disabled={feedbackBusyId === msg.id}
                        data-testid={`feedback-save-${msg.id}`}
                        className="h-6 px-2.5 rounded-md bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[10px] font-medium text-[#09090B] cursor-pointer disabled:opacity-50"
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
          <div
            data-testid="copilot-streaming-message"
            className="rounded-lg bg-white/[0.03] px-3 py-2.5 space-y-2 text-[11px] text-[#A1A1AA]"
          >
            {streamingSteps.length > 0 ? (
              <ReasoningStepsTimeline
                steps={streamingSteps}
                streaming
                activeSkill={streamingActiveSkill}
                defaultExpanded
              />
            ) : (
              <div className="flex items-center gap-2">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-[#A1A1AA] shrink-0" strokeWidth={1.5} />
                <span>Анализирую контекст и вызываю инструменты…</span>
              </div>
            )}
            {streamingText && <FormattedMessageText text={streamingText} />}
          </div>
        )}

        <div ref={scrollEndRef} />
      </div>

      {/* Notices / Errors */}
      {(inlineNotice || sendError) && (
        <div className="shrink-0 px-3 pb-1.5 space-y-1">
          {inlineNotice && (
            <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-[10px] text-amber-200 flex items-start justify-between gap-1.5">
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
            <div className="rounded-xl border border-rose-500/35 bg-rose-500/12 px-2.5 py-1.5 text-[10px] text-rose-200 flex items-start justify-between gap-1.5">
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

      {/* Floating Cursor-Style Composer */}
      <div className="relative px-2.5 pb-2.5 pt-1 shrink-0 space-y-1.5">
        {/* /-playbook autocomplete dropdown */}
        {prompt.startsWith("/") && !prompt.includes(" ") && onRunPlaybook && (
          <div
            data-testid="playbook-autocomplete"
            className="absolute bottom-full left-2.5 right-2.5 mb-1.5 max-h-48 overflow-y-auto rounded-xl bg-[var(--bg-elevated)] border border-[var(--border-strong)] shadow-2xl shadow-black/60 z-30 py-1"
          >
            {(playbooks.length > 0 ? playbooks : DEFAULT_SLASH_PLAYBOOKS)
              .filter((pb) => {
                const q = prompt.slice(1).toLowerCase();
                return !q || pb.slug.toLowerCase().includes(q) || pb.title.toLowerCase().includes(q);
              })
              .map((pb) => (
                <button
                  key={pb.slug}
                  type="button"
                  data-testid={`playbook-option-${pb.slug}`}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    setPrompt("");
                    setSendError(null);
                    void Promise.resolve(onRunPlaybook(pb.slug)).catch((err: unknown) => {
                      setPrompt(`/${pb.slug}`);
                      setSendError(err instanceof Error ? err.message : `Не удалось запустить /${pb.slug}`);
                    });
                  }}
                  className="w-full px-3 py-1.5 flex items-center justify-between gap-2 text-left text-[11px] hover:bg-white/[0.07] cursor-pointer"
                >
                  <span className="font-mono font-medium text-[var(--color-accent)]">
                    /{pb.slug}
                  </span>
                  <span className="text-[10px] text-[var(--text-secondary)] truncate">
                    {pb.title}
                  </span>
                </button>
              ))}
          </div>
        )}

        {/* @-autocomplete dropdown */}
        {autocompleteOpen && (
          <div
            data-testid="mention-autocomplete"
            className="absolute bottom-full left-2.5 right-2.5 mb-1.5 max-h-48 overflow-y-auto rounded-2xl tc-glass shadow-2xl shadow-black/60 z-30 py-1.5"
          >
            {mentionCandidates.map((item, idx) => {
              const selected = idx === mentionIndex;
              return (
                <button
                  key={item.token}
                  type="button"
                  data-testid={`copilot-mention-option-${item.token.slice(1)}`}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    insertMention(item);
                  }}
                  onMouseEnter={() => setMentionIndex(idx)}
                  className={`w-full px-3 py-1.5 flex items-center justify-between gap-2 text-left text-[11px] cursor-pointer ${
                    selected
                      ? "bg-white/[0.08] text-[#FAFAFA]"
                      : "text-[#A1A1AA] hover:bg-white/[0.04]"
                  }`}
                >
                  <span className="font-mono font-medium text-[#FAFAFA]">{item.token}</span>
                  <span className="text-[10px] text-[#71717A] truncate">{item.label}</span>
                </button>
              );
            })}
          </div>
        )}

        {/* Screenshot attachment preview */}
        {pendingAttachment && (
          <div
            data-testid="copilot-attachment-preview"
            className="rounded-xl bg-white/[0.04] p-1.5 flex items-center gap-2"
          >
            <img
              src={`data:${pendingAttachment.mimeType};base64,${pendingAttachment.base64}`}
              alt="Предпросмотр скриншота"
              className="h-10 w-16 object-cover rounded-md border border-white/[0.08] bg-[#09090B] shrink-0"
            />
            <div className="min-w-0 flex-1 text-[10px]">
              <div className="flex items-center gap-1.5 text-[#FAFAFA] font-medium">
                <Camera className="h-3 w-3 text-[#A1A1AA] shrink-0" strokeWidth={1.5} />
                <span>
                  {pendingAttachment.meta.source === "screen_snip" ? "Экран" : "График"}
                </span>
              </div>
              <div className="text-[#71717A] font-num truncate">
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
              className="h-6 w-6 rounded-lg hover:bg-white/[0.08] flex items-center justify-center text-[#A1A1AA] hover:text-rose-300 shrink-0 cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        <div className="rounded-lg bg-[var(--bg-elevated)] border border-[var(--border-subtle)] focus-within:border-[var(--border-strong)] transition-colors p-2 space-y-1.5">
          {/* Top row: compact single @TICKER chip + optional live chart context */}
          <div className="flex flex-wrap items-center gap-1">
            {attachedDocs.map((doc) => (
              <span
                key={doc.doc_id}
                data-testid={`copilot-attached-doc-${doc.doc_id}`}
                className="px-1.5 py-0.5 rounded bg-white/[0.08] text-[10px] text-[var(--text-primary)] inline-flex items-center gap-1"
              >
                <Paperclip className="h-2.5 w-2.5 text-[var(--color-accent)]" strokeWidth={1.5} />
                <span className="truncate max-w-[120px]">{doc.filename}</span>
                {onDetachDoc && (
                  <button
                    type="button"
                    aria-label={`Убрать документ ${doc.filename}`}
                    onClick={() => onDetachDoc(doc.doc_id)}
                    className="hover:text-[var(--color-down)] cursor-pointer"
                  >
                    <X className="h-2.5 w-2.5" strokeWidth={1.5} />
                  </button>
                )}
              </span>
            ))}
            {attachedWidgets.map((w) => (
              <span
                key={w.instance_id}
                data-testid={`copilot-attached-widget-${w.instance_id}`}
                className="px-1.5 py-0.5 rounded bg-[var(--color-accent-tint)] text-[10px] text-[var(--color-accent)] inline-flex items-center gap-1"
              >
                <span className="truncate max-w-[120px]">
                  {w.title}
                  {w.ticker ? ` · ${w.ticker}` : ""}
                </span>
                {onDetachWidget && (
                  <button
                    type="button"
                    aria-label={`Убрать ${w.title} из контекста`}
                    onClick={() => onDetachWidget(w.instance_id)}
                    className="hover:text-white cursor-pointer"
                  >
                    <X className="h-2.5 w-2.5" strokeWidth={1.5} />
                  </button>
                )}
              </span>
            ))}
            {chips
              .filter((chip) => chip.key === "ticker")
              .map((chip) => {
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
                    className={`px-1.5 py-0.5 rounded text-[10px] font-mono transition-colors cursor-pointer ${
                      active
                        ? "bg-white/[0.1] text-[var(--text-primary)]"
                        : "bg-white/[0.04] text-[var(--text-muted)] hover:text-[var(--text-secondary)]"
                    }`}
                  >
                    {chip.label}
                  </button>
                );
              })}

            {messages.length > 0 && showPromptsDrawer && workspaceAiContext && (
              <div
                data-testid="copilot-workspace-context"
                className="w-full flex flex-wrap gap-1 pt-0.5"
              >
                <div className="w-full text-[9.5px] text-[var(--text-muted)] truncate font-mono" data-testid="copilot-workspace-summary">
                  {workspaceAiContext.summaryLine}
                </div>
                <div className="flex flex-wrap gap-1" data-testid="copilot-quick-prompts">
                  {workspaceAiContext.quickPrompts.map((chip) => (
                    <button
                      key={chip}
                      type="button"
                      onClick={() => {
                        setPrompt(chip);
                        setShowPromptsDrawer(false);
                        inputRef.current?.focus();
                      }}
                      className="px-2 py-0.5 rounded-md bg-white/[0.04] hover:bg-white/[0.09] border border-[var(--border-subtle)] text-[10px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] transition-colors cursor-pointer text-left"
                    >
                      {chip}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {chartContext && (
              <div
                className="flex flex-wrap items-center gap-1"
                data-testid="copilot-chart-context-chips"
              >
                <span className="px-1.5 py-0.5 rounded bg-white/[0.04] text-[10px] font-mono text-[var(--text-secondary)]">
                  График: {chartContext.ticker} {chartContext.timeframe.toUpperCase()}
                  {chartContext.user_levels.length > 0
                    ? ` · ${formatLevelsCountRu(chartContext.user_levels.length)}`
                    : ""}
                </span>
                {chartContext.selection && (
                  <span
                    data-testid="copilot-selection-chip"
                    className="px-1.5 py-0.5 rounded bg-white/[0.08] text-[10px] font-mono text-[var(--text-primary)] inline-flex items-center gap-1"
                  >
                    <span>Выделено: {chartContext.selection.bars_count} баров</span>
                    {onClearSelection && (
                      <button
                        type="button"
                        onClick={onClearSelection}
                        aria-label="Убрать выделение из контекста"
                        className="text-[var(--text-secondary)] hover:text-white cursor-pointer"
                      >
                        <X className="h-2.5 w-2.5" strokeWidth={1.5} />
                      </button>
                    )}
                  </span>
                )}
              </div>
            )}
          </div>

          {/* Middle: compact 1-2 row auto-clean textarea */}
          <textarea
            ref={inputRef}
            rows={1}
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
            className="w-full min-h-[34px] max-h-[84px] resize-none bg-transparent text-[12px] text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus-visible:shadow-none leading-snug"
          />

          {/* Bottom toolbar inside composer (Model/RAM lives in StatusBar) */}
          <div className="flex items-center justify-between gap-1.5 pt-0.5">
            <div className="flex items-center gap-1 min-w-0">
              {messages.length > 0 && workspaceAiContext && (
                <button
                  type="button"
                  data-testid="copilot-toggle-prompts-btn"
                  aria-pressed={showPromptsDrawer}
                  aria-label="Быстрые подсказки"
                  title="Быстрые подсказки для текущего экрана"
                  onClick={() => setShowPromptsDrawer((prev) => !prev)}
                  className={`h-5 w-5 rounded inline-flex items-center justify-center cursor-pointer shrink-0 transition-colors ${
                    showPromptsDrawer
                      ? "bg-[var(--color-accent-tint)] text-[var(--color-accent)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
                  }`}
                >
                  <Sparkles className="h-3 w-3" strokeWidth={1.5} />
                </button>
              )}
              {activeToolsCount !== undefined && totalToolsCount !== undefined && (
                <span
                  data-testid="copilot-tools-budget-badge"
                  title={`Активно инструментов ИИ: ${activeToolsCount} из ${totalToolsCount} (экономия контекста LLM)`}
                  className="px-1.5 py-0.5 rounded bg-white/[0.05] text-[10px] font-mono tabular-nums text-[var(--text-muted)] shrink-0 whitespace-nowrap"
                >
                  {activeToolsCount}/{totalToolsCount}
                </span>
              )}
              <span
                data-testid="copilot-secondary-count"
                title="Виджеты на доске, доступные AI (ai_visible=true)"
                className="px-1.5 py-0.5 rounded bg-white/[0.05] text-[10px] text-[var(--text-secondary)] shrink-0 whitespace-nowrap"
              >
                Доска ({secondaryWidgets.length})
              </span>
              {onToggleGlobalData && (
                <button
                  type="button"
                  data-testid="copilot-global-data-toggle"
                  aria-pressed={globalDataEnabled}
                  aria-label="Глобальные данные"
                  title="Разрешить AI запрашивать глобальный каталог данных (read-only)"
                  onClick={onToggleGlobalData}
                  className={`h-5 px-1.5 rounded text-[10px] inline-flex items-center gap-1 cursor-pointer whitespace-nowrap shrink-0 transition-colors ${
                    globalDataEnabled
                      ? "bg-[var(--color-accent-tint)] text-[var(--color-accent)]"
                      : "text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-white/[0.06]"
                  }`}
                >
                  <Globe className="h-2.5 w-2.5" strokeWidth={1.5} />
                  <span className="hidden min-[1600px]:inline">Глобал</span>
                </button>
              )}
              {onOpenPlaybooksManager && (
                <button
                  type="button"
                  data-testid="copilot-open-playbooks-btn"
                  title="Плейбуки (/skills)"
                  onClick={onOpenPlaybooksManager}
                  className="h-5 px-1.5 rounded text-[10px] font-mono text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-white/[0.06] cursor-pointer whitespace-nowrap shrink-0"
                >
                  /
                </button>
              )}
            </div>

            <div className="flex items-center gap-1 shrink-0">
              {onOpenResearchDocs && (
                <button
                  type="button"
                  onClick={onOpenResearchDocs}
                  data-testid="copilot-attach-docs-btn"
                  title="Прикрепить документы / PDF (локальный BM25 RAG)"
                  aria-label="Прикрепить документы"
                  className="h-7 w-7 rounded-md border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] hover:text-[var(--text-primary)] flex items-center justify-center transition-colors cursor-pointer"
                >
                  <Paperclip className="h-3.5 w-3.5" strokeWidth={1.5} />
                </button>
              )}
              <button
                type="button"
                onClick={() => void handleSnip()}
                disabled={snipBusy}
                data-testid="copilot-snip-btn"
                title="Snip-to-Copilot: захватить экран (в desktop-версии Tauri)"
                aria-label="Снимок экрана в Copilot"
                className="h-7 w-7 rounded-md border border-transparent hover:bg-white/[0.06] text-[var(--text-secondary)] hover:text-[var(--text-primary)] flex items-center justify-center transition-colors cursor-pointer disabled:opacity-50"
              >
                {snipBusy ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={1.5} />
                ) : (
                  <Scissors className="h-3.5 w-3.5" strokeWidth={1.5} />
                )}
              </button>

              <button
                type="button"
                disabled={!canSend}
                onClick={() => void handleSend()}
                data-testid="copilot-send-btn"
                title="Отправить запрос Copilot (Enter)"
                aria-label="Отправить"
                className={`h-7 w-7 rounded-md flex items-center justify-center transition-colors shrink-0 ${
                  canSend
                    ? "bg-[#FAFAFA] hover:bg-white/90 text-[#09090B] cursor-pointer"
                    : "bg-white/[0.06] text-[var(--text-muted)] cursor-not-allowed"
                }`}
              >
                {loading ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={1.5} />
                ) : (
                  <ArrowUp className="h-3.5 w-3.5" strokeWidth={2} />
                )}
              </button>
            </div>
          </div>
        </div>
      </div>
    </aside>
  );
}
