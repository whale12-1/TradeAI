import { useEffect, useMemo, useRef, useState } from "react";
import {
  Blocks,
  Clock,
  Code2,
  Cpu,
  Database,
  Globe,
  HardDrive,
  Layers,
  LayoutDashboard,
  Loader2,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldAlert,
  SlidersHorizontal,
  TrendingUp,
  XCircle,
} from "lucide-react";
import { searchMarketInstruments } from "../lib/api";
import { DETACHABLE_WIDGET_TYPES, MODULE_WINDOW_DEFAULTS } from "../lib/tearoff";
import { toggleUiDensity } from "../lib/density";
import type { WidgetType } from "../lib/workspaceLayoutApi";
import { decimalSign, formatPercent, formatPrice, formatRub } from "../lib/format";
import type {
  BrokerMode,
  ProfilePreset,
  Quote,
  Timeframe,
  UniverseCounts,
  UserWorkspace,
  WideInstrument,
} from "../types/api";

type ExtensionsHubTab = "profiles" | "modules" | "storage" | "sdk" | "proxy" | "diagnostics";

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  quotes: Quote[];
  activeTicker: string;
  activeTimeframe: Timeframe;
  showVwap: boolean;
  showOrb: boolean;
  tradingHalted: boolean;
  brokerMode: BrokerMode;
  onSelectTicker: (ticker: string) => void;
  onSelectInstrument?: (item: WideInstrument) => void;
  universeCounts?: UniverseCounts | null;
  onSelectTimeframe: (tf: Timeframe) => void;
  onToggleVwap: () => void;
  onToggleOrb: () => void;
  onRefreshMoex: () => void;
  onOpenModelHub: () => void;
  onCancelAllOrders: () => void;
  onFlattenPosition?: () => void;
  onReversePosition?: () => void;
  onExportLora: () => void;
  onToggleKillSwitch: () => void;
  onResetPaper: () => void;
  profiles?: ProfilePreset[];
  workspaces?: UserWorkspace[];
  activeProfileId?: string | null;
  activeWorkspaceId?: string;
  onApplyProfile?: (profileId: string) => void;
  onSelectWorkspace?: (workspaceId: string) => void;
  onOpenExtensionsHub?: (tab?: ExtensionsHubTab) => void;
  onOpenJournal?: () => void;
  onCreateAlert?: () => void;
  onToggleCopilot?: () => void;
  onOpenHotkeys?: () => void;
  onOpenDailyBrief?: () => void;
  onOpenAccountMargin?: () => void;
  onOpenCalendar?: () => void;
  onOpenNotifications?: () => void;
  onOpenNotificationSettings?: () => void;
  onOpenPocket?: () => void;
  /** Stage 22-2B — authenticated sanitized diagnostics ZIP download. */
  onDownloadDiagnostics?: () => void;
  /** Stage 23 — modular workspace catalog, presets, and reset. */
  onOpenWidgetCatalog?: () => void;
  onApplyLayoutPreset?: (presetId: "classic" | "scalping" | "quad_charts" | "ai_research" | "bonds") => void;
  onResetLayout?: () => void;
  /** Stage 24/25 — AI Playbooks, Trader Rules, Quant Investigator, and Read-Only MCP Server. */
  onOpenPlaybooks?: () => void;
  onOpenTraderRules?: () => void;
  onOpenQuantInvestigator?: () => void;
  /** Stage 29B — pop out any of the 15 allowlisted modules into its own native window. */
  onPopOutModule?: (widget: WidgetType) => void;
}

type CommandGroup = "actions" | "profiles" | "workspaces" | "timeframes" | "tickers" | "remote";

interface PaletteItem {
  id: string;
  group: CommandGroup;
  label: string;
  sublabel?: string;
  badge?: string;
  badgeClass?: string;
  meta?: string;
  changePct?: string | null;
  turnoverText?: string | null;
  hint?: string;
  keywords: string;
  active?: boolean;
  execute: () => void;
}

const GROUP_LABELS: Record<CommandGroup, string> = {
  actions: "Быстрые команды",
  profiles: "Профили",
  workspaces: "Рабочие столы",
  timeframes: "Таймфреймы",
  tickers: "Тикеры и фьючерсы",
  remote: "Весь рынок MOEX · FORTS · Облигации",
};

const FORTS_TICKERS = new Set(["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF"]);

function isFuturesQuote(q: Quote): boolean {
  return q.asset_class === "futures" || q.board === "RFUD" || FORTS_TICKERS.has(q.ticker);
}

