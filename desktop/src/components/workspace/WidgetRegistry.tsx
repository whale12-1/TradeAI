/* eslint-disable react-refresh/only-export-components */
import { lazy, Suspense, useCallback, useEffect, useState, type FunctionComponent } from "react";
import type { IDockviewPanelProps } from "dockview";
import { fetchCandles, fetchMarketTape, fetchOrderbook } from "../../lib/api";
import { publishLinkedTicker, subscribeLinkedTicker } from "../../lib/windowLinking";
import { decimalSign, formatPrice, formatRub } from "../../lib/format";
import type { WidgetType } from "../../lib/workspaceLayoutApi";
import type { Candle, Orderbook, TapePrint, Timeframe } from "../../types/api";
import { BottomPanel } from "../BottomPanel";
import { Button } from "../ui";
import { CandleChart } from "../CandleChart";
import { DomProPanel } from "../dom/DomProPanel";
import { LeftSidebar } from "../LeftSidebar";
import { AiWidgetPanel } from "./AiWidgetPanel";
import { useWorkspaceBridge, type DockableWidgetPanelParams } from "./WorkspaceBridgeContext";

const MultiChartView = lazy(() => import("../MultiChartView").then((m) => ({ default: m.MultiChartView })));

const TransactionPocketPanel = lazy(() =>
  import("../pocket/TransactionPocketPanel").then((m) => ({
    default: m.TransactionPocketPanel,
  })),
);

function useWidgetTickerLink(
  instanceId: string,
  initialTicker: string | null | undefined,
  fallbackTicker: string,
) {
  const bridge = useWorkspaceBridge();
  const cfg = bridge.getWidgetConfig(instanceId);
  const linkGroup = cfg?.link_group ?? "none";
  const ticker = (cfg?.ticker || initialTicker || fallbackTicker).toUpperCase().trim();

  useEffect(() => {
    if (linkGroup === "none") return;
    return subscribeLinkedTicker(linkGroup, (incoming) => {
      const symbol = incoming.toUpperCase().trim();
      if (!symbol || symbol === ticker) return;
      bridge.updateWidgetConfig(instanceId, { ticker: symbol });
    });
  }, [bridge, instanceId, linkGroup, ticker]);

  const setWidgetTicker = useCallback(
    (nextTicker: string) => {
      const symbol = nextTicker.toUpperCase().trim();
      if (!symbol) return;
      bridge.updateWidgetConfig(instanceId, { ticker: symbol });
      if (linkGroup !== "none") {
        publishLinkedTicker(linkGroup, symbol);
      }
      if (linkGroup === "blue" || linkGroup === "none") {
        bridge.onSelectTicker(symbol);
      }
    },
    [bridge, instanceId, linkGroup],
  );

  return { ticker, linkGroup, setWidgetTicker };
}

/**
 * Ensures a widget NEVER renders another ticker's orderbook, tape, or microstructure
 * under its own ticker label. Primary widgets read from bridge only when tickers match;
 * independent widgets fetch and poll their own ticker directly with abort cleanup.
 */
function useWidgetOrderbookAndTape(ticker: string) {
  const bridge = useWorkspaceBridge();
  const normalized = ticker.toUpperCase().trim();
  const isPrimary = normalized === bridge.activeTicker.toUpperCase().trim();
  const [localBook, setLocalBook] = useState<Orderbook | null>(null);
  const [localTape, setLocalTape] = useState<TapePrint[]>([]);

  useEffect(() => {
    if (isPrimary) {
      return;
    }
    setLocalBook((prev) => (prev && prev.ticker.toUpperCase() === normalized ? prev : null));
    setLocalTape([]);

    let disposed = false;
    let activeController: AbortController | null = null;
    const load = () => {
      if (disposed || (typeof document !== "undefined" && document.hidden)) return;
      activeController?.abort();
      const controller = new AbortController();
      activeController = controller;
      void Promise.allSettled([
        fetchOrderbook(normalized, 12, controller.signal),
        fetchMarketTape(normalized, 30, controller.signal),
      ]).then(([obRes, tapeRes]) => {
        if (disposed || controller.signal.aborted) return;
        if (obRes.status === "fulfilled" && obRes.value.ticker.toUpperCase() === normalized) {
          setLocalBook(obRes.value);
        }
        if (tapeRes.status === "fulfilled") {
          setLocalTape(tapeRes.value);
        }
      });
    };

    load();
    const timer = window.setInterval(load, 3_000);
    return () => {
      disposed = true;
      activeController?.abort();
      window.clearInterval(timer);
    };
  }, [isPrimary, normalized]);

  if (isPrimary) {
    const matchedBook =
      bridge.orderbook && bridge.orderbook.ticker.toUpperCase() === normalized
        ? bridge.orderbook
        : null;
    const matchedMicro =
      bridge.microstructure &&
      (!bridge.microstructure.ticker || bridge.microstructure.ticker.toUpperCase() === normalized)
        ? bridge.microstructure
        : null;
    return {
      orderbook: matchedBook,
      tape: matchedBook ? bridge.tape : [],
      microstructure: matchedMicro,
    };
  }

  return {
    orderbook: localBook && localBook.ticker.toUpperCase() === normalized ? localBook : null,
    tape: localTape,
    microstructure: null,
  };
}

