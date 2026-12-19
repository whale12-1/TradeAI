import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle } from "lucide-react";
import {
  buildMarketWsUrl,
  connectBroker,
  fetchBrokerStatus,
  fetchCandles,
  fetchHardware,
  fetchHealth,
  fetchOrderbook,
  fetchPortfolio,
  fetchRiskStatus,
  fetchTickers,
  resetPaperAccount,
  setKillSwitch,
  switchBrokerMode,
} from "./lib/api";
import { TopBar } from "./components/TopBar";
import { LeftSidebar } from "./components/LeftSidebar";
import { CandleChart } from "./components/CandleChart";
import { BottomPanel, type SessionEvent } from "./components/BottomPanel";
import { CopilotPanel } from "./components/CopilotPanel";
import { ConnectBrokerModal } from "./components/ConnectBrokerModal";
import type {
  BrokerConnectionInfo,
  BrokerMode,
  BrokerStatus,
  Candle,
  HardwareTelemetry,
  HealthResponse,
  MlDiagnosticsStatus,
  Orderbook,
  PortfolioSummary,
  Quote,
  Timeframe,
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
  const [events, setEvents] = useState<SessionEvent[]>([]);

  const wsRef = useRef<WebSocket | null>(null);
  const activeTickerRef = useRef(activeTicker);
  const copilotInputRef = useRef<HTMLTextAreaElement | null>(null);
  const eventIdRef = useRef(1);

  activeTickerRef.current = activeTicker;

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

  // Initial REST bootstrap
  useEffect(() => {
    let cancelled = false;
    async function bootstrap() {
      const [hRes, hwRes, bRes, pRes, tRes, rRes] = await Promise.allSettled([
        fetchHealth(),
        fetchHardware(),
        fetchBrokerStatus(),
        fetchPortfolio(),
        fetchTickers(),
        fetchRiskStatus(),
      ]);

      if (cancelled) {
        return;
      }

      if (hRes.status === "fulfilled") {
        setHealth(hRes.value);
        setTradingHalted(hRes.value.trading_halted);
        setBackendError(null);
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
      pushEvent("ok", "Терминал инициализирован");
    }

    void bootstrap();
    return () => {
      cancelled = true;
    };
  }, [pushEvent]);

  // Load candles & fallback orderbook when ticker/timeframe changes
  useEffect(() => {
    let cancelled = false;
    setCandlesLoading(true);
    setCandlesError(null);

    Promise.allSettled([
      fetchCandles(activeTicker, timeframe, 500),
      fetchOrderbook(activeTicker, 10),
    ]).then(([cRes, obRes]) => {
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
          if (msg.portfolio_summary) {
            setPortfolio(msg.portfolio_summary);
          }
          if (typeof msg.trading_halted === "boolean") {
            setTradingHalted(msg.trading_halted);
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
  }, [pushEvent]);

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
        onFocusModelHub={() => {
          setCopilotOpen(true);
          requestAnimationFrame(() => copilotInputRef.current?.focus());
        }}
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

      {/* Main 3-pane workspace */}
      <main className="flex-1 min-h-0 flex overflow-hidden">
        <LeftSidebar
          quotes={quotes}
          portfolio={portfolio}
          brokerMode={activeBrokerMode}
          activeTicker={activeTicker}
          resetBusy={resetBusy}
          onSelectTicker={setActiveTicker}
          onResetPaper={() => void handleResetPaper()}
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
          />
          <BottomPanel
            ticker={activeTicker}
            orderbook={orderbook}
            hardware={hardware}
            mlStatus={mlStatus}
            marketStats={health?.market_stats}
            events={events}
          />
        </div>

        <CopilotPanel
          open={copilotOpen}
          activeTicker={activeTicker}
          timeframe={timeframe}
          hardware={hardware}
          mlStatus={mlStatus}
          inputRef={copilotInputRef}
          onClose={() => setCopilotOpen(false)}
        />
      </main>

      <ConnectBrokerModal
        open={modalOpen}
        brokerStatus={brokerStatus}
        onClose={() => setModalOpen(false)}
        onConnect={handleConnectBroker}
        onSwitchMode={handleSwitchMode}
      />
    </div>
  );
}

export default App;