/** Pure string-slicing compact RUB formatter (zero JS financial math). */
function formatCompactRub(value: string | number | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  const raw = String(value).trim();
  const match = raw.match(/^([+-]?)(\d+)(?:\.(\d+))?$/);
  if (!match) return null;
  const sign = match[1] === "-" ? "−" : "";
  const intPart = (match[2] ?? "0").replace(/^0+(?=\d)/, "");
  if (intPart === "0") {
    return "0\u00A0₽";
  }
  if (intPart.length >= 10) {
    const whole = intPart.slice(0, -9);
    const frac = intPart.slice(-9, -8);
    return frac && frac !== "0"
      ? `${sign}${whole},${frac}\u00A0млрд\u00A0₽`
      : `${sign}${whole}\u00A0млрд\u00A0₽`;
  }
  if (intPart.length >= 7) {
    const whole = intPart.slice(0, -6);
    const frac = intPart.slice(-6, -5);
    return frac && frac !== "0"
      ? `${sign}${whole},${frac}\u00A0млн\u00A0₽`
      : `${sign}${whole}\u00A0млн\u00A0₽`;
  }
  if (intPart.length >= 4) {
    const whole = intPart.slice(0, -3);
    return `${sign}${whole}\u00A0тыс.\u00A0₽`;
  }
  const formatted = formatRub(raw, 0);
  return formatted === "—" ? null : formatted;
}

function wideInstrumentBadge(item: WideInstrument): { label: string; className: string } {
  if (item.asset_class === "futures" || item.board === "RFUD") {
    return {
      label: "FORTS",
      className: "border-amber-500/35 bg-amber-500/12 text-amber-300",
    };
  }
  if (item.asset_class === "bond") {
    return {
      label: item.board === "TQOB" ? "ОФЗ" : "Облиг.",
      className: "border-blue-500/25 bg-[#3B82F6]/[0.12] text-blue-400",
    };
  }
  if (item.asset_class === "index") {
    return {
      label: "ИНД",
      className: "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA]",
    };
  }
  return {
    label: item.board ? `Акция · ${item.board}` : "Акция · TQBR",
    className: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  };
}

/** Simple case-insensitive substring + subsequence fuzzy ranker (lower is better, null = no match). */
function fuzzyScore(text: string, query: string): number | null {
  const haystack = text.toLowerCase();
  const needle = query.toLowerCase();
  if (!needle) return 0;

  const exactIdx = haystack.indexOf(needle);
  if (exactIdx !== -1) {
    return exactIdx === 0 ? 0 : 10 + exactIdx;
  }

  let hi = 0;
  let score = 100;
  let lastMatch = -1;
  for (let ni = 0; ni < needle.length; ni++) {
    const ch = needle[ni]!;
    const found = haystack.indexOf(ch, hi);
    if (found === -1) {
      return null;
    }
    if (lastMatch !== -1 && found > lastMatch + 1) {
      score += found - lastMatch;
    }
    lastMatch = found;
    hi = found + 1;
  }
  return score;
}

