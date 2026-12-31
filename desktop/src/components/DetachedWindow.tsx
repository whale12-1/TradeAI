import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { ArrowDownToLine, Minus, Square, X } from "lucide-react";
import {
  buildMarketWsUrl,
  clearCopilotHistory,
  fetchActiveOrders,
  fetchCandles,
  fetchCopilotHistory,
  fetchMarketTape,
  fetchOrderbook,
  fetchPortfolio,
  fetchTickers,
  fetchTrades,
  sendCopilotChat,
} from "../lib/api";
import { formatPrice } from "../lib/format";
import { fetchPlaybooks, runPlaybook } from "../lib/aiWorkspaceApi";
import {
  MODULE_WINDOW_DEFAULTS,
  publishRedockModule,
  type DetachedModuleParams,
} from "../lib/tearoff";
import {
  closeWindow,
  isDesktopWindow,
  isWindowMaximized,
  minimizeWindow,
  toggleMaximizeWindow,
} from "../lib/windowControls";
import { publishLinkedTicker, subscribeLinkedTicker } from "../lib/windowLinking";
import type { WidgetInstanceConfig } from "../lib/workspaceLayoutApi";
import type { AiPlaybookView } from "../types/aiWorkspace";
import type {
  ActiveOrder,
  BrokerMode,
  Candle,
  CopilotMessageView,
  LinkGroup,
  Orderbook,
  PortfolioSummary,
  Quote,
  TapePrint,
  Timeframe,
  TradeRecordView,
  WsMessage,
} from "../types/api";
import { LinkGroupPicker } from "./ui/LinkGroupPicker";
import { NewsRadarTab } from "./NewsRadarTab";
import { TradeJournalView } from "./TradeJournalView";
import { DOCKVIEW_COMPONENTS } from "./workspace/WidgetRegistry";
import {
  WorkspaceBridgeProvider,
  type DockableWidgetPanelParams,
  type WorkspaceBridgeValue,
} from "./workspace/WorkspaceBridgeContext";

const AutopilotView = lazy(() =>
  import("./AutopilotView").then((m) => ({ default: m.AutopilotView })),
);
const BondsScreenerView = lazy(() =>
  import("./BondsScreenerView").then((m) => ({ default: m.BondsScreenerView })),
);
const CopilotPanel = lazy(() =>
  import("./CopilotPanel").then((m) => ({ default: m.CopilotPanel })),
);
const MarketScreenerView = lazy(() =>
  import("./MarketScreenerView").then((m) => ({ default: m.MarketScreenerView })),
);
const OptionsView = lazy(() =>
  import("./options/OptionsView").then((m) => ({ default: m.OptionsView })),
);

function ModuleLoadingFallback() {
  return (
    <div className="flex-1 min-h-0 h-full grid place-items-center bg-[var(--bg-canvas)] text-[11px] text-[var(--text-muted)]">
      Загрузка модуля…
    </div>
  );
}

export interface DetachedWindowProps {
  params: DetachedModuleParams;
}

/**
 * Universal standalone pop-out host supporting ALL 15 allowlisted `WidgetType` modules.
 * Never reads tokens from URL query strings — uses the exact same Tauri IPC / dev proxy
 * auth path as the main window (`resolveApiBase` / `resolveSessionToken` inside `lib/api.ts`).
 */
