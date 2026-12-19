import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle } from "lucide-react";
import {
  ApiError,
  approveOrderDiff,
  buildMarketWsUrl,
  cancelActiveOrder,
  cancelAllActiveOrders,
  clearCopilotHistory,
  connectBroker,
  fetchActiveOrders,
  fetchBrokerStatus,
  fetchCandles,
  fetchCopilotHistory,
  fetchHardware,
  fetchHealth,
  fetchMarketTape,
  fetchMlRegimes,
  fetchModelHubStatus,
  fetchOrderbook,
  fetchOrderDiffs,
  fetchPortfolio,
  fetchRiskSettings,
  fetchRiskStatus,
  fetchTickers,
  fetchTrades,
  refreshMarketData,
  rejectOrderDiff,
  resetPaperAccount,
  sendCopilotChat,
  setKillSwitch,
  switchBrokerMode,
  updateRiskSettings,
} from "./lib/api";
import { PANEL_BOUNDS, usePanelLayout } from "./lib/usePanelLayout";
import { TopBar } from "./components/TopBar";
import { LeftSidebar } from "./components/LeftSidebar";
import { CandleChart } from "./components/CandleChart";
import { BottomPanel, type SessionEvent } from "./components/BottomPanel";
import {
  CopilotPanel,
  type CopilotPendingAttachment,
} from "./components/CopilotPanel";
import { ConnectBrokerModal } from "./components/ConnectBrokerModal";
import { ModelHubModal } from "./components/ModelHubModal";
import type {
  ActiveOrder,
  AttachmentMeta,
  BacktestTrade,
  BrokerConnectionInfo,
  BrokerMode,
  BrokerStatus,
  Candle,
  ChartAnnotation,
  ChartContext,
  ChartSelection,
  CopilotMessageView,
  HardwareTelemetry,
  HealthResponse,
  MarketRegimeView,
  MlDiagnosticsStatus,
  ModelHubStatus,
  Orderbook,
  OrderDiffView,
  OrderUpdateEvent,
  PortfolioSummary,
  Quote,
  RiskLimits,
  RiskLimitsUpdatePayload,
  TapePrint,
  Timeframe,
  TradeRecordView,
  UserChartLevel,
  WsMessage,
} from "./types/api";

const DEFAULT_TICKER = "SBER";