function ChartWidgetPane({ params }: IDockviewPanelProps<DockableWidgetPanelParams>) {
  const bridge = useWorkspaceBridge();
  const cfg = bridge.getWidgetConfig(params.instanceId);
  const { ticker, setWidgetTicker } = useWidgetTickerLink(
    params.instanceId,
    params.ticker,
    bridge.activeTicker,
  );
  const tf = (cfg?.params?.timeframe as Timeframe | undefined) ?? bridge.activeTimeframe;
  const isPrimary = ticker === bridge.activeTicker && tf === bridge.activeTimeframe;

  const [localCandles, setLocalCandles] = useState<Candle[]>([]);
  const [localLoading, setLocalLoading] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  useEffect(() => {
    if (isPrimary) return;
    const controller = new AbortController();
    setLocalLoading(true);
    setLocalError(null);
    void fetchCandles(ticker, tf, 500, controller.signal)
      .then((rows) => {
        if (!controller.signal.aborted) setLocalCandles(rows);
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setLocalError(err instanceof Error ? err.message : "Ошибка загрузки графика");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLocalLoading(false);
      });
    return () => controller.abort();
  }, [isPrimary, ticker, tf]);

  const quote =
    bridge.quotes.find((q) => q.ticker.toUpperCase() === ticker.toUpperCase()) ?? null;
  const intradayEnabled =
    bridge.enabledModules === null || bridge.enabledModules.includes("intraday_micro");

  const [multiChart, setMultiChart] = useState(false);
  const multiChartEnabled =
    bridge.enabledModules === null || bridge.enabledModules.includes("multi_chart");
  useEffect(() => {
    if (!multiChartEnabled) setMultiChart(false);
  }, [multiChartEnabled]);
  const chart = (
      <CandleChart
        ticker={ticker}
        quote={quote}
        timeframe={tf}
        candles={isPrimary ? bridge.candles : localCandles}
        loading={isPrimary ? bridge.candlesLoading : localLoading}
        error={isPrimary ? bridge.candlesError : localError}
        onChangeTimeframe={(nextTf) => {
          bridge.updateWidgetConfig(params.instanceId, {
            params: { ...(cfg?.params ?? {}), timeframe: nextTf },
          });
          if (isPrimary) bridge.onChangeTimeframe(nextTf);
        }}
        activeOrderDiff={isPrimary ? bridge.activeOrderDiff : null}
        onCaptureChart={bridge.onCaptureChart}
        userLevels={isPrimary ? bridge.userLevels : []}
        selection={isPrimary ? bridge.chartSelection : null}
        aiAnnotations={isPrimary ? bridge.aiAnnotations : undefined}
        backtestTrades={isPrimary ? bridge.backtestTrades : null}
        onChangeUserLevels={isPrimary ? bridge.onChangeUserLevels : undefined}
        onChangeSelection={isPrimary ? bridge.onChangeSelection : undefined}
        onAnalyzeSelection={isPrimary ? bridge.onAnalyzeSelection : undefined}
        onAnalyzeZoneLevels={isPrimary ? bridge.onAnalyzeZoneLevels : undefined}
        zoneLevelsBusy={isPrimary ? bridge.zoneLevelsBusy : false}
        zoneAnalysis={isPrimary ? bridge.zoneAnalysis : null}
        onClearAiAnnotations={isPrimary ? bridge.onClearAiAnnotations : undefined}
        onClearBacktestTrades={bridge.onClearBacktestTrades}
        overlays={isPrimary ? bridge.overlays : null}
        showVwap={bridge.showVwap}
        showOrb={bridge.showOrb}
        onToggleVwap={bridge.onToggleVwap}
        onToggleOrb={bridge.onToggleOrb}
        intradayEnabled={intradayEnabled}
        showNewsMarkers={bridge.showNewsMarkers}
        newsMarkers={isPrimary ? bridge.newsMarkers : []}
        onToggleNewsMarkers={bridge.onToggleNewsMarkers}
        pluginOverlays={isPrimary ? bridge.pluginOverlays : []}
        showPluginOverlays={bridge.showPluginOverlays}
        onTogglePluginOverlays={bridge.onTogglePluginOverlays}
        replayMode={isPrimary ? bridge.replayMode : false}
        showReplayButton={isPrimary ? bridge.showReplayButton : false}
        onToggleReplay={isPrimary ? bridge.onToggleReplay : undefined}
        botSignals={isPrimary ? bridge.botSignals : []}
        onAcceptBotSignal={bridge.onAcceptBotSignal}
        regime={bridge.regimes[ticker] ?? null}
        positions={bridge.portfolio?.positions ?? []}
        activeOrders={bridge.activeOrders}
        conditionalOrders={bridge.conditionalOrders}
        onRiskOrderCreated={bridge.onOrderDiffCreated}
        onQuickAlert={bridge.onQuickAlert}
        onAskCopilotNews={bridge.onAskCopilotNewsFromChart}
        onReplaceOrder={bridge.onReplaceOrder}
        onReplaceStop={bridge.onReplaceStop}
        brokerMode={bridge.brokerMode}
        onDropTicker={setWidgetTicker}
      />
  );
  return (
    <div className="h-full w-full flex flex-col min-h-0 min-w-0 bg-[var(--bg-canvas)]">
      {multiChartEnabled && (
        <div className="flex shrink-0 justify-end">
          <Button size="xs" data-testid="chart-multichart-toggle" aria-pressed={multiChart} onClick={() => setMultiChart((value) => !value)}>Мультиграфик</Button>
        </div>
      )}
      {isPrimary && bridge.renderBarReplay ? bridge.renderBarReplay() : null}
      {multiChartEnabled && multiChart ? (
        <Suspense fallback={chart}>
          <MultiChartView ticker={ticker} timeframe={tf} mainChart={chart} onSelectTicker={setWidgetTicker} />
        </Suspense>
      ) : chart}
    </div>
  );
}

