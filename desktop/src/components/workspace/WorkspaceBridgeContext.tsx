/* eslint-disable react-refresh/only-export-components */
import { createContext, useContext, type ReactNode } from "react";
import type { WidgetInstanceConfig, WidgetType } from "../../lib/workspaceLayoutApi";
import type { LinkGroup } from "../../lib/windowLinking";
import type {
  ActiveOrder,
  AlertEventView,
  AlertView,
  BacktestTrade,
  BotLiveSignal,
  BrokerMode,
  BrokerTransactionView,
  Candle,
  ChartAnnotation,
  ChartSelection,
  ConditionalOrderView,
  HardwareTelemetry,
  IntradayOverlaysResponse,
  IntradayScannerRow,
  MarketRegimeView,
  MarketStats,
  MicrostructureSnapshot,
  MlDiagnosticsStatus,
  NewsChartMarker,
  Orderbook,
  OrderDiffView,
  PluginOverlay,
  PocketItemInput,
  PortfolioSummary,
  Position,
  Quote,
  RiskLimits,
  RiskLimitsUpdatePayload,
  TapePrint,
  Timeframe,
  TradeRecordView,
  UniverseCounts,
  UserChartLevel,
  WideInstrument,
  ZoneAnalysisResponse,
} from "../../types/api";
import type { AttachmentMeta } from "../../types/api";
import type { AnyChartAnnotation } from "../CandleChart";
import type { SessionEvent } from "../BottomPanel";
import type { WorkspaceAiContext } from "../../lib/aiContext";

export interface DockableWidgetPanelParams {
  instanceId: string;
  widgetType: WidgetType;
  title?: string | null;
  linkGroup: LinkGroup;
  ticker?: string | null;
  params: Record<string, unknown>;
}