export function App() {
  const [activeTicker, setActiveTicker] = useState(DEFAULT_TICKER);
  const [timeframe, setTimeframe] = useState<Timeframe>("1d");
  const [quotes, setQuotes] = useState<Quote[]>([]);
  const [candles, setCandles] = useState<Candle[]>([]);
  const [candlesLoading, setCandlesLoading] = useState(false);
  const [candlesError, setCandlesError] = useState<string | null>(null);
  const [orderbook, setOrderbook] = useState<Orderbook | null>(null);
  const [portfolio, setPortfolio] = useState<PortfolioSummary | null>(null);
  const [brokerStatus, setBrokerStatus] = useState<BrokerStatus | null>(null);
  const [hardware, setHardware] = useState<HardwareTelemetry | null>(null);
  const [mlStatus, setMlStatus] = useState<MlDiagnosticsStatus | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [tradingHalted, setTradingHalted] = useState(false);
  const [killSwitchBusy, setKillSwitchBusy] = useState(false);
  const [resetBusy, setResetBusy] = useState(false);
  const [backendError, setBackendError] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [copilotOpen, setCopilotOpen] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [modelHubOpen, setModelHubOpen] = useState(false);
  const [events, setEvents] = useState<SessionEvent[]>([]);

  // Stage 2 state
  const [riskLimits, setRiskLimits] = useState<RiskLimits | null>(null);
  const [orderDiffs, setOrderDiffs] = useState<OrderDiffView[]>([]);
  const [trades, setTrades] = useState<TradeRecordView[]>([]);
  const [activeOrderDiff, setActiveOrderDiff] = useState<OrderDiffView | null>(null);
  const [copilotMessages, setCopilotMessages] = useState<CopilotMessageView[]>([]);
  const [copilotLoading, setCopilotLoading] = useState(false);
  const [diffBusyId, setDiffBusyId] = useState<string | null>(null);
  const [modelHubStatus, setModelHubStatus] = useState<ModelHubStatus | null>(null);
  const [pendingAttachment, setPendingAttachment] =
    useState<CopilotPendingAttachment | null>(null);

  // Stage 3 state — Bidirectional Chart-Copilot, Regimes & Backtest Overlay
  const [regimesMap, setRegimesMap] = useState<Record<string, MarketRegimeView>>({});
  const [userLevelsByTicker, setUserLevelsByTicker] = useState<Record<string, UserChartLevel[]>>(
    {},
  );
  const [chartSelection, setChartSelection] = useState<ChartSelection | null>(null);
  const [aiAnnotationsState, setAiAnnotationsState] = useState<{
    ticker: string;
    items: ChartAnnotation[];
  } | null>(null);
  const [backtestOverlay, setBacktestOverlay] = useState<{
    ticker: string;
    trades: BacktestTrade[];
  } | null>(null);

  // Stage 4 state — Panel Layout, Tape, Active LIMIT Orders & MOEX Refresh
  const layout = usePanelLayout();
  const [tape, setTape] = useState<TapePrint[]>([]);
  const [activeOrders, setActiveOrders] = useState<ActiveOrder[]>([]);
  const [refreshingMarket, setRefreshingMarket] = useState(false);
  const [lastBarTs, setLastBarTs] = useState<string | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const activeTickerRef = useRef(activeTicker);
  const timeframeRef = useRef(timeframe);
  const copilotInputRef = useRef<HTMLTextAreaElement | null>(null);
  const eventIdRef = useRef(1);

  activeTickerRef.current = activeTicker;
  timeframeRef.current = timeframe;

  const pushEvent = useCallback((level: SessionEvent["level"], text: string) => {
    const id = eventIdRef.current++;
    setEvents((prev) => [{ id, ts: new Date().toISOString(), level, text }, ...prev].slice(0, 60));
  }, []);

  const refreshPortfolioAndBroker = useCallback(async () => {
    const [pRes, bRes, rRes] = await Promise.allSettled([
      fetchPortfolio(),
      fetchBrokerStatus(),
      fetchRiskStatus(),
    ]);
    if (pRes.status === "fulfilled") {
      setPortfolio(pRes.value);
    }
    if (bRes.status === "fulfilled") {
      setBrokerStatus(bRes.value);
    }
    if (rRes.status === "fulfilled") {
      setTradingHalted(rRes.value.trading_halted);
    }
  }, []);

  const refreshTradingData = useCallback(async () => {
    const [pRes, diffsRes, tradesRes, rLimRes, ordersRes] = await Promise.allSettled([
      fetchPortfolio(),
      fetchOrderDiffs({ limit: 50 }),
      fetchTrades(100),
      fetchRiskSettings(),
      fetchActiveOrders(),
    ]);
    if (pRes.status === "fulfilled") {
      setPortfolio(pRes.value);
    }
    if (diffsRes.status === "fulfilled") {
      setOrderDiffs(diffsRes.value);
      setActiveOrderDiff((prev) => {
        if (!prev) return prev;
        return diffsRes.value.find((d) => d.id === prev.id) ?? prev;
      });
    }
    if (tradesRes.status === "fulfilled") {
      setTrades(tradesRes.value);
    }
    if (rLimRes.status === "fulfilled") {
      setRiskLimits(rLimRes.value);
      setTradingHalted(rLimRes.value.trading_halted);
    }
    if (ordersRes.status === "fulfilled") {
      setActiveOrders(ordersRes.value);
    }
  }, []);

  // Initial REST bootstrap
  useEffect(() => {
    let cancelled = false;
    async function bootstrap() {
      const [
        hRes,
        hwRes,
        bRes,
        pRes,
        tRes,
        rRes,
        rlRes,
        diffsRes,
        tradesRes,
        histRes,
        mhRes,
        regRes,
        ordersRes,
      ] = await Promise.allSettled([
        fetchHealth(),
        fetchHardware(),
        fetchBrokerStatus(),
        fetchPortfolio(),
        fetchTickers(),
        fetchRiskStatus(),
        fetchRiskSettings(),
        fetchOrderDiffs({ limit: 50 }),
        fetchTrades(100),
        fetchCopilotHistory(100),
        fetchModelHubStatus(),
        fetchMlRegimes(),
        fetchActiveOrders(),
      ]);

      if (cancelled) {
        return;
      }

      if (hRes.status === "fulfilled") {
        setHealth(hRes.value);
        setTradingHalted(hRes.value.trading_halted);
        setBackendError(null);
        const stats = hRes.value.market_stats;
        const latest =
          stats?.latest_ts ?? stats?.latest_ts_1h ?? stats?.latest_ts_1d ?? null;
        if (typeof latest === "string" && latest) {
          setLastBarTs(latest);
        }
      } else {
        setBackendError("Локальный сервис FastAPI недоступен. Проверьте порт 8765.");
      }

      if (hwRes.status === "fulfilled") {
        setHardware(hwRes.value.hardware);
        setMlStatus(hwRes.value.ml);
      }
      if (bRes.status === "fulfilled") {
        setBrokerStatus(bRes.value);
      }
      if (pRes.status === "fulfilled") {
        setPortfolio(pRes.value);
      }
      if (tRes.status === "fulfilled") {
        setQuotes(tRes.value);
      }
      if (rRes.status === "fulfilled") {
        setTradingHalted(rRes.value.trading_halted);
      }
      if (rlRes.status === "fulfilled") {
        setRiskLimits(rlRes.value);
      }
      if (diffsRes.status === "fulfilled") {
        setOrderDiffs(diffsRes.value);
      }
      if (tradesRes.status === "fulfilled") {
        setTrades(tradesRes.value);
      }
      if (histRes.status === "fulfilled") {
        setCopilotMessages(histRes.value);
      }
      if (mhRes.status === "fulfilled") {
        setModelHubStatus(mhRes.value);
      }
      if (regRes.status === "fulfilled") {
        const nextMap: Record<string, MarketRegimeView> = {};
        for (const item of regRes.value) {
          nextMap[item.ticker] = item;
        }
        setRegimesMap(nextMap);
      }
      if (ordersRes.status === "fulfilled") {
        setActiveOrders(ordersRes.value);
      }
      pushEvent("ok", "Терминал инициализирован");
    }

    void bootstrap();
    return () => {
      cancelled = true;
    };
  }, [pushEvent]);

  // Load candles, fallback orderbook & live tape when ticker/timeframe changes
  useEffect(() => {
    let cancelled = false;
    setCandlesLoading(true);
    setCandlesError(null);

    Promise.allSettled([
      fetchCandles(activeTicker, timeframe, 500),
      fetchOrderbook(activeTicker, 10),
      fetchMarketTape(activeTicker, 30),
    ]).then(([cRes, obRes, tapeRes]) => {
      if (cancelled) {
        return;
      }
      if (cRes.status === "fulfilled") {
        setCandles(cRes.value);
      } else {
        setCandles([]);
        setCandlesError(
          cRes.reason instanceof Error ? cRes.reason.message : "Не удалось загрузить свечи",
        );
      }
      if (obRes.status === "fulfilled") {
        setOrderbook(obRes.value);
      }
      if (tapeRes.status === "fulfilled") {
        setTape(tapeRes.value);
      }
      setCandlesLoading(false);
    });

    // Notify live WebSocket subscription
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ action: "subscribe", ticker: activeTicker }));
    }

    return () => {
      cancelled = true;
    };
  }, [activeTicker, timeframe]);

  // WebSocket /ws/market with clean auto-reconnect
  useEffect(() => {
    let disposed = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connect = async () => {
      if (disposed) {
        return;
      }
      const url = await buildMarketWsUrl(activeTickerRef.current);
      if (disposed) {
        return;
      }
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onopen = () => {
        if (disposed) {
          ws.close();
          return;
        }
        setWsConnected(true);
        setBackendError(null);
        ws.send(JSON.stringify({ action: "subscribe", ticker: activeTickerRef.current }));
        pushEvent("ok", `WebSocket подключён (${activeTickerRef.current})`);
      };

      ws.onmessage = (event) => {
        if (disposed) {
          return;
        }
        try {
          const msg = JSON.parse(String(event.data)) as WsMessage;
          if (msg.type === "error") {
            return;
          }
          if (msg.quotes && Array.isArray(msg.quotes)) {
            setQuotes(msg.quotes);
          }
          if (msg.orderbook && (!msg.ticker || msg.ticker === activeTickerRef.current)) {
            setOrderbook(msg.orderbook);
          }
          if (
            msg.tape &&
            Array.isArray(msg.tape) &&
            (!msg.ticker || msg.ticker === activeTickerRef.current)
          ) {
            setTape(msg.tape);
          }
          if (msg.portfolio_summary) {
            setPortfolio(msg.portfolio_summary);
          }
          if (typeof msg.trading_halted === "boolean") {
            setTradingHalted(msg.trading_halted);
          }
          const updates: OrderUpdateEvent[] = [];
          if (msg.order_update) {
            updates.push(msg.order_update);
          }
          if (Array.isArray(msg.order_updates)) {
            updates.push(...msg.order_updates);
          }
          if (updates.length > 0) {
            for (const upd of updates) {
              const sideLabel = upd.side === "buy" ? "Покупка" : "Продажа";
              const level: SessionEvent["level"] =
                upd.event === "FILLED"
                  ? "ok"
                  : upd.event === "CANCELLED"
                    ? "warn"
                    : "info";
              const text =
                upd.event === "FILLED"
                  ? `LIMIT исполнена: ${sideLabel} ${upd.ticker} · ${upd.lots} лот. @ ${upd.price}`
                  : upd.event === "CANCELLED"
                    ? `LIMIT отменена: ${sideLabel} ${upd.ticker} · ${upd.lots} лот.`
                    : `LIMIT выставлена: ${sideLabel} ${upd.ticker} · ${upd.lots} лот. @ ${upd.price}`;
              pushEvent(level, upd.message ? `${text} (${upd.message})` : text);
            }
            void refreshTradingData();
          }
        } catch {
          // Ignore malformed frame safely.
        }
      };

      ws.onclose = () => {
        if (wsRef.current === ws) {
          wsRef.current = null;
        }
        setWsConnected(false);
        if (!disposed) {
          reconnectTimer = setTimeout(() => {
            void connect();
          }, 2500);
        }
      };

      ws.onerror = () => {
        setWsConnected(false);
      };
    };

    void connect();

    return () => {
      disposed = true;
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
      }
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, [pushEvent, refreshTradingData]);

  // Global Ctrl+K shortcut for AI Copilot
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCopilotOpen(true);
        requestAnimationFrame(() => {
          copilotInputRef.current?.focus();
        });
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const handleToggleKillSwitch = useCallback(async () => {
    setKillSwitchBusy(true);
    const nextState = !tradingHalted;
    try {
      const res = await setKillSwitch(
        nextState,
        nextState ? "Активация оператором в терминале" : "Снятие стопа оператором",
      );
      setTradingHalted(res.trading_halted);
      pushEvent(
        res.trading_halted ? "warn" : "ok",
        res.trading_halted
          ? `Kill Switch активирован${res.notice ? ` · ${res.notice}` : ""}`
          : "Kill Switch снят — торговля разрешена",
      );
      await refreshPortfolioAndBroker();
    } catch (err) {
      pushEvent(
        "warn",
        err instanceof Error ? err.message : "Ошибка переключения Kill Switch",
      );
    } finally {
      setKillSwitchBusy(false);
    }
  }, [tradingHalted, pushEvent, refreshPortfolioAndBroker]);

  const handleResetPaper = useCallback(async () => {
    setResetBusy(true);
    try {
      const next = await resetPaperAccount();
      setPortfolio(next);
      pushEvent("ok", "Paper-счёт сброшен до 1 000 000 ₽");
    } catch (err) {
      pushEvent("warn", err instanceof Error ? err.message : "Ошибка сброса Paper-счёта");
    } finally {
      setResetBusy(false);
    }
  }, [pushEvent]);

  const handleConnectBroker = useCallback(
    async (token: string, preferredMode: BrokerMode): Promise<BrokerConnectionInfo> => {
      const info = await connectBroker({ token, preferred_mode: preferredMode });
      await refreshPortfolioAndBroker();
      pushEvent(
        "ok",
        `Брокер подключён: ${info.mode} (${info.token_masked ?? "DPAPI"})`,
      );
      return info;
    },
    [pushEvent, refreshPortfolioAndBroker],
  );

  const handleSwitchMode = useCallback(
    async (mode: BrokerMode) => {
      const status = await switchBrokerMode(mode);
      setBrokerStatus(status);
      await refreshPortfolioAndBroker();
      pushEvent("info", `Режим брокера переключён: ${status.mode}`);
    },
    [pushEvent, refreshPortfolioAndBroker],
  );

  const patchOrderDiffInState = useCallback((updated: OrderDiffView) => {
    setOrderDiffs((prev) => {
      const exists = prev.some((d) => d.id === updated.id);
      return exists ? prev.map((d) => (d.id === updated.id ? updated : d)) : [updated, ...prev];
    });
    setCopilotMessages((prev) =>
      prev.map((m) => (m.order_diff?.id === updated.id ? { ...m, order_diff: updated } : m)),
    );
    setActiveOrderDiff((prev) => (prev?.id === updated.id ? updated : prev));
  }, []);

  const handleShowDiffOnChart = useCallback(
    (diff: OrderDiffView) => {
      setActiveTicker(diff.ticker);
      setActiveOrderDiff(diff);
      pushEvent("info", `Уровни Order Diff показаны на графике ${diff.ticker}`);
    },
    [pushEvent],
  );

  const handleApproveOrderDiff = useCallback(
    async (diffId: string) => {
      setDiffBusyId(diffId);
      try {
        const executed = await approveOrderDiff(diffId);
        patchOrderDiffInState(executed);
        setActiveOrderDiff((prev) => (prev?.id === diffId ? null : prev));
        await refreshTradingData();
        const isLimitPlaced =
          executed.order_type === "LIMIT" && executed.execution?.status === "ACTIVE";
        pushEvent(
          isLimitPlaced ? "info" : "ok",
          isLimitPlaced
            ? `LIMIT заявка выставлена: ${executed.side === "buy" ? "Покупка" : "Продажа"} ${executed.ticker} · ${executed.lots} лот.`
            : `Заявка исполнена: ${executed.side === "buy" ? "Покупка" : "Продажа"} ${executed.ticker} · ${executed.lots} лот.`,
        );
      } catch (err) {
        if (err instanceof ApiError && err.data && typeof err.data === "object") {
          const maybeDiff = (err.data as { diff?: OrderDiffView }).diff;
          if (maybeDiff && typeof maybeDiff.id === "string") {
            patchOrderDiffInState(maybeDiff);
          }
        }
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Исполнение заявки заблокировано RiskEngine",
        );
        await refreshTradingData();
      } finally {
        setDiffBusyId(null);
      }
    },
    [patchOrderDiffInState, pushEvent, refreshTradingData],
  );

  const handleRejectOrderDiff = useCallback(
    async (diffId: string) => {
      setDiffBusyId(diffId);
      try {
        const rejected = await rejectOrderDiff(diffId, "Отклонено пользователем");
        patchOrderDiffInState(rejected);
        setActiveOrderDiff((prev) => (prev?.id === diffId ? null : prev));
        pushEvent("info", `Черновик Order Diff отклонён (${rejected.ticker})`);
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось отклонить Order Diff",
        );
      } finally {
        setDiffBusyId(null);
      }
    },
    [patchOrderDiffInState, pushEvent],
  );

  const handleSaveRiskLimits = useCallback(
    async (payload: RiskLimitsUpdatePayload) => {
      const updated = await updateRiskSettings(payload);
      setRiskLimits(updated);
      pushEvent("ok", "Лимиты RiskEngine сохранены");
    },
    [pushEvent],
  );

  const handleCaptureChart = useCallback(
    (dataBase64: string, meta: AttachmentMeta) => {
      setCopilotOpen(true);
      setPendingAttachment({
        base64: dataBase64,
        mimeType: meta.mime_type || "image/png",
        meta,
      });
      requestAnimationFrame(() => copilotInputRef.current?.focus());
      pushEvent("info", `Снимок графика ${meta.ticker ?? activeTicker} прикреплён к Copilot`);
    },
    [activeTicker, pushEvent],
  );

  // Clear selection when ticker or timeframe changes
  useEffect(() => {
    setChartSelection(null);
  }, [activeTicker, timeframe]);

  const activeUserLevels = useMemo(
    () => userLevelsByTicker[activeTicker] ?? [],
    [userLevelsByTicker, activeTicker],
  );

  const activeAiAnnotations = useMemo(
    () => (aiAnnotationsState?.ticker === activeTicker ? aiAnnotationsState.items : []),
    [aiAnnotationsState, activeTicker],
  );

  const activeBacktestTrades = useMemo(
    () => (backtestOverlay?.ticker === activeTicker ? backtestOverlay.trades : null),
    [backtestOverlay, activeTicker],
  );

  const chartContext = useMemo<ChartContext>(
    () => ({
      ticker: activeTicker,
      timeframe,
      selection: chartSelection,
      user_levels: activeUserLevels,
    }),
    [activeTicker, timeframe, chartSelection, activeUserLevels],
  );

  const handleChangeUserLevels = useCallback(
    (levels: UserChartLevel[]) => {
      setUserLevelsByTicker((prev) => ({ ...prev, [activeTicker]: levels }));
    },
    [activeTicker],
  );

  const handleShowAnnotations = useCallback(
    (annotations: ChartAnnotation[]) => {
      setAiAnnotationsState({ ticker: activeTicker, items: annotations });
      pushEvent("info", `На график ${activeTicker} добавлены слои ИИ (${annotations.length})`);
    },
    [activeTicker, pushEvent],
  );

  const handleShowBacktestTrades = useCallback(
    (tradesList: BacktestTrade[] | null, ticker: string) => {
      if (!tradesList || tradesList.length === 0) {
        setBacktestOverlay(null);
        return;
      }
      setActiveTicker(ticker);
      setBacktestOverlay({ ticker, trades: tradesList });
      pushEvent("info", `На график ${ticker} наложены сделки бэктеста (${tradesList.length})`);
    },
    [pushEvent],
  );

  const handleSendCopilotMessage = useCallback(
    async (text: string, mentions: string[]) => {
      setCopilotLoading(true);
      try {
        const response = await sendCopilotChat({
          message: text,
          active_ticker: activeTicker,
          timeframe,
          mentions,
          screenshot_base64: pendingAttachment?.base64 ?? null,
          attachment_meta: pendingAttachment?.meta ?? null,
          chart_context: chartContext,
        });
        setPendingAttachment(null);
        setCopilotMessages((prev) => [
          ...prev,
          response.user_message,
          response.assistant_message,
        ]);
        const returnedAnnotations = response.assistant_message.chart_annotations;
        if (returnedAnnotations && returnedAnnotations.length > 0) {
          setAiAnnotationsState({ ticker: activeTicker, items: returnedAnnotations });
        }
        const createdDiff = response.assistant_message.order_diff;
        if (createdDiff) {
          setOrderDiffs((prev) => [
            createdDiff,
            ...prev.filter((d) => d.id !== createdDiff.id),
          ]);
          setActiveOrderDiff(createdDiff);
          if (createdDiff.ticker !== activeTicker) {
            setActiveTicker(createdDiff.ticker);
          }
          pushEvent(
            "info",
            `Copilot подготовил DRAFT Order Diff: ${createdDiff.ticker} (${createdDiff.verdict})`,
          );
        }
      } finally {
        setCopilotLoading(false);
      }
    },
    [activeTicker, chartContext, pendingAttachment, pushEvent, timeframe],
  );

  const handleAnalyzeSelection = useCallback(
    (selection: ChartSelection) => {
      setChartSelection(selection);
      setCopilotOpen(true);
      void handleSendCopilotMessage("разбери @selection", [
        `@${activeTicker}`,
        `@${timeframe.toUpperCase()}`,
        "@selection",
      ]);
    },
    [activeTicker, handleSendCopilotMessage, timeframe],
  );

  const handleClearCopilotHistory = useCallback(async () => {
    await clearCopilotHistory();
    setCopilotMessages([]);
    pushEvent("info", "История диалога Copilot очищена");
  }, [pushEvent]);

  const handleRefreshMarket = useCallback(async () => {
    setRefreshingMarket(true);
    try {
      const res = await refreshMarketData();
      if (res.last_bar_ts) {
        setLastBarTs(res.last_bar_ts);
      }
      const [cRes, tRes] = await Promise.allSettled([
        fetchCandles(activeTickerRef.current, timeframeRef.current, 500),
        fetchTickers(),
      ]);
      if (cRes.status === "fulfilled") {
        setCandles(cRes.value);
      }
      if (tRes.status === "fulfilled") {
        setQuotes(tRes.value);
      }
      const errCount = Object.keys(res.errors ?? {}).length;
      pushEvent(
        errCount > 0 ? "warn" : "ok",
        `MOEX обновлён: ${res.updated_tickers.length} тик., +${res.new_bars_1d} (1D) / +${res.new_bars_1h} (1H)${
          errCount > 0 ? `, ошибок: ${errCount}` : ""
        }`,
      );
    } catch (err) {
      pushEvent(
        "warn",
        err instanceof Error ? err.message : "Не удалось обновить свечи MOEX",
      );
    } finally {
      setRefreshingMarket(false);
    }
  }, [pushEvent]);

  const handleCancelOrder = useCallback(
    async (orderId: string) => {
      try {
        const cancelled = await cancelActiveOrder(orderId);
        await refreshTradingData();
        pushEvent("warn", `Заявка отменена: ${cancelled.ticker} · ${cancelled.lots} лот.`);
      } catch (err) {
        pushEvent(
          "warn",
          err instanceof Error ? err.message : "Не удалось отменить заявку",
        );
      }
    },
    [pushEvent, refreshTradingData],
  );

  const handleCancelAllOrders = useCallback(async () => {
    try {
      const res = await cancelAllActiveOrders();
      await refreshTradingData();
      pushEvent("warn", `Отменено активных лимитных заявок: ${res.cancelled_count}`);
    } catch (err) {
      pushEvent(
        "warn",
        err instanceof Error ? err.message : "Не удалось отменить все заявки",
      );
    }
  }, [pushEvent, refreshTradingData]);

  const activeQuote = useMemo(
    () => quotes.find((q) => q.ticker === activeTicker) ?? null,
    [quotes, activeTicker],
  );

  const activeBrokerMode: BrokerMode =
    brokerStatus?.mode ?? portfolio?.broker_mode ?? health?.broker_mode ?? "paper";

  return (
    <div className="h-screen w-screen overflow-hidden flex flex-col bg-[#090c10] text-[#e6edf3]">
      <TopBar
        brokerMode={activeBrokerMode}
        portfolio={portfolio}
        liveSummary={null}
        hardware={hardware}
        tradingHalted={tradingHalted}
        killSwitchBusy={killSwitchBusy}
        wsConnected={wsConnected}
        copilotOpen={copilotOpen}
        onOpenConnectModal={() => setModalOpen(true)}
        onToggleKillSwitch={() => void handleToggleKillSwitch()}
        onFocusModelHub={() => setModelHubOpen(true)}
        onOpenModelHub={() => setModelHubOpen(true)}
        onOpenCopilot={() => {
          setCopilotOpen(true);
          requestAnimationFrame(() => copilotInputRef.current?.focus());
        }}
        onRefreshMarket={() => void handleRefreshMarket()}
        refreshingMarket={refreshingMarket}
        lastBarTs={lastBarTs}
      />

      {backendError && (
        <div className="shrink-0 h-7 px-3 bg-amber-500/15 border-b border-amber-500/30 flex items-center gap-2 text-[11px] text-amber-200">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          <span className="truncate">{backendError}</span>
        </div>
      )}

      {tradingHalted && (
        <div
          className="shrink-0 h-6 px-3 bg-red-600/25 border-b border-red-500/50 flex items-center gap-2 text-[11px] font-medium text-red-200"
          data-testid="halted-banner"
        >
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-red-400" />
          <span>Режим экстренной остановки (Kill Switch) активен — размещение заявок заблокировано.</span>
        </div>
      )}

      {/* Main 3-pane workspace with draggable splitters */}
      <main className="flex-1 min-h-0 flex overflow-hidden">
        <div
          className="shrink-0 flex min-h-0 overflow-hidden [&>aside]:w-full [&>aside]:min-w-0"
          style={{ width: layout.leftWidth }}
        >
          <LeftSidebar
            quotes={quotes}
            portfolio={portfolio}
            brokerMode={activeBrokerMode}
            activeTicker={activeTicker}
            resetBusy={resetBusy}
            regimes={regimesMap}
            onSelectTicker={setActiveTicker}
            onResetPaper={() => void handleResetPaper()}
          />
        </div>

        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Изменить ширину левой панели"
          aria-valuenow={layout.leftWidth}
          aria-valuemin={PANEL_BOUNDS.leftWidth.min}
          aria-valuemax={PANEL_BOUNDS.leftWidth.max}
          data-testid="splitter-left"
          onPointerDown={(e) => layout.startDrag("left", e)}
          onDoubleClick={() => layout.resetPanel("left")}
          title="Перетащите для изменения ширины · двойной клик — сброс"
          className={`w-[4px] shrink-0 cursor-col-resize transition-colors border-r border-[#1e2937]/60 ${
            layout.draggingPanel === "left"
              ? "bg-teal-500/80"
              : "bg-transparent hover:bg-teal-500/50"
          }`}
        />

        <div className="flex-1 min-w-0 flex flex-col min-h-0 overflow-hidden">
          <CandleChart
            ticker={activeTicker}
            quote={activeQuote}
            timeframe={timeframe}
            candles={candles}
            loading={candlesLoading}
            error={candlesError}
            onChangeTimeframe={setTimeframe}
            activeOrderDiff={activeOrderDiff}
            onCaptureChart={handleCaptureChart}
            userLevels={activeUserLevels}
            selection={chartSelection}
            aiAnnotations={activeAiAnnotations}
            backtestTrades={activeBacktestTrades}
            onChangeUserLevels={handleChangeUserLevels}
            onChangeSelection={setChartSelection}
            onAnalyzeSelection={handleAnalyzeSelection}
            onClearAiAnnotations={() => setAiAnnotationsState(null)}
            onClearBacktestTrades={() => setBacktestOverlay(null)}
          />

          <div
            role="separator"
            aria-orientation="horizontal"
            aria-label="Изменить высоту нижней панели"
            aria-valuenow={layout.bottomHeight}
            aria-valuemin={PANEL_BOUNDS.bottomHeight.min}
            aria-valuemax={PANEL_BOUNDS.bottomHeight.max}
            data-testid="splitter-bottom"
            onPointerDown={(e) => layout.startDrag("bottom", e)}
            onDoubleClick={() => layout.resetPanel("bottom")}
            title="Перетащите для изменения высоты · двойной клик — сброс"
            className={`h-[4px] shrink-0 cursor-row-resize transition-colors border-t border-[#1e2937]/60 ${
              layout.draggingPanel === "bottom"
                ? "bg-teal-500/80"
                : "bg-transparent hover:bg-teal-500/50"
            }`}
          />

          <BottomPanel
            ticker={activeTicker}
            orderbook={orderbook}
            tape={tape}
            activeOrders={activeOrders}
            onCancelOrder={handleCancelOrder}
            onCancelAllOrders={handleCancelAllOrders}
            onJournalEvent={pushEvent}
            height={layout.bottomHeight}
            hardware={hardware}
            mlStatus={mlStatus}
            marketStats={health?.market_stats}
            events={events}
            trades={trades}
            orderDiffs={orderDiffs}
            riskLimits={riskLimits}
            onSaveRiskLimits={handleSaveRiskLimits}
            onSelectOrderDiff={handleShowDiffOnChart}
            onApproveOrderDiff={handleApproveOrderDiff}
            onRejectOrderDiff={handleRejectOrderDiff}
            tradingHalted={tradingHalted}
            regimes={regimesMap}
            onShowNoiseBound={handleShowAnnotations}
            onShowBacktestTrades={handleShowBacktestTrades}
            showingBacktestTrades={Boolean(activeBacktestTrades && activeBacktestTrades.length > 0)}
            selectionStartDate={chartSelection?.from ?? null}
            selectionEndDate={chartSelection?.to ?? null}
          />
        </div>

        {copilotOpen && (
          <>
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="Изменить ширину AI Copilot"
              aria-valuenow={layout.copilotWidth}
              aria-valuemin={PANEL_BOUNDS.copilotWidth.min}
              aria-valuemax={PANEL_BOUNDS.copilotWidth.max}
              data-testid="splitter-copilot"
              onPointerDown={(e) => layout.startDrag("copilot", e)}
              onDoubleClick={() => layout.resetPanel("copilot")}
              title="Перетащите для изменения ширины · двойной клик — сброс"
              className={`w-[4px] shrink-0 cursor-col-resize transition-colors border-l border-[#1e2937]/60 ${
                layout.draggingPanel === "copilot"
                  ? "bg-teal-500/80"
                  : "bg-transparent hover:bg-teal-500/50"
              }`}
            />
            <div
              className="shrink-0 flex min-h-0 overflow-hidden [&>aside]:w-full [&>aside]:min-w-0"
              style={{ width: layout.copilotWidth }}
            >
              <CopilotPanel
                open={copilotOpen}
                activeTicker={activeTicker}
                timeframe={timeframe}
                hardware={hardware}
                mlStatus={mlStatus}
                inputRef={copilotInputRef}
                onClose={() => setCopilotOpen(false)}
                tickers={quotes}
                messages={copilotMessages}
                loading={copilotLoading}
                tradingHalted={tradingHalted}
                modelHubStatus={modelHubStatus}
                pendingAttachment={pendingAttachment}
                onClearAttachment={() => setPendingAttachment(null)}
                onAttachScreenshot={setPendingAttachment}
                onSendMessage={handleSendCopilotMessage}
                onClearHistory={handleClearCopilotHistory}
                onOpenModelHub={() => setModelHubOpen(true)}
                onShowDiffOnChart={handleShowDiffOnChart}
                onApproveDiff={handleApproveOrderDiff}
                onRejectDiff={handleRejectOrderDiff}
                diffBusyId={diffBusyId}
                chartContext={chartContext}
                onClearSelection={() => setChartSelection(null)}
                onShowAnnotations={handleShowAnnotations}
              />
            </div>
          </>
        )}
      </main>

      <ConnectBrokerModal
        open={modalOpen}
        brokerStatus={brokerStatus}
        onClose={() => setModalOpen(false)}
        onConnect={handleConnectBroker}
        onSwitchMode={handleSwitchMode}
      />

      <ModelHubModal
        open={modelHubOpen}
        onClose={() => setModelHubOpen(false)}
        hardware={hardware}
        onStatusChange={setModelHubStatus}
      />
    </div>
  );
}

export default App;