function DomProWidgetPane({ params }: IDockviewPanelProps<DockableWidgetPanelParams>) {
  const bridge = useWorkspaceBridge();
  const { ticker, setWidgetTicker } = useWidgetTickerLink(
    params.instanceId,
    params.ticker,
    bridge.activeTicker,
  );
  const { orderbook } = useWidgetOrderbookAndTape(ticker);

  const position =
    bridge.portfolio?.positions.find((p) => p.ticker.toUpperCase() === ticker.toUpperCase()) ?? null;

  return (
    <div className="h-full w-full flex flex-col min-h-0 min-w-0 bg-[var(--bg-canvas)] overflow-hidden">
      <DomProPanel
        ticker={ticker}
        orderbook={orderbook}
        position={position}
        activeOrders={bridge.activeOrders}
        conditionalOrders={bridge.conditionalOrders}
        tradingHalted={bridge.tradingHalted}
        brokerMode={bridge.brokerMode}
        onOrderDiffCreated={bridge.onOrderDiffCreated}
        onOrderbookPriceClick={bridge.onOrderbookPriceClick}
        onCancelOrder={bridge.onCancelOrder}
        onCancelConditionalOrder={bridge.onCancelConditionalOrder}
        onReplaceOrder={bridge.onReplaceOrder}
        onReplaceStop={bridge.onReplaceStop}
        onFlattenPosition={bridge.onFlattenPosition}
        onCancelAllOrders={bridge.onCancelAllOrders}
        onStagePocket={bridge.onStagePocket}
        onJournalEvent={bridge.onJournalEvent}
        onDropTicker={setWidgetTicker}
      />
    </div>
  );
}