export function CommandPalette({
  open,
  onClose,
  quotes,
  activeTicker,
  activeTimeframe,
  showVwap,
  showOrb,
  tradingHalted,
  brokerMode,
  onSelectTicker,
  onSelectInstrument,
  universeCounts = null,
  onSelectTimeframe,
  onToggleVwap,
  onToggleOrb,
  onRefreshMoex,
  onOpenModelHub,
  onCancelAllOrders,
  onFlattenPosition,
  onReversePosition,
  onExportLora,
  onToggleKillSwitch,
  onResetPaper,
  profiles = [],
  workspaces = [],
  activeProfileId = null,
  activeWorkspaceId,
  onApplyProfile,
  onSelectWorkspace,
  onOpenExtensionsHub,
  onOpenJournal,
  onCreateAlert,
  onToggleCopilot,
  onOpenHotkeys,
  onOpenDailyBrief,
  onOpenAccountMargin,
  onOpenCalendar,
  onOpenNotifications,
  onOpenNotificationSettings,
  onOpenPocket,
  onDownloadDiagnostics,
  onOpenWidgetCatalog,
  onApplyLayoutPreset,
  onResetLayout,
  onOpenPlaybooks,
  onOpenTraderRules,
  onOpenQuantInvestigator,
  onPopOutModule,
}: CommandPaletteProps) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const [remoteItems, setRemoteItems] = useState<WideInstrument[]>([]);
  const [remoteLoading, setRemoteLoading] = useState(false);
  const [remoteCounts, setRemoteCounts] = useState<UniverseCounts | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);

  useEffect(() => {
    if (open) {
      setQuery("");
      setActiveIndex(0);
      setRemoteItems([]);
      setRemoteLoading(false);
      requestAnimationFrame(() => {
        inputRef.current?.focus();
      });
    }
  }, [open]);

  const localTickerSet = useMemo(() => {
    const set = new Set<string>();
    for (const q of quotes) {
      set.add(q.ticker.toUpperCase());
    }
    return set;
  }, [quotes]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const trimmed = query.trim();
    if (trimmed.length < 1) {
      setRemoteItems([]);
      setRemoteLoading(false);
      return;
    }
    let cancelled = false;
    setRemoteLoading(true);
    const timer = window.setTimeout(() => {
      Promise.resolve(searchMarketInstruments(trimmed, "all", 25))
        .then((res) => {
          if (cancelled) return;
          const items = Array.isArray(res?.items) ? res.items : [];
          setRemoteItems(items);
          if (res?.universe_counts) {
            setRemoteCounts(res.universe_counts);
          }
        })
        .catch(() => {
          if (cancelled) return;
          setRemoteItems([]);
        })
        .finally(() => {
          if (!cancelled) {
            setRemoteLoading(false);
          }
        });
    }, 120);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, query]);

  const allItems = useMemo<PaletteItem[]>(() => {
    const tickerItems: PaletteItem[] = quotes.map((q) => {
      const futures = isFuturesQuote(q);
      return {
        id: `ticker-${q.ticker}`,
        group: "tickers",
        label: q.ticker,
        sublabel: q.name,
        badge: futures ? "FORTS" : q.is_index ? "ИНД" : q.board ? `Акция · ${q.board}` : "Акция",
        badgeClass: futures
          ? "border-amber-500/35 bg-amber-500/12 text-amber-300"
          : q.is_index
            ? "border-white/[0.12] bg-white/[0.08] text-[#FAFAFA]"
            : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
        meta: formatPrice(q.last_price),
        changePct: q.change_pct,
        keywords: `${q.ticker} ${q.name} ${q.sector} ${q.board ?? ""} ${futures ? "forts фьючерс futures" : ""}`,
        active: q.ticker === activeTicker,
        execute: () => onSelectTicker(q.ticker),
      };
    });

    const tfItems: PaletteItem[] = (
      [
        { tf: "1m", label: "Таймфрейм 1m", hint: "1" },
        { tf: "5m", label: "Таймфрейм 5m", hint: "2" },
        { tf: "15m", label: "Таймфрейм 15m", hint: "3" },
        { tf: "1h", label: "Таймфрейм 1H", hint: "4" },
        { tf: "1d", label: "Таймфрейм 1D", hint: "5" },
      ] as const
    ).map((entry) => ({
      id: `tf-${entry.tf}`,
      group: "timeframes",
      label: entry.label,
      hint: entry.hint,
      keywords: `tf timeframe таймфрейм ${entry.tf}`,
      active: activeTimeframe === entry.tf,
      execute: () => onSelectTimeframe(entry.tf),
    }));

    const actionItems: PaletteItem[] = [
      {
        id: "action-toggle-density",
        group: "actions" as const,
        label: "Переключить плотность интерфейса (компактно / просторно)",
        sublabel: "Отступы строк в таблицах скринера, стакана и журнала",
        keywords: "density плотность компактно просторно таблицы",
        execute: () => {
          toggleUiDensity();
        },
      },
      ...(onOpenWidgetCatalog
        ? [
            {
              id: "action-open-widget-catalog",
              group: "actions" as const,
              label: "+ Виджет (каталог модулей)",
              sublabel: "Добавить график, DOM Pro, скринер, новости или AI-виджет",
              keywords: "widget виджет добавить каталог модуль dockview",
              execute: onOpenWidgetCatalog,
            },
          ]
        : []),
      ...(onApplyLayoutPreset
        ? [
            {
              id: "action-preset-classic",
              group: "actions" as const,
              label: "Раскладка: Классический",
              keywords: "layout preset раскладка классический classic",
              execute: () => onApplyLayoutPreset("classic"),
            },
            {
              id: "action-preset-scalping",
              group: "actions" as const,
              label: "Раскладка: Скальпинг",
              sublabel: "2 графика + 2 DOM Pro + заявки и карман",
              keywords: "layout preset раскладка скальпинг scalping dom",
              execute: () => onApplyLayoutPreset("scalping"),
            },
            {
              id: "action-preset-quad-charts",
              group: "actions" as const,
              label: "Раскладка: 4 графика",
              sublabel: "Сетка 2×2 с независимыми инструментами",
              keywords: "layout preset раскладка 4 графика quad charts",
              execute: () => onApplyLayoutPreset("quad_charts"),
            },
            {
              id: "action-preset-ai-research",
              group: "actions" as const,
              label: "Раскладка: AI-исследование",
              sublabel: "График, скринер, новости и широкий Copilot",
              keywords: "layout preset раскладка ai исследование research",
              execute: () => onApplyLayoutPreset("ai_research"),
            },
            {
              id: "action-preset-bonds",
              group: "actions" as const,
              label: "Раскладка: Облигации",
              sublabel: "ОФЗ/ВДО, график, портфель и карман",
              keywords: "layout preset раскладка облигации bonds офз",
              execute: () => onApplyLayoutPreset("bonds"),
            },
          ]
        : []),
      ...(onResetLayout
        ? [
            {
              id: "action-reset-layout",
              group: "actions" as const,
              label: "Сбросить раскладку",
              sublabel: "Вернуть текущий рабочий стол к стандартной сетке",
              keywords: "reset layout сбросить раскладка сетка",
              execute: onResetLayout,
            },
          ]
        : []),
      ...(onPopOutModule
        ? DETACHABLE_WIDGET_TYPES.map((widget) => {
            const spec = MODULE_WINDOW_DEFAULTS[widget];
            return {
              id: `action-popout-${widget}`,
              group: "actions" as const,
              label: `Вынести в отдельное окно: ${spec.title}`,
              sublabel: `Открыть «${spec.title}» в отдельном окне`,
              keywords: `окно вынести popout detach ${widget} ${spec.title.toLowerCase()}`,
              execute: () => onPopOutModule(widget),
            };
          })
        : []),
      ...(onOpenPocket ? [{ id: "action-pocket", group: "actions" as const, label: "Transaction Pocket", sublabel: "Проверить и исполнить пакет ручных заявок", keywords: "pocket карман пакет заявки", execute: onOpenPocket }] : []),
      ...(onOpenNotifications ? [{ id: "action-notifications", group: "actions" as const, label: "Центр уведомлений", keywords: "уведомления события notifications", execute: onOpenNotifications }] : []),
      ...(onOpenNotificationSettings ? [{ id: "action-notification-settings", group: "actions" as const, label: "Настройки уведомлений", keywords: "telegram webhook sound toast настройки", execute: onOpenNotificationSettings }] : []),
    ...(onOpenCalendar ? [{ id: "action-calendar", group: "actions" as const, label: "Календарь событий", sublabel: "Купоны, дивиденды, погашения и экспирации", hint: "Alt+C", keywords: "календарь события купоны дивиденды", execute: onOpenCalendar }] : []),
      ...(onOpenAccountMargin ? [{ id: "action-account-margin", group: "actions" as const, label: "Счета и маржа (Ограничения)", sublabel: "Мультисчета, НПР, УДС, ГО и блокировки", keywords: "счета аккаунты маржа ограничения нпр удс го", execute: onOpenAccountMargin }] : []),
      ...(onOpenPlaybooks
        ? [
            {
              id: "action-ai-playbooks",
              group: "actions" as const,
              label: "Плейбуки AI (/skills)",
              sublabel: "Утренний брифинг, разбор дня, скринер, квант",
              keywords: "playbooks skills плейбуки утро разбор скринер квант ai",
              execute: onOpenPlaybooks,
            },
          ]
        : []),
      ...(onOpenTraderRules
        ? [
            {
              id: "action-trader-rules",
              group: "actions" as const,
              label: "Правила трейдера (.traderules)",
              sublabel: "Персональные Markdown-правила для AI Copilot и Pre-Trade Coach",
              keywords: "traderules rules правила трейдера markdown coach ai",
              execute: onOpenTraderRules,
            },
          ]
        : []),
      ...(onOpenQuantInvestigator
        ? [
            {
              id: "action-quant-investigator",
              group: "actions" as const,
              label: "Квант-исследователь",
              sublabel: "Ограниченный цикл Walk-Forward (SHADOW only)",
              keywords: "quant investigator квант исследователь walk forward shadow",
              execute: onOpenQuantInvestigator,
            },
          ]
        : []),
      ...(onOpenDailyBrief
        ? [
            {
              id: "action-daily-brief",
              group: "actions" as const,
              label: "Утренний AI-бриф",
              sublabel: "Терминал, автопилот, IV, basis, ОФЗ и алерты",
              hint: "Alt+B",
              keywords: "brief бриф ai утро аналитика",
              execute: onOpenDailyBrief,
            },
          ]
        : []),
      ...(onOpenJournal
        ? [
            {
              id: "action-journal",
              group: "actions" as const,
              label: "Журнал сделок",
              sublabel: "Ручные + Автопилот, теги, заметки и CSV",
              hint: "Alt+J",
              keywords: "journal журнал сделки trade log csv заметки",
              execute: onOpenJournal,
            },
          ]
        : []),
      ...(onCreateAlert
        ? [
            {
              id: "action-create-alert",
              group: "actions" as const,
              label: "Создать алерт",
              sublabel: `По тикеру ${activeTicker} (цена / % / IV)`,
              hint: "Alt+A",
              keywords: "alert алерт уведомление iv price цена",
              execute: onCreateAlert,
            },
          ]
        : []),
      ...(onToggleCopilot
        ? [
            {
              id: "action-toggle-copilot",
              group: "actions" as const,
              label: "Открыть/скрыть AI Copilot",
              hint: "Alt+I",
              keywords: "copilot ai ии помощник чат",
              execute: onToggleCopilot,
            },
          ]
        : []),
      ...(onOpenHotkeys
        ? [
            {
              id: "action-hotkeys",
              group: "actions" as const,
              label: "Справка по горячим клавишам",
              hint: "?",
              keywords: "hotkeys клавиши шорткаты справка помощь",
              execute: onOpenHotkeys,
            },
          ]
        : []),
      {
        id: "action-vwap",
        group: "actions",
        label: "Переключить VWAP",
        sublabel: showVwap ? "Сейчас: вкл" : "Сейчас: выкл",
        hint: "V",
        keywords: "vwap overlay ввап канал",
        execute: onToggleVwap,
      },
      {
        id: "action-orb",
        group: "actions",
        label: "Переключить ORB",
        sublabel: showOrb ? "Сейчас: вкл" : "Сейчас: выкл",
        keywords: "orb opening range орб пробой",
        execute: onToggleOrb,
      },
      {
        id: "action-refresh-moex",
        group: "actions",
        label: "Обновить MOEX",
        keywords: "refresh moex свечи обновить рынок",
        execute: onRefreshMoex,
      },
      {
        id: "action-model-hub",
        group: "actions",
        label: "Открыть Model Hub",
        keywords: "models llm gguf ollama hub модели",
        execute: onOpenModelHub,
      },
      {
        id: "action-cancel-all",
        group: "actions",
        label: "Отменить все заявки",
        sublabel: "Лимитные + локальные условные",
        keywords: "cancel all orders limit conditional отменить заявки",
        execute: onCancelAllOrders,
      },
      ...(onFlattenPosition
        ? [
            {
              id: "action-flatten",
              group: "actions" as const,
              label: `Flatten: закрыть позицию ${activeTicker}`,
              sublabel: "Закрыть всю позицию по рынку (RiskEngine)",
              keywords: `flatten close position закрыть позицию ${activeTicker}`,
              execute: onFlattenPosition,
            },
          ]
        : []),
      ...(onReversePosition
        ? [
            {
              id: "action-reverse",
              group: "actions" as const,
              label: `Reverse: развернуть позицию ${activeTicker}`,
              sublabel: "Переворот позиции 2× по рынку (RiskEngine)",
              keywords: `reverse flip position развернуть позицию ${activeTicker}`,
              execute: onReversePosition,
            },
          ]
        : []),
      {
        id: "action-export-lora",
        group: "actions",
        label: "Экспорт LoRA",
        keywords: "export lora dataset jsonl экспорт датасет",
        execute: onExportLora,
      },
      {
        id: "action-kill-switch",
        group: "actions",
        label: "Переключить Kill Switch",
        sublabel: tradingHalted ? "Сейчас: СТОП активен" : "Сейчас: торговля разрешена",
        keywords: "kill switch halt стоп экстренная остановка",
        execute: onToggleKillSwitch,
      },
      ...(onOpenExtensionsHub
        ? [
            {
              id: "action-extensions-modules",
              group: "actions" as const,
              label: "Открыть Модули и профили",
              sublabel: "Extensions Hub",
              keywords: "extensions modules profiles модули профили расширения",
              execute: () => onOpenExtensionsHub("modules"),
            },
            {
              id: "action-extensions-storage",
              group: "actions" as const,
              label: "Открыть Хранилище и квоты",
              sublabel: "Очистка диска и retention",
              keywords: "storage disk purge retention хранилище диск квоты очистка",
              execute: () => onOpenExtensionsHub("storage"),
            },
            {
              id: "action-extensions-sdk",
              group: "actions" as const,
              label: "Открыть Python SDK и плагины",
              sublabel: "Песочница индикаторов и сигналов",
              keywords: "python sdk plugins плагины скрипты индикаторы",
              execute: () => onOpenExtensionsHub("sdk"),
            },
            {
              id: "action-extensions-proxy",
              group: "actions" as const,
              label: "Открыть Сеть и прокси",
              sublabel: "Исходящий прокси и проверка соединения",
              keywords: "proxy network прокси сеть socks http",
              execute: () => onOpenExtensionsHub("proxy"),
            },
            {
              id: "action-extensions-diagnostics",
              group: "actions" as const,
              label: "Открыть Диагностику",
              sublabel: "Санитизированный архив manifest/config/logs",
              keywords: "diagnostics bundle zip диагностика архив логи",
              execute: () => onOpenExtensionsHub("diagnostics"),
            },
          ]
        : []),
      ...(onDownloadDiagnostics
        ? [
            {
              id: "action-download-diagnostics",
              group: "actions" as const,
              label: "Скачать диагностический архив",
              sublabel: ".zip без токенов, счетов, балансов и истории сделок",
              keywords: "diagnostics zip download архив диагностика скачать логи",
              execute: onDownloadDiagnostics,
            },
          ]
        : []),
      ...(brokerMode === "paper"
        ? [
            {
              id: "action-reset-paper",
              group: "actions" as const,
              label: "Сбросить Paper",
              sublabel: "Восстановить 1 000 000 ₽",
              keywords: "reset paper сбросить счет демо",
              execute: onResetPaper,
            },
          ]
        : []),
    ];

    const profileItems: PaletteItem[] =
      onApplyProfile && profiles.length > 0
        ? profiles.map((p) => ({
            id: `profile-${p.id}`,
            group: "profiles" as const,
            label: `Профиль: ${p.name_ru}`,
            sublabel: p.description_ru,
            keywords: `profile preset профиль ${p.id} ${p.name_ru} ${p.description_ru}`,
            active: p.id === activeProfileId,
            execute: () => onApplyProfile(p.id),
          }))
        : [];

    const workspaceItems: PaletteItem[] =
      onSelectWorkspace && workspaces.length > 0
        ? workspaces.map((ws) => ({
            id: `workspace-${ws.id}`,
            group: "workspaces" as const,
            label: `Стол: ${ws.name}`,
            sublabel: ws.description || ws.view_type,
            keywords: `workspace desk стол ${ws.id} ${ws.name} ${ws.view_type}`,
            active: ws.id === activeWorkspaceId,
            execute: () => onSelectWorkspace(ws.id),
          }))
        : [];

    return [...actionItems, ...profileItems, ...workspaceItems, ...tfItems, ...tickerItems];
  }, [
    quotes,
    onOpenPlaybooks,
    onOpenTraderRules,
    onOpenQuantInvestigator,
    activeTicker,
    activeTimeframe,
    showVwap,
    showOrb,
    tradingHalted,
    brokerMode,
    profiles,
    workspaces,
    activeProfileId,
    activeWorkspaceId,
    onSelectTicker,
    onSelectTimeframe,
    onToggleVwap,
    onToggleOrb,
    onRefreshMoex,
    onOpenModelHub,
    onCancelAllOrders,
    onFlattenPosition,
    onReversePosition,
    onExportLora,
    onToggleKillSwitch,
    onResetPaper,
    onApplyProfile,
    onSelectWorkspace,
    onOpenExtensionsHub,
    onOpenJournal,
    onCreateAlert,
    onToggleCopilot,
    onOpenHotkeys,
    onOpenDailyBrief,
    onOpenAccountMargin,
    onOpenCalendar,
    onOpenNotifications,
    onOpenNotificationSettings,
    onOpenPocket,
    onDownloadDiagnostics,
    onOpenWidgetCatalog,
    onApplyLayoutPreset,
    onResetLayout,
    onPopOutModule,
  ]);

  const remotePaletteItems = useMemo<PaletteItem[]>(() => {
    if (query.trim().length < 1 || remoteItems.length === 0) {
      return [];
    }
    const items: PaletteItem[] = [];
    for (const item of remoteItems) {
      if (localTickerSet.has(item.ticker.toUpperCase())) {
        continue;
      }
      const badge = wideInstrumentBadge(item);
      items.push({
        id: `remote-${item.ticker}`,
        group: "remote",
        label: item.ticker,
        sublabel: item.short_name || item.name,
        badge: badge.label,
        badgeClass: badge.className,
        meta: formatPrice(item.last_price),
        changePct: item.change_pct,
        turnoverText: formatCompactRub(item.turnover_rub),
        keywords: `${item.ticker} ${item.name} ${item.short_name} ${item.board}`,
        active: item.ticker === activeTicker,
        execute: () => {
          onSelectInstrument?.(item);
          onSelectTicker(item.ticker);
        },
      });
    }
    return items;
  }, [query, remoteItems, localTickerSet, activeTicker, onSelectInstrument, onSelectTicker]);

  const filteredItems = useMemo(() => {
    const trimmed = query.trim();
    if (!trimmed) {
      return allItems;
    }
    const ranked: Array<{ item: PaletteItem; score: number }> = [];
    for (const item of allItems) {
      const sLabel = fuzzyScore(item.label, trimmed);
      const sSub = item.sublabel ? fuzzyScore(item.sublabel, trimmed) : null;
      const sKw = fuzzyScore(item.keywords, trimmed);
      const best = [sLabel, sSub !== null ? sSub + 5 : null, sKw !== null ? sKw + 15 : null]
        .filter((v): v is number => v !== null)
        .sort((a, b) => a - b)[0];
      if (best !== undefined) {
        ranked.push({ item, score: best });
      }
    }
    ranked.sort((a, b) => a.score - b.score);
    return [...ranked.map((r) => r.item), ...remotePaletteItems];
  }, [allItems, query, remotePaletteItems]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query]);

  useEffect(() => {
    const el = itemRefs.current[activeIndex];
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ block: "nearest" });
    }
  }, [activeIndex]);

  if (!open) {
    return null;
  }

  const effectiveCounts = universeCounts ?? remoteCounts;

  const executeItem = (item: PaletteItem | undefined) => {
    if (!item) return;
    onClose();
    item.execute();
  };

  const renderIcon = (item: PaletteItem) => {
    if (item.group === "remote") return <Globe className="h-3.5 w-3.5 text-[#FAFAFA] shrink-0" />;
    if (item.group === "tickers") return <TrendingUp className="h-3.5 w-3.5 text-[#FAFAFA] shrink-0" />;
    if (item.group === "timeframes") return <Clock className="h-3.5 w-3.5 text-blue-400 shrink-0" />;
    if (item.group === "profiles") {
      return <SlidersHorizontal className="h-3.5 w-3.5 text-[#FAFAFA] shrink-0" />;
    }
    if (item.group === "workspaces") {
      return <LayoutDashboard className="h-3.5 w-3.5 text-indigo-300 shrink-0" />;
    }
    if (item.id === "action-vwap" || item.id === "action-orb") {
      return <Layers className="h-3.5 w-3.5 text-[#E4E4E7] shrink-0" />;
    }
    if (item.id === "action-refresh-moex") return <RefreshCw className="h-3.5 w-3.5 text-[#FAFAFA] shrink-0" />;
    if (item.id === "action-model-hub") return <Cpu className="h-3.5 w-3.5 text-emerald-400 shrink-0" />;
    if (item.id === "action-extensions-modules") {
      return <Blocks className="h-3.5 w-3.5 text-[#FAFAFA] shrink-0" />;
    }
    if (item.id === "action-extensions-storage") {
      return <HardDrive className="h-3.5 w-3.5 text-amber-300 shrink-0" />;
    }
    if (item.id === "action-extensions-sdk") {
      return <Code2 className="h-3.5 w-3.5 text-violet-300 shrink-0" />;
    }
    if (item.id === "action-cancel-all") return <XCircle className="h-3.5 w-3.5 text-amber-400 shrink-0" />;
    if (item.id === "action-export-lora") return <Database className="h-3.5 w-3.5 text-violet-400 shrink-0" />;
    if (item.id === "action-kill-switch") return <ShieldAlert className="h-3.5 w-3.5 text-rose-400 shrink-0" />;
    return <RotateCcw className="h-3.5 w-3.5 text-amber-300 shrink-0" />;
  };

  const isSearching = query.trim().length > 0;
  let lastGroup: CommandGroup | null = null;

  return (
    <div
      className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-start justify-center pt-[11vh] px-4 transition-all duration-200 ease-out"
      data-testid="command-palette"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Палитра команд"
        className="w-full max-w-[620px] rounded-2xl border border-white/[0.1] bg-[#111113]/95 backdrop-blur-xl shadow-2xl shadow-black/75 overflow-hidden flex flex-col max-h-[72vh] ring-1 ring-inset ring-white/[0.04]"
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            onClose();
            return;
          }
          if (e.key === "ArrowDown") {
            e.preventDefault();
            if (filteredItems.length > 0) {
              setActiveIndex((prev) => (prev + 1) % filteredItems.length);
            }
            return;
          }
          if (e.key === "ArrowUp") {
            e.preventDefault();
            if (filteredItems.length > 0) {
              setActiveIndex((prev) => (prev - 1 + filteredItems.length) % filteredItems.length);
            }
            return;
          }
          if (e.key === "Enter") {
            e.preventDefault();
            executeItem(filteredItems[activeIndex]);
          }
        }}
      >
        {/* Spotlight Search Input */}
        <div className="h-13 px-4 border-b border-white/[0.06] flex items-center gap-3 shrink-0 bg-white/[0.02]">
          {remoteLoading ? (
            <Loader2 className="h-4 w-4 text-[#FAFAFA] animate-spin shrink-0" />
          ) : (
            <Search className="h-4 w-4 text-[#71717A] shrink-0" />
          )}
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Поиск по всему MOEX, FORTS, облигациям или команде…"
            data-testid="command-palette-input"
            className="flex-1 bg-transparent text-[14px] text-[#FAFAFA] placeholder:text-[#71717A] focus:outline-none"
          />
          <kbd className="px-2 py-0.5 rounded-lg border border-white/[0.08] bg-white/[0.04] text-[10px] font-mono text-[#A1A1AA]">
            Esc
          </kbd>
        </div>

        {/* Results */}
        <div className="flex-1 min-h-0 overflow-y-auto p-2 space-y-0.5" role="listbox">
          {filteredItems.length === 0 ? (
            <div className="px-4 py-10 text-center text-[12.5px] text-[#71717A]">
              {remoteLoading
                ? "Поиск по всему рынку MOEX…"
                : `Ничего не найдено по запросу «${query}»`}
            </div>
          ) : (
            filteredItems.map((item, idx) => {
              const showGroupHeader = !isSearching && item.group !== lastGroup;
              const showRemoteDivider =
                isSearching && item.group === "remote" && lastGroup !== "remote";
              lastGroup = item.group;
              const isSelected = idx === activeIndex;
              const chgSign = decimalSign(item.changePct);
              const chgCls =
                chgSign === 1
                  ? "text-emerald-400"
                  : chgSign === -1
                    ? "text-rose-400"
                    : "text-[#A1A1AA]";
              return (
                <div key={item.id}>
                  {(showGroupHeader || showRemoteDivider) && (
                    <div
                      className={`px-3 pt-2.5 pb-1 text-[10px] font-semibold uppercase tracking-wider text-[#71717A] flex items-center gap-2 ${
                        showRemoteDivider ? "mt-1.5 border-t border-white/[0.06]" : ""
                      }`}
                    >
                      <span>{GROUP_LABELS[item.group]}</span>
                      {showRemoteDivider && (
                        <span className="font-num text-[#FAFAFA] normal-case tracking-normal">
                          {remotePaletteItems.length}
                        </span>
                      )}
                    </div>
                  )}
                  <button
                    ref={(el) => {
                      itemRefs.current[idx] = el;
                    }}
                    type="button"
                    role="option"
                    aria-selected={isSelected}
                    data-testid={`command-item-${item.id}`}
                    onMouseEnter={() => setActiveIndex(idx)}
                    onClick={() => executeItem(item)}
                    className={`w-full px-3 py-2.5 rounded-xl flex items-center gap-2.5 text-left transition-all duration-150 ease-out cursor-pointer ${
                      isSelected
                        ? "bg-white/[0.08] text-[#FAFAFA] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]"
                        : "text-[#E4E4E7] hover:bg-white/[0.04]"
                    }`}
                  >
                    {renderIcon(item)}
                    <div className="min-w-0 flex-1 flex items-center gap-2">
                      <span className="text-[13px] font-medium truncate">{item.label}</span>
                      {item.badge && (
                        <span
                          className={`px-1.5 py-0.5 rounded-md border text-[9.5px] font-medium shrink-0 ${
                            item.badgeClass ?? "border-white/[0.1] text-[#A1A1AA]"
                          }`}
                        >
                          {item.badge}
                        </span>
                      )}
                      {item.sublabel && (
                        <span className="text-[11.5px] text-[#71717A] truncate">{item.sublabel}</span>
                      )}
                    </div>
                    <div className="flex items-center gap-2.5 shrink-0">
                      {item.turnoverText && (
                        <span className="text-[10.5px] font-num tabular-nums text-[#71717A] hidden sm:inline">
                          {item.turnoverText}
                        </span>
                      )}
                      {item.changePct !== undefined && item.changePct !== null && (
                        <span className={`text-[11px] font-num tabular-nums font-medium ${chgCls}`}>
                          {formatPercent(item.changePct, true, 2)}
                        </span>
                      )}
                      {item.meta && (
                        <span className="text-[12px] font-num tabular-nums text-[#E4E4E7]">
                          {item.meta}
                        </span>
                      )}
                      {item.active && (
                        <span className="text-[9.5px] px-1.5 py-0.5 rounded-md bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                          активен
                        </span>
                      )}
                      {item.hint && (
                        <kbd className="px-1.5 py-0.5 rounded-md border border-white/[0.08] bg-white/[0.04] text-[10px] font-mono text-[#A1A1AA]">
                          {item.hint}
                        </kbd>
                      )}
                    </div>
                  </button>
                </div>
              );
            })
          )}
        </div>

        {/* Footer */}
        <div className="h-8 px-4 border-t border-white/[0.06] bg-white/[0.02] flex items-center gap-3 text-[10.5px] text-[#71717A] shrink-0">
          <span>↑↓ выбор</span>
          <span>Enter открыть</span>
          <span>Esc закрыть</span>
          {effectiveCounts && (
            <span
              data-testid="command-palette-universe-counts"
              className="hidden sm:inline font-num tabular-nums text-[#A1A1AA]/90 ml-1"
            >
              MOEX: {effectiveCounts.stocks} · FORTS: {effectiveCounts.futures} · Облиг.:{" "}
              {effectiveCounts.bonds}
            </span>
          )}
          <span className="ml-auto font-num tabular-nums">
            {filteredItems.length}{" "}
            {(() => {
              const mod100 = filteredItems.length % 100;
              const mod10 = filteredItems.length % 10;
              if (mod100 >= 11 && mod100 <= 14) return "результатов";
              if (mod10 === 1) return "результат";
              if (mod10 >= 2 && mod10 <= 4) return "результата";
              return "результатов";
            })()}
          </span>
        </div>
      </div>
    </div>
  );
}