export function DetachedWindow({ params }: DetachedWindowProps) {
  const spec = MODULE_WINDOW_DEFAULTS[params.widget];
  const [ticker, setTicker] = useState(params.ticker);
  const [tickerInput, setTickerInput] = useState(params.ticker);
  const [linkGroup, setLinkGroup] = useState<LinkGroup>(params.link);
  const [timeframe, setTimeframe] = useState<Timeframe>(params.tf ?? "5m");
  const [quotes, setQuotes] = useState<Quote[]>([]);
  const [candles, setCandles] = useState<Candle[]>([]);
  const [candlesError, setCandlesError] = useState<string | null>(null);
  const [candlesLoading, setCandlesLoading] = useState(false);
  const [orderbook, setOrderbook] = useState<Orderbook | null>(null);
  const [tape, setTape] = useState<TapePrint[]>([]);
  const [portfolio, setPortfolio] = useState<PortfolioSummary | null>(null);
  const [activeOrders, setActiveOrders] = useState<ActiveOrder[]>([]);
  const [trades, setTrades] = useState<TradeRecordView[]>([]);
  const [copilotMessages, setCopilotMessages] = useState<CopilotMessageView[]>([]);
  const [copilotLoading, setCopilotLoading] = useState(false);
  const [playbooks, setPlaybooks] = useState<AiPlaybookView[]>([]);
  const [wsState, setWsState] = useState<"connecting" | "live" | "closed">("connecting");
  const [maximized, setMaximized] = useState(false);
  const [widgetParams, setWidgetParams] = useState<Record<string, unknown>>(() => ({
    ...(params.aiWidgetId ? { ai_widget_id: params.aiWidgetId } : {}),
    ...(params.tf ? { timeframe: params.tf } : {}),
  }));
  const copilotInputRef = useRef<HTMLTextAreaElement | null>(null);
  const isTauri = isDesktopWindow();

  const instanceId = params.instance ?? `detached-${params.widget}`;
  const brokerMode: BrokerMode = portfolio?.broker_mode ?? "paper";

  useEffect(() => {
    document.title = spec.supportsTicker
      ? `${spec.title} · ${ticker} · TradeCursor`
      : `${spec.title} · TradeCursor`;
  }, [spec.supportsTicker, spec.title, ticker]);

  useEffect(() => {
    if (!isTauri) return;
    let cancelled = false;
    void isWindowMaximized().then((val) => {
      if (!cancelled) setMaximized(val);
    });
    return () => {
      cancelled = true;
    };
  }, [isTauri]);

  // Live color-linking subscription across all windows.
  useEffect(() => {
    if (linkGroup === "none") return;
    return subscribeLinkedTicker(linkGroup, (next) => {
      const symbol = next.toUpperCase().trim();
      if (!symbol) return;
      setTicker(symbol);
      setTickerInput(symbol);
    });
  }, [linkGroup]);

  const handleSelectTicker = useCallback(
    (nextTicker: string) => {
      const symbol = nextTicker.trim().toUpperCase();
      if (!symbol) return;
      setTicker(symbol);
      setTickerInput(symbol);
      if (linkGroup !== "none") {
        publishLinkedTicker(linkGroup, symbol);
      }
    },
    [linkGroup],
  );

  // Initial REST snapshot for standalone module window (strictly abortable on unmount).
  useEffect(() => {
    const controller = new AbortController();
    void Promise.allSettled([
      fetchTickers(),
      fetchPortfolio(),
      fetchActiveOrders(),
      fetchTrades(100),
    ]).then(([qRes, pRes, oRes, trRes]) => {
      if (controller.signal.aborted) return;
      if (qRes.status === "fulfilled") setQuotes(qRes.value);
      if (pRes.status === "fulfilled") setPortfolio(pRes.value);
      if (oRes.status === "fulfilled") setActiveOrders(oRes.value);
      if (trRes.status === "fulfilled") setTrades(trRes.value);
    });
    if (params.widget === "copilot") {
      void Promise.allSettled([fetchCopilotHistory(100), fetchPlaybooks(controller.signal)]).then(
        ([hRes, pbRes]) => {
          if (controller.signal.aborted) return;
          if (hRes.status === "fulfilled") setCopilotMessages(hRes.value);
          if (pbRes.status === "fulfilled") setPlaybooks(pbRes.value);
        },
      );
    }
    return () => controller.abort();
  }, [params.widget]);

  // Shared `/ws/market` feed with strict ticker guard so foreign books never bleed through.
  useEffect(() => {
    let cancelled = false;
    let ws: WebSocket | null = null;
    setWsState("connecting");
    const targetUpper = ticker.toUpperCase();
    setOrderbook((prev) => (prev && prev.ticker.toUpperCase() === targetUpper ? prev : null));
    setTape([]);

    void (async () => {
      try {
        const url = await buildMarketWsUrl(targetUpper);
        if (cancelled) return;
        ws = new WebSocket(url);
        ws.onopen = () => !cancelled && setWsState("live");
        ws.onclose = () => !cancelled && setWsState("closed");
        ws.onerror = () => !cancelled && setWsState("closed");
        ws.onmessage = (ev: MessageEvent<string>) => {
          if (cancelled) return;
          try {
            const msg = JSON.parse(ev.data) as WsMessage;
            if (msg.type !== "snapshot" && msg.type !== "tick") return;
            if (Array.isArray(msg.quotes)) setQuotes(msg.quotes);
            if (msg.portfolio_summary) setPortfolio(msg.portfolio_summary);
            if (
              msg.orderbook &&
              (!msg.ticker || msg.ticker.toUpperCase() === targetUpper) &&
              msg.orderbook.ticker.toUpperCase() === targetUpper
            ) {
              setOrderbook(msg.orderbook);
            }
            if (msg.tape && Array.isArray(msg.tape) && msg.ticker?.toUpperCase() === targetUpper) {
              setTape(msg.tape);
            }
          } catch {
            // ignore malformed frames
          }
        };
      } catch {
        if (!cancelled) setWsState("closed");
      }
    })();

    return () => {
      cancelled = true;
      ws?.close();
    };
  }, [ticker]);

  // Initial + polled candles/orderbook/tape for chart and orderbook-bearing modules.
  useEffect(() => {
    const needsCandles = params.widget === "chart";
    const needsBook =
      params.widget === "dom_pro" ||
      params.widget === "orderbook_tape" ||
      params.widget === "orders_stops";
    if (!needsCandles && !needsBook) return;

    let cancelled = false;
    let activeController: AbortController | null = null;
    const targetUpper = ticker.toUpperCase();

    const load = async () => {
      if (typeof document !== "undefined" && document.hidden) return;
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;
      if (needsCandles) setCandlesLoading(true);
      try {
        if (needsCandles) {
          const rows = await fetchCandles(targetUpper, timeframe, 500, controller.signal);
          if (!cancelled && !controller.signal.aborted) {
            setCandles(rows);
            setCandlesError(null);
          }
        }
        if (needsBook) {
          const [obRes, tapeRes] = await Promise.allSettled([
            fetchOrderbook(targetUpper, 12, controller.signal),
            fetchMarketTape(targetUpper, 30, controller.signal),
          ]);
          if (!cancelled && !controller.signal.aborted) {
            if (obRes.status === "fulfilled" && obRes.value.ticker.toUpperCase() === targetUpper) {
              setOrderbook(obRes.value);
            }
            if (tapeRes.status === "fulfilled") {
              setTape(tapeRes.value);
            }
          }
        }
      } catch (err) {
        if (!cancelled && !controller.signal.aborted && needsCandles) {
          setCandlesError(err instanceof Error ? err.message : "Не удалось загрузить данные");
        }
      } finally {
        if (!cancelled && !controller.signal.aborted && needsCandles) {
          setCandlesLoading(false);
        }
      }
    };

    void load();
    const timer = window.setInterval(() => void load(), needsBook ? 5_000 : 15_000);
    return () => {
      cancelled = true;
      activeController?.abort();
      window.clearInterval(timer);
    };
  }, [params.widget, ticker, timeframe]);

  const handleSubmitTicker = (e: FormEvent) => {
    e.preventDefault();
    handleSelectTicker(tickerInput);
  };

  const handleRedock = useCallback(() => {
    publishRedockModule({
      widget: params.widget,
      transfer: params.transfer,
      ticker,
      link: linkGroup,
      ...(params.aiWidgetId ? { aiWidgetId: params.aiWidgetId } : {}),
    });
    if (isTauri) {
      void closeWindow();
    } else if (typeof window !== "undefined") {
      window.close();
    }
  }, [isTauri, linkGroup, params.aiWidgetId, params.transfer, params.widget, ticker]);

  const handleSendCopilot = useCallback(
    async (text: string, mentions: string[]) => {
      setCopilotLoading(true);
      try {
        const res = await sendCopilotChat({
          message: text,
          mentions,
          active_ticker: ticker,
          timeframe,
        });
        setCopilotMessages((prev) => [...prev, res.user_message, res.assistant_message]);
      } finally {
        setCopilotLoading(false);
      }
    },
    [ticker, timeframe],
  );

  const handleRunPlaybook = useCallback(
    async (slug: string) => {
      setCopilotLoading(true);
      try {
        const res = await runPlaybook(slug, { active_ticker: ticker, timeframe });
        const nowIso = res.as_of_utc || new Date().toISOString();
        setCopilotMessages((prev) => [
          ...prev,
          {
            id: `pb-u-${Date.now().toString(36)}`,
            role: "user",
            content: `/${res.slug}`,
            mentions: [],
            tool_trace: [],
            order_diff: null,
            attachment_meta: null,
            provider: null,
            created_at: nowIso,
          },
          {
            id: `pb-a-${Date.now().toString(36)}`,
            role: "assistant",
            content: res.markdown,
            mentions: [],
            tool_trace: [],
            order_diff: null,
            attachment_meta: null,
            artifacts: res.artifacts,
            citations: res.citations,
            pinnable_widget: res.pinnable_widget ?? null,
            provider: res.provider,
            created_at: nowIso,
          },
        ]);
      } finally {
        setCopilotLoading(false);
      }
    },
    [ticker, timeframe],
  );

  const widgetConfig: WidgetInstanceConfig = useMemo(
    () => ({
      instance_id: instanceId,
      widget_type: params.widget,
      title: spec.title,
      link_group: linkGroup,
      ticker: spec.supportsTicker ? ticker : null,
      params: widgetParams,
    }),
    [instanceId, linkGroup, params.widget, spec.supportsTicker, spec.title, ticker, widgetParams],
  );

  const bridgeValue = useMemo<WorkspaceBridgeValue>(
    () => ({
      activeTicker: ticker,
      activeTimeframe: timeframe,
      brokerMode,
      tradingHalted: Boolean(portfolio?.trading_halted),
      quotes,
      candles,
      candlesLoading,
      candlesError,
      orderbook,
      microstructure: null,
      tape,
      portfolio,
      activeOrders,
      conditionalOrders: [],
      hardware: null,
      mlStatus: null,
      events: [],
      trades,
      orderDiffs: [],
      riskLimits: null,
      regimes: {},
      alerts: [],
      alertEvents: [],
      botSignals: [],
      enabledModules: null,
      overlays: null,
      showVwap: false,
      showOrb: false,
      showNewsMarkers: true,
      newsMarkers: [],
      pluginOverlays: [],
      showPluginOverlays: false,
      replayMode: false,
      showReplayButton: false,
      activeOrderDiff: null,
      userLevels: [],
      chartSelection: null,
      aiAnnotations: [],
      zoneAnalysis: null,
      zoneLevelsBusy: false,
      backtestTrades: null,
      showingBacktestTrades: false,
      scannerRows: [],
      scannerLoading: false,
      scannerFilter: "all",
      resetBusy: false,
      brokerError: null,
      conditionalOrdersRefreshKey: 0,
      pocketRefreshKey: 0,
      alertSoundEnabled: false,
      copilotOpen: true,
      copilotAllowed: true,
      renderCopilot: () => (
        <Suspense fallback={<ModuleLoadingFallback />}>
          <CopilotPanel
            open
            embedded
            activeTicker={ticker}
            timeframe={timeframe}
            hardware={null}
            mlStatus={null}
            inputRef={copilotInputRef}
            onClose={handleRedock}
            tickers={quotes}
            messages={copilotMessages}
            loading={copilotLoading}
            tradingHalted={Boolean(portfolio?.trading_halted)}
            brokerMode={brokerMode}
            playbooks={playbooks}
            onRunPlaybook={handleRunPlaybook}
            onSendMessage={handleSendCopilot}
            onClearHistory={async () => {
              await clearCopilotHistory();
              setCopilotMessages([]);
            }}
          />
        </Suspense>
      ),
      renderAutopilot: () => (
        <Suspense fallback={<ModuleLoadingFallback />}>
          <AutopilotView brokerMode={brokerMode} killSwitchActive={Boolean(portfolio?.trading_halted)} />
        </Suspense>
      ),
      renderOptions: () => (
        <Suspense fallback={<ModuleLoadingFallback />}>
          <OptionsView />
        </Suspense>
      ),
      renderBonds: () => (
        <Suspense fallback={<ModuleLoadingFallback />}>
          <BondsScreenerView
            onAskCopilot={() => undefined}
          />
        </Suspense>
      ),
      renderScreener: () => (
        <Suspense fallback={<ModuleLoadingFallback />}>
          <MarketScreenerView
            activeTicker={ticker}
            onSelectTicker={handleSelectTicker}
            onOpenConditionalOrder={() => undefined}
            onAskCopilot={() => undefined}
          />
        </Suspense>
      ),
      renderJournal: () => (
        <div className="h-full w-full overflow-y-auto bg-[var(--bg-surface)]">
          <TradeJournalView trades={trades} />
        </div>
      ),
      renderNews: () => (
        <div className="h-full w-full overflow-y-auto bg-[var(--bg-surface)]">
          <NewsRadarTab
            activeTicker={ticker}
            onSelectTicker={handleSelectTicker}
            onAskCopilot={() => undefined}
          />
        </div>
      ),
      onSelectTicker: handleSelectTicker,
      onChangeTimeframe: setTimeframe,
      onToggleVwap: () => undefined,
      onToggleOrb: () => undefined,
      onResetPaper: () => undefined,
      onScannerFilterChange: () => undefined,
      onRefreshScanner: () => undefined,
      getWidgetConfig: (id) => (id === instanceId ? widgetConfig : undefined),
      updateWidgetConfig: (_id, patch) => {
        if (patch.link_group) setLinkGroup(patch.link_group);
        if (patch.ticker) {
          setTicker(patch.ticker);
          setTickerInput(patch.ticker);
        }
        if (patch.params) {
          setWidgetParams((prev) => ({ ...prev, ...patch.params }));
          if (typeof patch.params.timeframe === "string") {
            setTimeframe(patch.params.timeframe as Timeframe);
          }
        }
      },
      closeWidget: handleRedock,
    }),
    [
      activeOrders,
      brokerMode,
      candles,
      candlesError,
      candlesLoading,
      copilotLoading,
      copilotMessages,
      handleRedock,
      handleRunPlaybook,
      handleSelectTicker,
      handleSendCopilot,
      instanceId,
      orderbook,
      playbooks,
      portfolio,
      quotes,
      tape,
      ticker,
      timeframe,
      trades,
      widgetConfig,
    ],
  );

  const WidgetComponent = DOCKVIEW_COMPONENTS[params.widget];
  const panelParams: DockableWidgetPanelParams = {
    instanceId,
    widgetType: params.widget,
    title: spec.title,
    linkGroup,
    ticker: spec.supportsTicker ? ticker : null,
    params: widgetParams,
  };

  const activeQuote = quotes.find((q) => q.ticker.toUpperCase() === ticker.toUpperCase()) ?? null;

  return (
    <WorkspaceBridgeProvider value={bridgeValue}>
      <div
        data-testid={`detached-window-${params.widget}`}
        className="h-full max-h-screen w-full flex flex-col bg-[var(--bg-canvas)] text-[var(--text-primary)] overflow-hidden"
      >
        <header
          data-tauri-drag-region
          className={`h-9 shrink-0 pl-2.5 bg-[var(--bg-surface)] flex items-center gap-2 border-b border-[var(--border-subtle)] select-none ${
            isTauri ? "pr-0" : "pr-2.5"
          }`}
        >
          <span className="text-[12px] font-semibold text-[var(--text-primary)] whitespace-nowrap shrink-0">
            {spec.title}
          </span>

          {spec.supportsTicker && (
            <form onSubmit={handleSubmitTicker} className="flex items-center gap-1.5 shrink-0">
              <input
                value={tickerInput}
                onChange={(e) => setTickerInput(e.target.value.toUpperCase())}
                data-testid="detached-ticker-input"
                aria-label="Тикер"
                className="h-5 w-14 px-1.5 text-center rounded bg-[var(--bg-elevated)] border border-[var(--border-subtle)] text-[10.5px] font-semibold tracking-wide focus:outline-none focus:border-[var(--border-strong)]"
              />
              {activeQuote?.last_price && (
                <span className="text-[11px] font-num tabular-nums text-[var(--text-secondary)] whitespace-nowrap">
                  {formatPrice(activeQuote.last_price)}
                </span>
              )}
            </form>
          )}

          {spec.supportsLinkGroup && (
            <span data-testid="detached-link-picker" className="shrink-0 flex items-center">
              <LinkGroupPicker value={linkGroup} onChange={setLinkGroup} />
            </span>
          )}

          <div className="ml-auto flex items-center gap-1.5 shrink-0">
            <span
              data-testid="detached-ws-state"
              title={wsState === "live" ? "WebSocket подключён" : "Нет соединения"}
              className="inline-flex items-center gap-1 text-[10px] text-[var(--text-muted)] whitespace-nowrap"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  wsState === "live" ? "bg-[var(--color-up)]" : "bg-[var(--color-warn)]"
                }`}
              />
              <span>{wsState === "live" ? "WS live" : wsState === "connecting" ? "…" : "офлайн"}</span>
            </span>

            <button
              type="button"
              onClick={handleRedock}
              data-testid="detached-redock-btn"
              title="Вернуть модуль в главное окно"
              className="h-6 px-2 rounded border border-transparent hover:bg-white/[0.07] text-[10.5px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] inline-flex items-center gap-1 whitespace-nowrap cursor-pointer shrink-0"
            >
              <ArrowDownToLine className="h-3 w-3" strokeWidth={1.5} />
              <span>Вернуть в главное окно</span>
            </button>

            {isTauri && (
              <div className="flex items-center h-9 border-l border-[var(--border-subtle)] shrink-0">
                <button
                  type="button"
                  onClick={() => void minimizeWindow()}
                  aria-label="Свернуть окно"
                  className="h-9 w-8 flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.08] cursor-pointer"
                >
                  <Minus className="h-3.5 w-3.5" strokeWidth={1.5} />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    void toggleMaximizeWindow().then(async (ok) => {
                      if (ok) setMaximized(await isWindowMaximized());
                    });
                  }}
                  aria-label={maximized ? "Восстановить окно" : "Развернуть окно"}
                  className="h-9 w-8 flex items-center justify-center text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-white/[0.08] cursor-pointer"
                >
                  <Square className="h-3 w-3" strokeWidth={1.5} />
                </button>
                <button
                  type="button"
                  onClick={() => void closeWindow()}
                  aria-label="Закрыть окно"
                  className="h-9 w-8 flex items-center justify-center text-[var(--text-secondary)] hover:bg-red-500/80 hover:text-white cursor-pointer"
                >
                  <X className="h-3.5 w-3.5" strokeWidth={1.5} />
                </button>
              </div>
            )}
          </div>
        </header>

        <main className="flex-1 min-h-0 flex flex-col overflow-hidden">
          <WidgetComponent
            params={panelParams}
            api={{} as never}
            containerApi={{} as never}
          />
        </main>
      </div>
    </WorkspaceBridgeProvider>
  );
}