function OrderbookTapeWidgetPane({ params }: IDockviewPanelProps<DockableWidgetPanelParams>) {
  const bridge = useWorkspaceBridge();
  const { ticker } = useWidgetTickerLink(params.instanceId, params.ticker, bridge.activeTicker);
  const { orderbook: book, tape } = useWidgetOrderbookAndTape(ticker);
  const bids = book?.bids.slice(0, 10) ?? [];
  const asks = book?.asks.slice(0, 10) ?? [];
  const prints = tape.slice(0, 20);
  return (
    <div
      data-testid={`orderbook-tape-widget-${params.instanceId}`}
      className="h-full w-full flex flex-col min-h-0 overflow-hidden bg-[var(--bg-canvas)] text-[11px]"
    >
      <div className="h-7 shrink-0 px-2.5 flex items-center justify-between border-b border-[var(--border-subtle)] text-[10.5px] text-[var(--text-secondary)]">
        <span className="font-semibold text-[var(--text-primary)]">{ticker}</span>
        <span className="font-num tabular-nums">
          Спред: {book?.spread_abs != null ? `${formatPrice(book.spread_abs)} ₽` : "—"}
        </span>
      </div>
      <div className="flex-1 min-h-0 grid grid-cols-2 divide-x divide-[var(--border-subtle)] overflow-hidden">
        <div className="overflow-y-auto p-1.5 font-num tabular-nums space-y-0.5">
          {bids.map((lvl, i) => (
            <div key={`b-${i}`} className="flex justify-between text-[var(--color-up)]">
              <span>{formatPrice(lvl.price)}</span>
              <span className="text-[var(--text-secondary)]">{lvl.quantity}</span>
            </div>
          ))}
          {asks.map((lvl, i) => (
            <div key={`a-${i}`} className="flex justify-between text-[var(--color-down)]">
              <span>{formatPrice(lvl.price)}</span>
              <span className="text-[var(--text-secondary)]">{lvl.quantity}</span>
            </div>
          ))}
        </div>
        <div className="overflow-y-auto p-1.5 font-num tabular-nums space-y-0.5">
          {prints.length === 0 ? (
            <div className="text-center text-[10px] text-[var(--text-muted)] py-4">Лента пуста</div>
          ) : (
            prints.map((p, i) => (
              <div
                key={`t-${i}`}
                className={`flex justify-between ${p.side === "BUY" ? "text-[var(--color-up)]" : "text-[var(--color-down)]"}`}
              >
                <span>{formatPrice(p.price)}</span>
                <span className="text-[var(--text-muted)]">{p.lots}</span>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}

function WatchlistWidgetPane() {
  const bridge = useWorkspaceBridge();
  const intradayEnabled =
    bridge.enabledModules === null || bridge.enabledModules.includes("intraday_micro");
  return (
    <div className="h-full w-full flex flex-col min-h-0 overflow-hidden bg-[var(--bg-surface)] [&>aside]:w-full [&>aside]:min-w-0 [&>aside]:h-full">
      <LeftSidebar
        quotes={bridge.quotes}
        portfolio={bridge.portfolio}
        brokerMode={bridge.brokerMode}
        activeTicker={bridge.activeTicker}
        resetBusy={bridge.resetBusy}
        regimes={bridge.regimes}
        onSelectTicker={bridge.onSelectTicker}
        onSelectInstrument={bridge.onSelectInstrument}
        universeCounts={bridge.universeCounts}
        onResetPaper={bridge.onResetPaper}
        scannerRows={bridge.scannerRows}
        scannerLoading={bridge.scannerLoading}
        scannerFilter={bridge.scannerFilter}
        onScannerFilterChange={bridge.onScannerFilterChange}
        onRefreshScanner={bridge.onRefreshScanner}
        intradayEnabled={intradayEnabled}
      />
    </div>
  );
}

function PortfolioWidgetPane() {
  const bridge = useWorkspaceBridge();
  const portfolio = bridge.portfolio;
  return (
    <div
      data-testid="portfolio-widget-pane"
      className="h-full w-full flex flex-col min-h-0 overflow-y-auto p-3 bg-[var(--bg-surface)] text-[11px]"
    >
      <div className="space-y-1.5 border-b border-[var(--border-subtle)] pb-2 font-num tabular-nums">
        <div className="flex justify-between">
          <span className="text-[var(--text-muted)]">Счёт</span>
          <span className="font-semibold text-[var(--text-primary)]">
            {formatRub(portfolio?.total_equity_rub)}
          </span>
        </div>
        <div className="flex justify-between">
          <span className="text-[var(--text-muted)]">Свободно</span>
          <span>{formatRub(portfolio?.cash_rub)}</span>
        </div>
        <div className="flex justify-between">
          <span className="text-[var(--text-muted)]">Позиции</span>
          <span>{formatRub(portfolio?.positions_value_rub)}</span>
        </div>
      </div>
      <div className="mt-2 divide-y divide-[var(--border-subtle)]">
        {(portfolio?.positions ?? []).length === 0 ? (
          <div className="py-6 text-center text-[var(--text-muted)]">Открытых позиций нет</div>
        ) : (
          (portfolio?.positions ?? []).map((pos) => (
            <button
              key={pos.ticker}
              type="button"
              onClick={() => bridge.onSelectTicker(pos.ticker)}
              className="w-full py-1.5 flex items-center justify-between hover:bg-white/[0.04] px-1 rounded cursor-pointer font-num tabular-nums text-left"
            >
              <div>
                <div className="font-semibold text-[var(--text-primary)]">{pos.ticker}</div>
                <div className="text-[10px] text-[var(--text-muted)]">
                  {pos.lots} л. · ср. {formatPrice(pos.avg_price)}
                </div>
              </div>
              <span
                className={
                  (decimalSign(pos.unrealized_pnl) ?? 0) >= 0
                    ? "text-[var(--color-up)]"
                    : "text-[var(--color-down)]"
                }
              >
                {formatRub(pos.unrealized_pnl)}
              </span>
            </button>
          ))
        )}
      </div>
    </div>
  );
}

function OrdersStopsWidgetPane({ params }: IDockviewPanelProps<DockableWidgetPanelParams>) {
  const bridge = useWorkspaceBridge();
  const { ticker, linkGroup, setWidgetTicker } = useWidgetTickerLink(
    params.instanceId,
    params.ticker,
    bridge.activeTicker,
  );
  const { orderbook, tape, microstructure } = useWidgetOrderbookAndTape(ticker);
  const activePosition =
    bridge.portfolio?.positions.find((p) => p.ticker.toUpperCase() === ticker.toUpperCase()) ?? null;
  const activeQuote =
    bridge.quotes.find((q) => q.ticker.toUpperCase() === ticker.toUpperCase()) ?? null;
  return (
    <div className="h-full w-full flex flex-col min-h-0 overflow-hidden bg-[var(--bg-surface)]">
      <BottomPanel
        fillContainer
        ticker={ticker}
        isIndex={activeQuote?.is_index}
        orderbook={orderbook}
        microstructure={microstructure}
        tape={tape}
        activeOrders={bridge.activeOrders}
        hardware={bridge.hardware}
        mlStatus={bridge.mlStatus}
        marketStats={bridge.marketStats}
        events={bridge.events}
        trades={bridge.trades}
        orderDiffs={bridge.orderDiffs}
        riskLimits={bridge.riskLimits}
        regimes={bridge.regimes}
        tradingHalted={bridge.tradingHalted}
        selectionStartDate={bridge.chartSelection?.from ?? null}
        selectionEndDate={bridge.chartSelection?.to ?? null}
        onApproveOrderDiff={bridge.onApproveOrderDiff}
        onRejectOrderDiff={bridge.onRejectOrderDiff}
        onSelectOrderDiff={bridge.onShowOrderDiffOnChart}
        onSaveRiskLimits={bridge.onSaveRiskLimits}
        onCancelOrder={bridge.onCancelOrder}
        onCancelAllOrders={bridge.onCancelAllOrders}
        onShowNoiseBound={bridge.onShowNoiseBound}
        onShowBacktestTrades={bridge.onShowBacktestTrades}
        showingBacktestTrades={bridge.showingBacktestTrades}
        feedStatus={bridge.feedStatus}
        simulatorEnabled={bridge.simulatorEnabled}
        onToggleSimulator={bridge.onToggleSimulator}
        onJournalEvent={bridge.onJournalEvent}
        onNewsUpdated={bridge.onNewsUpdated}
        onAskCopilot={bridge.onAskCopilot}
        onSelectTicker={setWidgetTicker}
        onDropTicker={setWidgetTicker}
        enabledModules={bridge.enabledModules}
        onOpenConditionalOrderModal={bridge.onOpenConditionalOrderModal}
        conditionalOrdersRefreshKey={bridge.conditionalOrdersRefreshKey}
        onOrderbookPriceClick={bridge.onOrderbookPriceClick}
        domLinkGroup={linkGroup}
        onChangeDomLinkGroup={(next) =>
          bridge.updateWidgetConfig(params.instanceId, { link_group: next })
        }
        onReplaceOrder={bridge.onReplaceOrder}
        onReplaceStop={bridge.onReplaceStop}
        onForceExecuteStop={bridge.onForceExecuteStop}
        onCancelFiltered={bridge.onCancelFiltered}
        onOpenCalendar={bridge.onOpenCalendar}
        onFlattenPosition={bridge.onFlattenPosition}
        onReversePosition={bridge.onReversePosition}
        onPositionAction={bridge.onPositionAction}
        onOrderDiffCreated={bridge.onOrderDiffCreated}
        pocketRefreshKey={bridge.pocketRefreshKey}
        onPocketExecuted={bridge.onPocketExecuted}
        onStagePocket={bridge.onStagePocket}
        brokerError={bridge.brokerError}
        brokerMode={bridge.brokerMode}
        activePosition={activePosition}
        liveBotSignals={bridge.botSignals}
        liveTransactionEvents={bridge.liveTransactionEvents}
        onAcceptBotSignal={bridge.onAcceptBotSignal}
        alerts={bridge.alerts}
        alertEvents={bridge.alertEvents}
        lastPrice={activeQuote?.last_price ?? null}
        alertSoundEnabled={bridge.alertSoundEnabled}
        onToggleAlertSound={bridge.onToggleAlertSound}
        onRefreshAlerts={bridge.onRefreshAlerts}
      />
    </div>
  );
}

function PocketWidgetPane() {
  const bridge = useWorkspaceBridge();
  return (
    <div className="h-full w-full flex flex-col min-h-0 overflow-hidden bg-[var(--bg-surface)]">
      <Suspense fallback={null}>
        <TransactionPocketPanel
          brokerMode={bridge.brokerMode}
          refreshKey={bridge.pocketRefreshKey}
          onChanged={bridge.onPocketExecuted}
        />
      </Suspense>
    </div>
  );
}

function ScreenerWidgetPane() {
  const bridge = useWorkspaceBridge();
  return <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">{bridge.renderScreener()}</div>;
}

function BondsWidgetPane() {
  const bridge = useWorkspaceBridge();
  return <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">{bridge.renderBonds()}</div>;
}

function OptionsWidgetPane() {
  const bridge = useWorkspaceBridge();
  return <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">{bridge.renderOptions()}</div>;
}

function AutopilotWidgetPane() {
  const bridge = useWorkspaceBridge();
  return <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">{bridge.renderAutopilot()}</div>;
}

function CopilotWidgetPane() {
  const bridge = useWorkspaceBridge();
  return (
    <div className="h-full w-full flex min-h-0 overflow-hidden [&>aside]:w-full [&>aside]:min-w-0 [&>aside]:h-full">
      {bridge.renderCopilot()}
    </div>
  );
}

function JournalWidgetPane() {
  const bridge = useWorkspaceBridge();
  return <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">{bridge.renderJournal()}</div>;
}

function NewsWidgetPane() {
  const bridge = useWorkspaceBridge();
  return <div className="h-full w-full flex flex-col min-h-0 min-w-0 overflow-hidden">{bridge.renderNews()}</div>;
}

function AiWidgetCard({ params }: IDockviewPanelProps<DockableWidgetPanelParams>) {
  const bridge = useWorkspaceBridge();
  const cfg = bridge.getWidgetConfig(params.instanceId);
  const rawWidgetId = cfg?.params?.ai_widget_id ?? params.params?.ai_widget_id;
  const aiWidgetId = typeof rawWidgetId === "string" && rawWidgetId ? rawWidgetId : null;
  return (
    <AiWidgetPanel
      instanceId={params.instanceId}
      aiWidgetId={aiWidgetId}
      onSelectWidgetId={(nextId) =>
        bridge.updateWidgetConfig(params.instanceId, {
          params: { ...(cfg?.params ?? {}), ai_widget_id: nextId },
        })
      }
      onFocusOrOpenWidget={bridge.onFocusOrOpenWidget}
    />
  );
}

export const DOCKVIEW_COMPONENTS: Record<
  WidgetType,
  FunctionComponent<IDockviewPanelProps<DockableWidgetPanelParams>>
> = {
  chart: ChartWidgetPane,
  dom_pro: DomProWidgetPane,
  orderbook_tape: OrderbookTapeWidgetPane,
  watchlist: WatchlistWidgetPane,
  portfolio: PortfolioWidgetPane,
  screener: ScreenerWidgetPane,
  bonds: BondsWidgetPane,
  options: OptionsWidgetPane,
  orders_stops: OrdersStopsWidgetPane,
  pocket: PocketWidgetPane,
  journal: JournalWidgetPane,
  news: NewsWidgetPane,
  autopilot: AutopilotWidgetPane,
  copilot: CopilotWidgetPane,
  ai_widget: AiWidgetCard,
};