export interface WorkspaceBridgeValue {
  activeTicker: string;
  activeTimeframe: Timeframe;
  brokerMode: BrokerMode;
  tradingHalted: boolean;
  quotes: Quote[];
  candles: Candle[];
  candlesLoading: boolean;
  candlesError: string | null;
  orderbook: Orderbook | null;
  microstructure: MicrostructureSnapshot | null;
  tape: TapePrint[];
  portfolio: PortfolioSummary | null;
  activeOrders: ActiveOrder[];
  conditionalOrders: ConditionalOrderView[];
  hardware: HardwareTelemetry | null;
  mlStatus: MlDiagnosticsStatus | null;
  marketStats?: MarketStats;
  events: SessionEvent[];
  trades: TradeRecordView[];
  orderDiffs: OrderDiffView[];
  riskLimits: RiskLimits | null;
  regimes: Record<string, MarketRegimeView>;
  alerts: AlertView[];
  alertEvents: AlertEventView[];
  botSignals: BotLiveSignal[];
  liveTransactionEvents?: BrokerTransactionView[];
  enabledModules: string[] | null;
  overlays: IntradayOverlaysResponse | null;
  showVwap: boolean;
  showOrb: boolean;
  showNewsMarkers: boolean;
  newsMarkers: NewsChartMarker[];
  pluginOverlays: PluginOverlay[];
  showPluginOverlays: boolean;
  replayMode: boolean;
  showReplayButton: boolean;
  activeOrderDiff: OrderDiffView | null;
  userLevels: UserChartLevel[];
  chartSelection: ChartSelection | null;
  aiAnnotations: AnyChartAnnotation[];
  zoneAnalysis: ZoneAnalysisResponse | null;
  zoneLevelsBusy: boolean;
  backtestTrades: BacktestTrade[] | null;
  showingBacktestTrades: boolean;
  scannerRows: IntradayScannerRow[];
  scannerLoading: boolean;
  scannerFilter: "all" | "stock" | "futures";
  resetBusy: boolean;
  universeCounts?: UniverseCounts | null;
  brokerError: string | null;
  feedStatus?: string | null;
  simulatorEnabled?: boolean;
  conditionalOrdersRefreshKey: number;
  pocketRefreshKey: number;
  alertSoundEnabled: boolean;
  copilotOpen: boolean;
  copilotAllowed: boolean;
  workspaceAiContext?: WorkspaceAiContext | null;
  renderCopilot: () => ReactNode;
  renderAutopilot: () => ReactNode;
  renderOptions: () => ReactNode;
  renderBonds: () => ReactNode;
  renderScreener: () => ReactNode;
  renderJournal: () => ReactNode;
  renderNews: () => ReactNode;
  renderBarReplay?: () => ReactNode;
  // Callbacks
  onSelectTicker: (ticker: string) => void;
  onSelectInstrument?: (instrument: WideInstrument) => void;
  onChangeTimeframe: (tf: Timeframe) => void;
  onToggleVwap: () => void;
  onToggleOrb: () => void;
  onToggleNewsMarkers?: () => void;
  onTogglePluginOverlays?: () => void;
  onToggleReplay?: () => void;
  onResetPaper: () => Promise<void> | void;
  onScannerFilterChange: (filter: "all" | "stock" | "futures") => void;
  onRefreshScanner: () => void;
  onCaptureChart?: (dataBase64: string, meta: AttachmentMeta) => void;
  onChangeUserLevels?: (levels: UserChartLevel[]) => void;
  onChangeSelection?: (selection: ChartSelection | null) => void;
  onAnalyzeSelection?: (selection: ChartSelection) => void;
  onAnalyzeZoneLevels?: (selection: ChartSelection) => Promise<void> | void;
  onClearAiAnnotations?: () => void;
  onQuickAlert?: (ticker: string, price: string) => void;
  onAskCopilotNewsFromChart?: (news: {
    id: string;
    title: string;
    primary_source: string;
    ts: string;
    category?: string;
    sentiment?: string;
    impact_score?: number;
    shock_level?: string;
    tickers?: string[];
  }) => void;
  onAskCopilot?: (prompt: string) => void;
  onOrderDiffCreated?: (diff: OrderDiffView) => void;
  onApproveOrderDiff?: (diffId: string) => Promise<void>;
  onRejectOrderDiff?: (diffId: string) => Promise<void>;
  onSaveRiskLimits?: (payload: RiskLimitsUpdatePayload) => Promise<void>;
  onCancelOrder?: (orderId: string) => Promise<void> | void;
  onCancelAllOrders?: () => Promise<void> | void;
  onCancelConditionalOrder?: (orderId: string) => Promise<void> | void;
  onReplaceOrder?: (order: ActiveOrder, initialPrice?: string) => void;
  onReplaceStop?: (stop: ConditionalOrderView, initialPrice?: string) => void;
  onForceExecuteStop?: (stop: ConditionalOrderView) => void;
  onCancelFiltered?: (filter: {
    ticker?: string;
    side?: "BUY" | "SELL";
    includeStops: boolean;
  }) => Promise<void> | void;
  onFlattenPosition?: (ticker: string) => Promise<void> | void;
  onReversePosition?: (ticker: string) => Promise<void> | void;
  onPositionAction?: (position: Position) => void;
  onOpenCalendar?: () => void;
  onOpenConditionalOrderModal?: (ticker?: string) => void;
  onOrderbookPriceClick?: (side: "BID" | "ASK", price: string, lots?: number) => void;
  onStagePocket?: (item: PocketItemInput) => Promise<void> | void;
  onPocketExecuted?: () => void;
  onAcceptBotSignal?: (signal: BotLiveSignal) => void;
  onToggleAlertSound?: () => void;
  onRefreshAlerts?: () => Promise<void> | void;
  onToggleSimulator?: (enabled: boolean) => Promise<void> | void;
  onShowNoiseBound?: (annotations: ChartAnnotation[]) => void;
  onShowOrderDiffOnChart?: (diff: OrderDiffView) => void;
  onShowBacktestTrades?: (trades: BacktestTrade[] | null, ticker: string) => void;
  onClearBacktestTrades?: () => void;
  onNewsUpdated?: () => void;
  onJournalEvent?: (level: "info" | "warn" | "ok", text: string) => void;
  // Modular widget controls
  getWidgetConfig: (instanceId: string) => WidgetInstanceConfig | undefined;
  updateWidgetConfig: (
    instanceId: string,
    patch: Partial<Pick<WidgetInstanceConfig, "title" | "link_group" | "ticker" | "params">>,
  ) => void;
  closeWidget: (instanceId: string) => void;
  tearOffWidget?: (params: import("../../lib/tearoff").DetachedModuleParams) => void;
  // Stage 24B AI workspace bridge
  attachedAiWidgets?: import("../../types/aiWorkspace").AttachedWidgetContext[];
  onToggleAttachWidgetToAi?: (ctx: import("../../types/aiWorkspace").AttachedWidgetContext) => void;
  onFocusOrOpenWidget?: (
    widgetType: import("../../lib/workspaceLayoutApi").WidgetType,
    ticker?: string | null,
  ) => void;
  onPinAiWidget?: (spec: import("../../types/aiWorkspace").AiWidgetSpecV1) => Promise<void>;
}

const WorkspaceBridgeContext = createContext<WorkspaceBridgeValue | null>(null);

export function WorkspaceBridgeProvider({
  value,
  children,
}: {
  value: WorkspaceBridgeValue;
  children: ReactNode;
}) {
  return (
    <WorkspaceBridgeContext.Provider value={value}>{children}</WorkspaceBridgeContext.Provider>
  );
}

export function useWorkspaceBridge(): WorkspaceBridgeValue {
  const ctx = useContext(WorkspaceBridgeContext);
  if (!ctx) {
    throw new Error("useWorkspaceBridge must be used inside WorkspaceBridgeProvider.");
  }
  return ctx;
}
