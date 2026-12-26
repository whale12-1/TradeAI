import type {
  ActiveOrder,
  AddNewsSourcePayload,
  AlertCreatePayload,
  AlertEventView,
  AlertUpdatePayload,
  AlertView,
  BacktestRequest,
  BacktestResult,
  BacktestStrategyMeta,
  BondPurchaseCalc,
  BondsListResponse,
  BootstrapResponse,
  BrokerConnectPayload,
  BrokerConnectionInfo,
  BrokerMode,
  BrokerStatus,
  BotAnalyticsResponse,
  BotCandidateAdoptResponse,
  BotDriftEventsResponse,
  BotMode,
  BotReplayRequest,
  BotReplayResponse,
  BotSearchRequest,
  BotSearchResponse,
  BotSearchRunResponse,
  BotTournamentBot,
  BotTournamentResponse,
  BotTradesResponse,
  CancelAllOrdersResponse,
  Candle,
  CloudConfigUpdatePayload,
  ConditionalOrderDraftPayload,
  ConditionalOrderMutationResponse,
  ConditionalOrdersListResponse,
  ConditionalOrderView,
  CooldownResetResponse,
  CopilotChatRequest,
  CopilotChatResponse,
  CopilotFeedbackPayload,
  CopilotFeedbackView,
  CopilotMessageView,
  CreateWorkspacePayload,
  DatasetExportResponse,
  DatasetPreviewResponse,
  DatasetStats,
  DownloadJobView,
  FeedStatusResponse,
  HardwareTelemetry,
  HealthResponse,
  IntradayOverlaysResponse,
  IntradayScannerRow,
  JournalAiReviewResponse,
  JournalEntryUpsertPayload,
  JournalTradeView,
  MarketRefreshResponse,
  MarketRegimeView,
  MarketSearchResponse,
  MicrostructureSnapshot,
  MlDiagnosticsStatus,
  ModelCatalogItem,
  ModelHubStatus,
  ModulesStatusResponse,
  NewsChartMarkersResponse,
  NewsListResponse,
  NewsRefreshResponse,
  NewsSeedDemoResponse,
  NewsSourcesResponse,
  NewsSourceView,
  Orderbook,
  OrderDiffCreatePayload,
  OrderDiffView,
  PluginOverlaysResponse,
  PluginRunResult,
  PluginsListResponse,
  PluginSourceResponse,
  PluginSourceUpdateResponse,
  PluginSummary,
  PortfolioDiagnosticsView,
  PortfolioSummary,
  PostTradeCoachResponse,
  PostTradeMetric,
  ReconciliationStatus,
  Quote,
  RecorderLabelNowResponse,
  RecorderStatusResponse,
  RegisteredModelView,
  RegisterLocalModelPayload,
  ReindexStatus,
  ReplayCreatePayload,
  ReplayFinishReport,
  ReplayOrderPayload,
  ReplayOrderResponse,
  ReplaySessionState,
  RetentionUpdateResponse,
  RiskLimits,
  RiskLimitsUpdatePayload,
  RiskAuditResponse,
  RiskSizeRequest,
  RiskSizeResponse,
  RiskStatus,
  ScreenCaptureResult,
  ScreenerResponse,
  SessionGuardStatus,
  StartModelDownloadPayload,
  StoragePurgeResponse,
  StorageUsageResponse,
  TapePrint,
  TickerDiagnosticsResponse,
  Timeframe,
  TradeRecordView,
  UpdateWorkspacePayload,
  UserWorkspace,
  WorkspacesListResponse,
  XraySummaryResponse,
  ZoneAnalysisRequest,
  ZoneAnalysisResponse,
} from "../types/api";

interface TauriBackendStatus {
  managed: boolean;
  running: boolean;
  host: string;
  port: number;
  pid: number | null;
  reachable: boolean;
  message: string | null;
}

declare global {
  interface Window {
    __TAURI_INTERNALS__?: unknown;
  }
}

export function isTauriRuntime(): boolean {
  return typeof window !== "undefined" && Boolean(window.__TAURI_INTERNALS__);
}

let cachedSessionToken: string | null | undefined;
let cachedApiBase: string | undefined;
let lastAuthMismatchEmitAt = 0;

export function resetApiConnectionCache(): void {
  cachedSessionToken = undefined;
  cachedApiBase = undefined;
  lastAuthMismatchEmitAt = 0;
}

function emitAuthMismatch(detail: string): void {
  if (typeof window === "undefined") {
    return;
  }
  const now = Date.now();
  if (now - lastAuthMismatchEmitAt < 5_000) {
    return;
  }
  lastAuthMismatchEmitAt = now;
  window.dispatchEvent(
    new CustomEvent("tradecursor:auth-mismatch", { detail: { message: detail } }),
  );
}

async function tauriInvoke<T>(
  command: string,
  args?: Record<string, unknown>,
): Promise<T | null> {
  if (!isTauriRuntime()) {
    return null;
  }
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<T>(command, args);
  } catch {
    return null;
  }
}

export async function resolveSessionToken(): Promise<string | null> {
  if (cachedSessionToken !== undefined) {
    return cachedSessionToken;
  }
  if (!isTauriRuntime()) {
    cachedSessionToken = null;
    return null;
  }
  const token = await tauriInvoke<string | null>("get_session_token");
  cachedSessionToken = token ?? null;
  return cachedSessionToken;
}

export async function resolveApiBase(): Promise<string> {
  if (cachedApiBase !== undefined) {
    return cachedApiBase;
  }
  const envBase = import.meta.env.VITE_API_BASE as string | undefined;
  if (envBase) {
    cachedApiBase = envBase.replace(/\/$/, "");
    return cachedApiBase;
  }
  if (isTauriRuntime()) {
    const status = await tauriInvoke<TauriBackendStatus>("get_backend_status");
    // When Tauri spawned a managed backend (including on a dynamic fallback port),
    // always target it directly even in Vite dev mode (port 1420).
    if (status?.managed && status.port) {
      const host = status.host || "127.0.0.1";
      cachedApiBase = `http://${host}:${status.port}`;
      return cachedApiBase;
    }
    if (typeof window !== "undefined" && window.location.port === "1420") {
      cachedApiBase = "";
      return cachedApiBase;
    }
    const host = status?.host || "127.0.0.1";
    const port = status?.port || 8765;
    cachedApiBase = `http://${host}:${port}`;
    return cachedApiBase;
  }
  // In Vite dev server browser mode, relative /api uses Vite proxy cleanly.
  if (typeof window !== "undefined" && window.location.port === "1420") {
    cachedApiBase = "";
    return cachedApiBase;
  }
  cachedApiBase = "";
  return cachedApiBase;
}

export async function buildMarketWsUrl(ticker: string): Promise<string> {
  const base = await resolveApiBase();
  const token = await resolveSessionToken();
  const params = new URLSearchParams({ ticker });
  if (token) {
    params.set("token", token);
  }
  if (base) {
    const wsBase = base.replace(/^http/, "ws");
    return `${wsBase}/ws/market?${params.toString()}`;
  }
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/ws/market?${params.toString()}`;
}

export class ApiError extends Error {
  status: number;
  data?: unknown;

  constructor(status: number, message: string, data?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("X-Session-Token", token);
  }
  const response = await fetch(`${base}${path}`, {
    ...init,
    headers,
  });
  if (!response.ok) {
    let detail = `Ошибка сервера (${response.status})`;
    let errData: unknown;
    try {
      const errBody = (await response.json()) as {
        detail?: string;
        message?: string;
        [key: string]: unknown;
      };
      errData = errBody;
      if (typeof errBody.detail === "string" && errBody.detail.trim()) {
        detail = errBody.detail;
      } else if (typeof errBody.message === "string" && errBody.message.trim()) {
        detail = errBody.message;
      }
    } catch {
      // Keep default Russian error message.
    }
    if (response.status === 401 && /X-Session-Token|токен|сесс/i.test(detail)) {
      emitAuthMismatch(detail);
    }
    throw new ApiError(response.status, detail, errData);
  }
  return (await response.json()) as T;
}

export interface NormalizedHardwareResponse {
  hardware: HardwareTelemetry;
  ml: MlDiagnosticsStatus | null;
}

function isNestedHardware(
  payload: unknown,
): payload is { hardware: HardwareTelemetry; ml?: MlDiagnosticsStatus; ml_status?: MlDiagnosticsStatus } {
  return (
    typeof payload === "object" &&
    payload !== null &&
    "hardware" in payload &&
    typeof (payload as { hardware: unknown }).hardware === "object"
  );
}

export async function fetchHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/v1/health");
}

export async function fetchHardware(): Promise<NormalizedHardwareResponse> {
  const raw = await requestJson<
    HardwareTelemetry | { hardware: HardwareTelemetry; ml?: MlDiagnosticsStatus; ml_status?: MlDiagnosticsStatus }
  >("/api/v1/system/hardware");
  if (isNestedHardware(raw)) {
    return {
      hardware: raw.hardware,
      ml: raw.ml_status ?? raw.ml ?? raw.hardware.ml_status ?? null,
    };
  }
  return {
    hardware: raw,
    ml: raw.ml_status ?? null,
  };
}

export async function fetchBrokerStatus(): Promise<BrokerStatus> {
  return requestJson<BrokerStatus>("/api/v1/broker/status");
}

export async function connectBroker(payload: BrokerConnectPayload): Promise<BrokerConnectionInfo> {
  return requestJson<BrokerConnectionInfo>("/api/v1/broker/connect", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function switchBrokerMode(
  mode: BrokerMode,
  options?: { confirm_phrase?: string },
): Promise<BrokerStatus> {
  return requestJson<BrokerStatus>("/api/v1/broker/mode", {
    method: "POST",
    body: JSON.stringify({
      mode,
      ...(options?.confirm_phrase !== undefined ? { confirm_phrase: options.confirm_phrase } : {}),
    }),
  });
}

export async function fetchReconciliationStatus(): Promise<ReconciliationStatus> {
  return requestJson<ReconciliationStatus>("/api/v1/broker/reconcile/status");
}

export async function triggerReconciliation(): Promise<ReconciliationStatus> {
  return requestJson<ReconciliationStatus>("/api/v1/broker/reconcile", {
    method: "POST",
  });
}

export async function fetchPostTradeTrades(
  limit = 50,
): Promise<{ items: PostTradeMetric[]; count: number }> {
  return requestJson<{ items: PostTradeMetric[]; count: number }>(
    `/api/v1/post-trade/trades?limit=${encodeURIComponent(String(limit))}`,
  );
}

export async function runPostTradeCoach(limit = 50): Promise<PostTradeCoachResponse> {
  return requestJson<PostTradeCoachResponse>("/api/v1/post-trade/coach", {
    method: "POST",
    body: JSON.stringify({ limit }),
  });
}

export async function resetPaperAccount(): Promise<PortfolioSummary> {
  return requestJson<PortfolioSummary>("/api/v1/paper/reset", {
    method: "POST",
  });
}

export async function fetchPortfolio(): Promise<PortfolioSummary> {
  return requestJson<PortfolioSummary>("/api/v1/portfolio");
}

export async function fetchTickers(): Promise<Quote[]> {
  const payload = await requestJson<Quote[] | { tickers?: Quote[]; quotes?: Quote[] }>(
    "/api/v1/market/tickers",
  );
  if (Array.isArray(payload)) {
    return payload;
  }
  return payload.quotes ?? payload.tickers ?? [];
}

export async function fetchCandles(
  ticker: string,
  timeframe: Timeframe,
  limit = 500,
  signal?: AbortSignal,
): Promise<Candle[]> {
  const params = new URLSearchParams({ timeframe, limit: String(limit) });
  const payload = await requestJson<Candle[] | { candles?: Candle[] }>(
    `/api/v1/market/${encodeURIComponent(ticker)}/candles?${params.toString()}`,
    signal ? { signal } : undefined,
  );
  if (Array.isArray(payload)) {
    return payload;
  }
  return payload.candles ?? [];
}

export async function fetchOrderbook(
  ticker: string,
  depth = 10,
  signal?: AbortSignal,
): Promise<Orderbook> {
  return requestJson<Orderbook>(
    `/api/v1/market/${encodeURIComponent(ticker)}/orderbook?depth=${encodeURIComponent(String(depth))}`,
    signal ? { signal } : undefined,
  );
}

export async function fetchRiskStatus(): Promise<RiskStatus> {
  return requestJson<RiskStatus>("/api/v1/risk/status");
}

export async function setKillSwitch(active: boolean, reason?: string): Promise<RiskStatus> {
  return requestJson<RiskStatus>("/api/v1/risk/kill-switch", {
    method: "POST",
    body: JSON.stringify({ active, reason }),
  });
}

/* ============================================================================
 * Stage 2 — Risk Limits, Order Diff & Trades Journal
 * ========================================================================== */

export async function fetchRiskSettings(): Promise<RiskLimits> {
  return requestJson<RiskLimits>("/api/v1/risk/settings");
}

export async function updateRiskSettings(
  payload: RiskLimitsUpdatePayload,
  signal?: AbortSignal,
): Promise<RiskLimits> {
  return requestJson<RiskLimits>("/api/v1/risk/settings", {
    method: "PUT",
    body: JSON.stringify(payload),
    signal,
  });
}

export async function createOrderDiff(payload: OrderDiffCreatePayload): Promise<OrderDiffView> {
  return requestJson<OrderDiffView>("/api/v1/orders/diffs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchOrderDiffs(params?: {
  status?: string;
  ticker?: string;
  limit?: number;
}): Promise<OrderDiffView[]> {
  const qs = new URLSearchParams();
  if (params?.status) qs.set("status", params.status);
  if (params?.ticker) qs.set("ticker", params.ticker);
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<OrderDiffView[]>(`/api/v1/orders/diffs${suffix}`);
}

export async function approveOrderDiff(diffId: string): Promise<OrderDiffView> {
  return requestJson<OrderDiffView>(
    `/api/v1/orders/diffs/${encodeURIComponent(diffId)}/approve`,
    { method: "POST" },
  );
}

export async function rejectOrderDiff(diffId: string, reason?: string): Promise<OrderDiffView> {
  return requestJson<OrderDiffView>(
    `/api/v1/orders/diffs/${encodeURIComponent(diffId)}/reject`,
    {
      method: "POST",
      body: JSON.stringify({ reason: reason ?? null }),
    },
  );
}

export async function fetchTrades(limit = 100): Promise<TradeRecordView[]> {
  return requestJson<TradeRecordView[]>(`/api/v1/trades?limit=${encodeURIComponent(String(limit))}`);
}

/* ============================================================================
 * Stage 2 — Model Hub
 * ========================================================================== */

export async function fetchModelHubStatus(): Promise<ModelHubStatus> {
  return requestJson<ModelHubStatus>("/api/v1/models/status");
}

export async function fetchModelCatalog(): Promise<ModelCatalogItem[]> {
  return requestJson<ModelCatalogItem[]>("/api/v1/models/catalog");
}

export async function registerLocalModel(
  payload: RegisterLocalModelPayload,
): Promise<RegisteredModelView> {
  return requestJson<RegisteredModelView>("/api/v1/models/register-local", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function startModelDownload(
  payload: StartModelDownloadPayload,
): Promise<DownloadJobView> {
  return requestJson<DownloadJobView>("/api/v1/models/download", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchDownloadJob(jobId: string): Promise<DownloadJobView> {
  return requestJson<DownloadJobView>(
    `/api/v1/models/downloads/${encodeURIComponent(jobId)}`,
  );
}

export async function cancelModelDownload(jobId: string): Promise<DownloadJobView> {
  return requestJson<DownloadJobView>(
    `/api/v1/models/downloads/${encodeURIComponent(jobId)}/cancel`,
    { method: "POST" },
  );
}

export async function loadModel(modelId: string): Promise<ModelHubStatus> {
  return requestJson<ModelHubStatus>(`/api/v1/models/${encodeURIComponent(modelId)}/load`, {
    method: "POST",
  });
}

export async function unloadModel(): Promise<ModelHubStatus> {
  return requestJson<ModelHubStatus>("/api/v1/models/unload", {
    method: "POST",
  });
}

export async function updateCloudConfig(
  payload: CloudConfigUpdatePayload,
): Promise<ModelHubStatus> {
  return requestJson<ModelHubStatus>("/api/v1/models/cloud-config", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function selectOllamaModel(
  model: string,
  ollamaUrl?: string,
): Promise<ModelHubStatus> {
  return requestJson<ModelHubStatus>("/api/v1/models/ollama/select", {
    method: "POST",
    body: JSON.stringify({ model, ollama_url: ollamaUrl ?? null }),
  });
}

/* ============================================================================
 * Stage 2 — AI Copilot
 * ========================================================================== */

export async function sendCopilotChat(payload: CopilotChatRequest): Promise<CopilotChatResponse> {
  return requestJson<CopilotChatResponse>("/api/v1/copilot/chat", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}


export async function fetchCopilotHistory(limit = 100): Promise<CopilotMessageView[]> {
  return requestJson<CopilotMessageView[]>(
    `/api/v1/copilot/history?limit=${encodeURIComponent(String(limit))}`,
  );
}

export async function clearCopilotHistory(): Promise<{ deleted: number }> {
  return requestJson<{ deleted: number }>("/api/v1/copilot/history", {
    method: "DELETE",
  });
}

/* ============================================================================
 * Stage 2 — Native Tauri IPC helpers
 * ========================================================================== */

export async function captureActiveScreen(): Promise<ScreenCaptureResult | null> {
  return tauriInvoke<ScreenCaptureResult>("capture_active_screen");
}

export async function captureScreenRegion(params?: {
  x?: number;
  y?: number;
  width?: number;
  height?: number;
}): Promise<ScreenCaptureResult | null> {
  return tauriInvoke<ScreenCaptureResult>("capture_screen_region", params);
}

export async function pickLocalModelFile(
  title?: string,
  extensions?: string[],
): Promise<string | null> {
  return tauriInvoke<string | null>("pick_local_model_file", {
    title: title ?? null,
    extensions: extensions ?? ["gguf"],
  });
}

/* ============================================================================
 * Stage 3 — ML Diagnostics & Backtest Lab
 * ========================================================================== */

export async function fetchMlRegimes(): Promise<MarketRegimeView[]> {
  return requestJson<MarketRegimeView[]>("/api/v1/ml/regimes");
}

export async function fetchPortfolioDiagnostics(
  windowDays = 60,
): Promise<PortfolioDiagnosticsView> {
  return requestJson<PortfolioDiagnosticsView>(
    `/api/v1/ml/portfolio-diagnostics?window_days=${encodeURIComponent(String(windowDays))}`,
  );
}

export async function fetchTickerDiagnostics(
  ticker: string,
  params?: {
    stop_loss?: string | null;
    entry_price?: string | null;
    side?: "buy" | "sell";
    start_date?: string | null;
    end_date?: string | null;
  },
): Promise<TickerDiagnosticsResponse> {
  const qs = new URLSearchParams();
  if (params?.stop_loss) qs.set("stop_loss", params.stop_loss);
  if (params?.entry_price) qs.set("entry_price", params.entry_price);
  if (params?.side) qs.set("side", params.side);
  if (params?.start_date) qs.set("start_date", params.start_date);
  if (params?.end_date) qs.set("end_date", params.end_date);
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<TickerDiagnosticsResponse>(
    `/api/v1/ml/${encodeURIComponent(ticker)}/diagnostics${suffix}`,
  );
}

export async function fetchBacktestStrategies(): Promise<BacktestStrategyMeta[]> {
  return requestJson<BacktestStrategyMeta[]>("/api/v1/backtest/strategies");
}

export async function runBacktest(payload: BacktestRequest): Promise<BacktestResult> {
  return requestJson<BacktestResult>("/api/v1/backtest/run", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/* ============================================================================
 * Stage 4 — Market Refresh, Active LIMIT Orders, Tape, AI Journal & LoRA Dataset
 * ========================================================================== */

export async function refreshMarketData(tickers?: string[]): Promise<MarketRefreshResponse> {
  return requestJson<MarketRefreshResponse>("/api/v1/market/refresh", {
    method: "POST",
    body: JSON.stringify(tickers ? { tickers } : {}),
  });
}

export async function startMlReindex(payload?: {
  epochs?: number;
  stride?: number;
}): Promise<ReindexStatus> {
  return requestJson<ReindexStatus>("/api/v1/ml/reindex", {
    method: "POST",
    body: JSON.stringify(payload ?? {}),
  });
}

export async function fetchMlReindexStatus(): Promise<ReindexStatus> {
  return requestJson<ReindexStatus>("/api/v1/ml/reindex/status");
}

export async function fetchActiveOrders(): Promise<ActiveOrder[]> {
  return requestJson<ActiveOrder[]>("/api/v1/orders/active");
}

export async function cancelActiveOrder(orderId: string): Promise<ActiveOrder> {
  return requestJson<ActiveOrder>(`/api/v1/orders/${encodeURIComponent(orderId)}/cancel`, {
    method: "POST",
  });
}

export async function cancelAllActiveOrders(): Promise<CancelAllOrdersResponse> {
  return requestJson<CancelAllOrdersResponse>("/api/v1/orders/cancel-all", {
    method: "POST",
  });
}

export async function flattenPosition(ticker: string): Promise<OrderDiffView> {
  return requestJson<OrderDiffView>(`/api/v1/orders/flatten/${encodeURIComponent(ticker)}`, {
    method: "POST",
  });
}

export async function reversePosition(ticker: string): Promise<OrderDiffView> {
  return requestJson<OrderDiffView>(`/api/v1/orders/reverse/${encodeURIComponent(ticker)}`, {
    method: "POST",
  });
}

export async function fetchMarketTape(
  ticker: string,
  limit = 30,
  signal?: AbortSignal,
): Promise<TapePrint[]> {
  return requestJson<TapePrint[]>(
    `/api/v1/market/${encodeURIComponent(ticker)}/tape?limit=${encodeURIComponent(String(limit))}`,
    signal ? { signal } : undefined,
  );
}

export async function fetchJournal(limit = 100): Promise<JournalTradeView[]> {
  return requestJson<JournalTradeView[]>(`/api/v1/journal?limit=${encodeURIComponent(String(limit))}`);
}

export async function upsertJournalEntry(
  tradeId: number,
  payload: JournalEntryUpsertPayload,
): Promise<JournalTradeView> {
  return requestJson<JournalTradeView>(`/api/v1/journal/${encodeURIComponent(String(tradeId))}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export async function generateJournalAiReview(tradeId: number): Promise<JournalAiReviewResponse> {
  return requestJson<JournalAiReviewResponse>(
    `/api/v1/journal/${encodeURIComponent(String(tradeId))}/ai-review`,
    { method: "POST" },
  );
}

export async function submitCopilotFeedback(
  messageId: string,
  payload: CopilotFeedbackPayload,
): Promise<CopilotFeedbackView> {
  return requestJson<CopilotFeedbackView>(
    `/api/v1/copilot/messages/${encodeURIComponent(messageId)}/feedback`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export async function fetchDatasetStats(): Promise<DatasetStats> {
  return requestJson<DatasetStats>("/api/v1/dataset/stats");
}

export async function fetchDatasetPreview(limit = 10): Promise<DatasetPreviewResponse> {
  return requestJson<DatasetPreviewResponse>(
    `/api/v1/dataset/preview?limit=${encodeURIComponent(String(limit))}`,
  );
}

export async function exportDatasetJsonl(): Promise<DatasetExportResponse> {
  return requestJson<DatasetExportResponse>("/api/v1/dataset/export", {
    method: "POST",
  });
}

/* ============================================================================
 * Stage 5 — Intraday MOEX/FORTS, Overlays, Microstructure & Session Guard
 * ========================================================================== */

export async function fetchIntradayScanner(
  assetClass: "all" | "stock" | "futures" = "all",
): Promise<IntradayScannerRow[]> {
  return requestJson<IntradayScannerRow[]>(
    `/api/v1/intraday/scanner?asset_class=${encodeURIComponent(assetClass)}`,
  );
}

export async function fetchIntradayOverlays(
  ticker: string,
  timeframe: Timeframe = "5m",
): Promise<IntradayOverlaysResponse> {
  return requestJson<IntradayOverlaysResponse>(
    `/api/v1/intraday/${encodeURIComponent(ticker)}/overlays?timeframe=${encodeURIComponent(timeframe)}`,
  );
}

export async function fetchMicrostructure(ticker: string): Promise<MicrostructureSnapshot> {
  return requestJson<MicrostructureSnapshot>(
    `/api/v1/intraday/${encodeURIComponent(ticker)}/microstructure`,
  );
}

export async function fetchSessionStatus(): Promise<SessionGuardStatus> {
  return requestJson<SessionGuardStatus>("/api/v1/intraday/session-status");
}

export async function resetAntiTiltCooldown(reason: string): Promise<CooldownResetResponse> {
  return requestJson<CooldownResetResponse>("/api/v1/risk/cooldown/reset", {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

/* ============================================================================
 * Stage 6 — Cursor Zone AI, Market Simulator & Account X-Ray / Meta-ML
 * ========================================================================== */

export async function fetchFeedStatus(): Promise<FeedStatusResponse> {
  return requestJson<FeedStatusResponse>("/api/v1/market/feed-status");
}

export async function toggleMarketSimulator(enabled: boolean): Promise<FeedStatusResponse> {
  return requestJson<FeedStatusResponse>("/api/v1/market/simulator", {
    method: "POST",
    body: JSON.stringify({ enabled }),
  });
}

export async function analyzeChartZone(
  ticker: string,
  payload: ZoneAnalysisRequest,
): Promise<ZoneAnalysisResponse> {
  return requestJson<ZoneAnalysisResponse>(
    `/api/v1/market/${encodeURIComponent(ticker)}/analyze-zone`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export async function fetchXraySummary(): Promise<XraySummaryResponse> {
  return requestJson<XraySummaryResponse>("/api/v1/xray/summary");
}

export async function importXrayDemo(count = 180): Promise<XraySummaryResponse> {
  return requestJson<XraySummaryResponse>("/api/v1/xray/import/demo", {
    method: "POST",
    body: JSON.stringify({ count }),
  });
}

export async function importXrayPaper(): Promise<XraySummaryResponse> {
  return requestJson<XraySummaryResponse>("/api/v1/xray/import/paper", {
    method: "POST",
  });
}

export async function importXrayTinvest(days = 180): Promise<XraySummaryResponse> {
  return requestJson<XraySummaryResponse>("/api/v1/xray/import/tinvest", {
    method: "POST",
    body: JSON.stringify({ days }),
  });
}

export async function trainXrayMetaModel(): Promise<XraySummaryResponse> {
  return requestJson<XraySummaryResponse>("/api/v1/xray/train", {
    method: "POST",
  });
}

export async function clearXrayTrades(): Promise<XraySummaryResponse> {
  return requestJson<XraySummaryResponse>("/api/v1/xray/trades", {
    method: "DELETE",
  });
}

/* ============================================================================
 * Stage 7 — News Radar & Black-Box Recorder
 * ========================================================================== */

export async function fetchNews(
  params?: {
    ticker?: string | null;
    shock_level?: string | null;
    category?: string | null;
    hours?: number | null;
    limit?: number;
  },
  signal?: AbortSignal,
): Promise<NewsListResponse> {
  const qs = new URLSearchParams();
  if (params?.ticker) qs.set("ticker", params.ticker);
  if (params?.shock_level) qs.set("shock_level", params.shock_level);
  if (params?.category) qs.set("category", params.category);
  if (params?.hours != null) qs.set("hours", String(params.hours));
  if (params?.limit != null) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<NewsListResponse>(`/api/v1/news${suffix}`, { signal });
}

export async function fetchNewsChartMarkers(
  ticker: string,
  params?: { from_ts?: string | null; to_ts?: string | null; limit?: number },
): Promise<NewsChartMarkersResponse> {
  const qs = new URLSearchParams();
  if (params?.from_ts) qs.set("from_ts", params.from_ts);
  if (params?.to_ts) qs.set("to_ts", params.to_ts);
  if (params?.limit != null) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<NewsChartMarkersResponse>(
    `/api/v1/news/chart-markers/${encodeURIComponent(ticker)}${suffix}`,
  );
}

export async function refreshNewsNow(): Promise<NewsRefreshResponse> {
  return requestJson<NewsRefreshResponse>("/api/v1/news/refresh", {
    method: "POST",
  });
}

export async function seedDemoNews(): Promise<NewsSeedDemoResponse> {
  return requestJson<NewsSeedDemoResponse>("/api/v1/news/seed-demo", {
    method: "POST",
  });
}

export async function fetchNewsSources(): Promise<NewsSourcesResponse> {
  return requestJson<NewsSourcesResponse>("/api/v1/news/sources");
}

export async function addNewsSource(payload: AddNewsSourcePayload): Promise<NewsSourceView> {
  return requestJson<NewsSourceView>("/api/v1/news/sources", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function toggleNewsSource(
  sourceId: string,
  enabled: boolean,
): Promise<NewsSourceView> {
  return requestJson<NewsSourceView>(
    `/api/v1/news/sources/${encodeURIComponent(sourceId)}`,
    {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    },
  );
}

export async function deleteNewsSource(sourceId: string): Promise<{ deleted: boolean; id: string }> {
  return requestJson<{ deleted: boolean; id: string }>(
    `/api/v1/news/sources/${encodeURIComponent(sourceId)}`,
    {
      method: "DELETE",
    },
  );
}

export async function fetchRecorderStatus(): Promise<RecorderStatusResponse> {
  return requestJson<RecorderStatusResponse>("/api/v1/recorder/status");
}

export async function toggleRecorder(enabled: boolean): Promise<RecorderStatusResponse> {
  return requestJson<RecorderStatusResponse>("/api/v1/recorder/toggle", {
    method: "POST",
    body: JSON.stringify({ enabled }),
  });
}

export async function runRecorderLabelNow(): Promise<RecorderLabelNowResponse> {
  return requestJson<RecorderLabelNowResponse>("/api/v1/recorder/label-now", {
    method: "POST",
  });
}

// ============================================================================
// Stage 8: Modules, Profiles, Storage, Workspaces, QUIK, Bonds, Conditional, SDK
// ============================================================================

export async function fetchModulesStatus(signal?: AbortSignal): Promise<ModulesStatusResponse> {
  return requestJson<ModulesStatusResponse>("/api/v1/modules/status", { signal });
}

export async function toggleModule(
  moduleId: string,
  enabled?: boolean,
): Promise<ModulesStatusResponse> {
  return requestJson<ModulesStatusResponse>(
    `/api/v1/modules/${encodeURIComponent(moduleId)}/toggle`,
    {
      method: "POST",
      body: enabled === undefined ? undefined : JSON.stringify({ enabled }),
    },
  );
}

export async function applyModuleProfile(profileId: string): Promise<ModulesStatusResponse> {
  return requestJson<ModulesStatusResponse>(
    `/api/v1/modules/profile/${encodeURIComponent(profileId)}`,
    { method: "POST" },
  );
}

export async function applyModulePreset(presetId: string): Promise<ModulesStatusResponse> {
  return requestJson<ModulesStatusResponse>(
    `/api/v1/modules/preset/${encodeURIComponent(presetId)}`,
    { method: "POST" },
  );
}

// ============================================================================
// Stage 15A: Isolated Bar Replay Simulator
// ============================================================================

export async function createReplaySession(
  payload: ReplayCreatePayload,
): Promise<ReplaySessionState> {
  return requestJson<ReplaySessionState>("/api/v1/replay/sessions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchReplaySession(sessionId: string): Promise<ReplaySessionState> {
  return requestJson<ReplaySessionState>(
    `/api/v1/replay/sessions/${encodeURIComponent(sessionId)}`,
  );
}

export async function stepReplaySession(
  sessionId: string,
  steps = 1,
): Promise<ReplaySessionState> {
  return requestJson<ReplaySessionState>(
    `/api/v1/replay/sessions/${encodeURIComponent(sessionId)}/step`,
    {
      method: "POST",
      body: JSON.stringify({ steps }),
    },
  );
}

export async function placeReplayOrder(
  sessionId: string,
  payload: ReplayOrderPayload,
): Promise<ReplayOrderResponse> {
  return requestJson<ReplayOrderResponse>(
    `/api/v1/replay/sessions/${encodeURIComponent(sessionId)}/orders`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export async function flattenReplaySession(sessionId: string): Promise<ReplaySessionState> {
  return requestJson<ReplaySessionState>(
    `/api/v1/replay/sessions/${encodeURIComponent(sessionId)}/flatten`,
    { method: "POST" },
  );
}

export async function finishReplaySession(sessionId: string): Promise<ReplayFinishReport> {
  return requestJson<ReplayFinishReport>(
    `/api/v1/replay/sessions/${encodeURIComponent(sessionId)}/finish`,
    { method: "POST" },
  );
}

export async function deleteReplaySession(
  sessionId: string,
): Promise<{ deleted: boolean; session_id: string }> {
  return requestJson<{ deleted: boolean; session_id: string }>(
    `/api/v1/replay/sessions/${encodeURIComponent(sessionId)}`,
    { method: "DELETE" },
  );
}

export async function fetchStorageUsage(signal?: AbortSignal): Promise<StorageUsageResponse> {
  return requestJson<StorageUsageResponse>("/api/v1/storage/usage", { signal });
}

export async function purgeModuleStorage(moduleId: string): Promise<StoragePurgeResponse> {
  return requestJson<StoragePurgeResponse>(
    `/api/v1/storage/${encodeURIComponent(moduleId)}/purge`,
    { method: "POST" },
  );
}

export async function updateModuleRetention(
  moduleId: string,
  retentionDays: number,
): Promise<RetentionUpdateResponse> {
  return requestJson<RetentionUpdateResponse>(
    `/api/v1/storage/${encodeURIComponent(moduleId)}/retention`,
    {
      method: "PUT",
      body: JSON.stringify({ retention_days: retentionDays }),
    },
  );
}

export async function fetchWorkspaces(): Promise<WorkspacesListResponse> {
  return requestJson<WorkspacesListResponse>("/api/v1/workspaces");
}

export async function createWorkspace(
  payload: CreateWorkspacePayload,
): Promise<UserWorkspace> {
  return requestJson<UserWorkspace>("/api/v1/workspaces", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateWorkspace(
  workspaceId: string,
  payload: UpdateWorkspacePayload,
): Promise<UserWorkspace> {
  return requestJson<UserWorkspace>(
    `/api/v1/workspaces/${encodeURIComponent(workspaceId)}`,
    {
      method: "PUT",
      body: JSON.stringify(payload),
    },
  );
}

export async function deleteWorkspace(
  workspaceId: string,
): Promise<{ deleted: boolean; id: string; workspaces: UserWorkspace[] }> {
  return requestJson<{ deleted: boolean; id: string; workspaces: UserWorkspace[] }>(
    `/api/v1/workspaces/${encodeURIComponent(workspaceId)}`,
    { method: "DELETE" },
  );
}

export async function fetchQuikScreener(
  params?: {
    asset_class?: string;
    preset?: string;
    sort_by?: string;
    sort_dir?: "asc" | "desc";
    search?: string;
    min_turnover_rub?: string;
    /** Server-side formula filter (mutually exclusive with `filter_preset_id`). */
    filter_expr?: string;
    /** Saved screener filter preset id (mutually exclusive with `filter_expr`). */
    filter_preset_id?: string;
    limit?: number;
    offset?: number;
  },
  signal?: AbortSignal,
): Promise<ScreenerResponse> {
  const qs = new URLSearchParams();
  if (params?.asset_class) qs.set("asset_class", params.asset_class);
  if (params?.preset) qs.set("preset", params.preset);
  if (params?.sort_by) qs.set("sort_by", params.sort_by);
  if (params?.sort_dir) qs.set("sort_dir", params.sort_dir);
  if (params?.search) qs.set("search", params.search);
  if (params?.min_turnover_rub) qs.set("min_turnover_rub", params.min_turnover_rub);
  // Backend rejects both parameters together, so only one is ever serialized.
  if (params?.filter_preset_id) {
    qs.set("filter_preset_id", params.filter_preset_id);
  } else if (params?.filter_expr) {
    qs.set("filter_expr", params.filter_expr);
  }
  if (params?.limit !== undefined) qs.set("limit", String(params.limit));
  if (params?.offset !== undefined) qs.set("offset", String(params.offset));
  const query = qs.toString();
  return requestJson<ScreenerResponse>(
    `/api/v1/quik/screener${query ? `?${query}` : ""}`,
    signal ? { signal } : undefined,
  );
}

// ============================================================================
// Stage 9: Fast Bootstrap & Full MOEX Search
// ============================================================================

export async function fetchBootstrap(): Promise<BootstrapResponse> {
  return requestJson<BootstrapResponse>("/api/v1/bootstrap");
}

export async function searchMarketInstruments(
  q: string,
  assetClass: "all" | "stock" | "futures" | "bond" = "all",
  limit = 30,
): Promise<MarketSearchResponse> {
  const qs = new URLSearchParams();
  if (q.trim()) qs.set("q", q.trim());
  if (assetClass && assetClass !== "all") qs.set("asset_class", assetClass);
  qs.set("limit", String(limit));
  return requestJson<MarketSearchResponse>(`/api/v1/market/search?${qs.toString()}`);
}

export async function fetchBonds(
  params?: {
    bond_type?: string;
    min_ytm?: string;
    max_years?: string;
    search?: string;
    sort_by?: string;
    sort_dir?: "asc" | "desc";
  },
  signal?: AbortSignal,
): Promise<BondsListResponse> {
  const qs = new URLSearchParams();
  if (params?.bond_type) qs.set("bond_type", params.bond_type);
  if (params?.min_ytm) qs.set("min_ytm", params.min_ytm);
  if (params?.max_years) qs.set("max_years", params.max_years);
  if (params?.search) qs.set("search", params.search);
  if (params?.sort_by) qs.set("sort_by", params.sort_by);
  if (params?.sort_dir) qs.set("sort_dir", params.sort_dir);
  const query = qs.toString();
  return requestJson<BondsListResponse>(
    `/api/v1/bonds${query ? `?${query}` : ""}`,
    signal ? { signal } : undefined,
  );
}

export async function refreshBonds(): Promise<BondsListResponse> {
  return requestJson<BondsListResponse>("/api/v1/bonds/refresh", { method: "POST" });
}

export async function calculateBondPurchase(
  payload: {
    secid: string;
    lots: number;
    commission_pct?: string | null;
    price_pct?: string | null;
  },
  signal?: AbortSignal,
): Promise<BondPurchaseCalc> {
  return requestJson<BondPurchaseCalc>("/api/v1/bonds/calculate", {
    method: "POST",
    body: JSON.stringify(payload),
    ...(signal ? { signal } : {}),
  });
}

export async function fetchBondsGCurve(
  refresh = false,
  signal?: AbortSignal,
): Promise<import("../types/market").GCurveResponse> {
  const qs = refresh ? "?refresh=true" : "";
  return requestJson<import("../types/market").GCurveResponse>(
    `/api/v1/bonds/gcurve${qs}`,
    signal ? { signal } : undefined,
  );
}

export async function fetchUnifiedJournalTrades(
  params?: { source?: string; ticker?: string; tag?: string; limit?: number },
  signal?: AbortSignal,
): Promise<import("../types/api").UnifiedJournalResponse> {
  const sp = new URLSearchParams();
  if (params?.source && params.source !== "ALL") sp.set("source", params.source);
  if (params?.ticker) sp.set("ticker", params.ticker);
  if (params?.tag) sp.set("tag", params.tag);
  if (params?.limit) sp.set("limit", String(params.limit));
  const qs = sp.toString();
  return requestJson<import("../types/api").UnifiedJournalResponse>(
    `/api/v1/journal/trades${qs ? `?${qs}` : ""}`,
    signal ? { signal } : undefined,
  );
}

export async function patchUnifiedJournalNote(
  tradeId: number,
  payload: { tags?: string[]; note?: string },
): Promise<import("../types/api").UnifiedJournalTrade> {
  return requestJson<import("../types/api").UnifiedJournalTrade>(
    `/api/v1/journal/trades/${tradeId}/note`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    },
  );
}

export function getUnifiedJournalExportUrl(params?: {
  source?: string;
  ticker?: string;
  tag?: string;
}): string {
  const sp = new URLSearchParams();
  if (params?.source && params.source !== "ALL") sp.set("source", params.source);
  if (params?.ticker) sp.set("ticker", params.ticker);
  if (params?.tag) sp.set("tag", params.tag);
  const qs = sp.toString();
  const base = cachedApiBase ?? "";
  return `${base}/api/v1/journal/export.csv${qs ? `?${qs}` : ""}`;
}

export async function domClickOrder(
  payload: {
    ticker: string;
    side: "buy" | "sell";
    price: string;
    sizing_mode: "fixed" | "one_r";
    lots: number;
    auto_bracket: boolean;
    bracket_mode: "pct" | "atr";
    sl_value?: string | null;
    tp_value?: string | null;
    one_click: boolean;
    armed: boolean;
  },
  signal?: AbortSignal,
): Promise<import("../types/api").DomClickResponse> {
  return requestJson<import("../types/api").DomClickResponse>("/api/v1/orders/dom-click", {
    method: "POST",
    body: JSON.stringify(payload),
    ...(signal ? { signal } : {}),
  });
}

export async function domPreviewBracket(
  payload: {
    ticker: string;
    side: "buy" | "sell";
    price: string;
    sizing_mode: "fixed" | "one_r";
    lots: number;
    bracket_mode: "pct" | "atr";
    sl_value?: string | null;
    tp_value?: string | null;
  },
  signal?: AbortSignal,
): Promise<import("../types/api").DomBracketPreview> {
  return requestJson<import("../types/api").DomBracketPreview>(
    "/api/v1/orders/dom-preview-bracket",
    {
      method: "POST",
      body: JSON.stringify(payload),
      ...(signal ? { signal } : {}),
    },
  );
}

export async function fetchConditionalOrders(
  params?: {
    status?: string;
    ticker?: string;
  },
  signal?: AbortSignal,
): Promise<ConditionalOrdersListResponse> {
  const qs = new URLSearchParams();
  if (params?.status) qs.set("status", params.status);
  if (params?.ticker) qs.set("ticker", params.ticker);
  const query = qs.toString();
  return requestJson<ConditionalOrdersListResponse>(
    `/api/v1/orders/conditional${query ? `?${query}` : ""}`,
    { signal },
  );
}

export async function createConditionalOrderDraft(
  payload: ConditionalOrderDraftPayload,
): Promise<ConditionalOrderMutationResponse> {
  return requestJson<ConditionalOrderMutationResponse>("/api/v1/orders/conditional/draft", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function approveConditionalOrder(
  orderId: string,
): Promise<ConditionalOrderMutationResponse> {
  return requestJson<ConditionalOrderMutationResponse>(
    `/api/v1/orders/conditional/${encodeURIComponent(orderId)}/approve`,
    { method: "POST" },
  );
}

export async function cancelConditionalOrder(
  orderId: string,
): Promise<ConditionalOrderMutationResponse> {
  return requestJson<ConditionalOrderMutationResponse>(
    `/api/v1/orders/conditional/${encodeURIComponent(orderId)}/cancel`,
    { method: "POST" },
  );
}

export async function cancelAllConditionalOrders(): Promise<{ cancelled_count: number }> {
  return requestJson<{ cancelled_count: number }>("/api/v1/orders/conditional/cancel-all", {
    method: "POST",
  });
}

export async function fetchPlugins(signal?: AbortSignal): Promise<PluginsListResponse> {
  return requestJson<PluginsListResponse>("/api/v1/plugins", { signal });
}

export async function togglePlugin(
  pluginId: string,
  enabled?: boolean,
): Promise<PluginSummary> {
  return requestJson<PluginSummary>(
    `/api/v1/plugins/${encodeURIComponent(pluginId)}/toggle`,
    {
      method: "POST",
      body: enabled === undefined ? undefined : JSON.stringify({ enabled }),
    },
  );
}

export async function runPlugin(pluginId: string, ticker = "SBER"): Promise<PluginRunResult> {
  return requestJson<PluginRunResult>(
    `/api/v1/plugins/${encodeURIComponent(pluginId)}/run?ticker=${encodeURIComponent(ticker)}`,
    { method: "POST" },
  );
}

export async function fetchPluginSource(
  pluginId: string,
  signal?: AbortSignal,
): Promise<PluginSourceResponse> {
  return requestJson<PluginSourceResponse>(
    `/api/v1/plugins/${encodeURIComponent(pluginId)}/source`,
    { signal },
  );
}

export async function updatePluginSource(
  pluginId: string,
  source: string,
): Promise<PluginSourceUpdateResponse> {
  return requestJson<PluginSourceUpdateResponse>(
    `/api/v1/plugins/${encodeURIComponent(pluginId)}/source`,
    {
      method: "PUT",
      body: JSON.stringify({ source }),
    },
  );
}

export async function createPlugin(
  id: string,
  source: string,
): Promise<PluginSourceUpdateResponse> {
  return requestJson<PluginSourceUpdateResponse>("/api/v1/plugins/create", {
    method: "POST",
    body: JSON.stringify({ id, source }),
  });
}

export async function fetchPluginOverlays(ticker: string): Promise<PluginOverlaysResponse> {
  return requestJson<PluginOverlaysResponse>(
    `/api/v1/plugins/overlays/${encodeURIComponent(ticker)}`,
  );
}

// ---------------------------------------------------------------------------
// Stage 10: trading bots tournament, replay, and QUIK CSV export
// ---------------------------------------------------------------------------

export async function fetchBotsTournament(signal?: AbortSignal): Promise<BotTournamentResponse> {
  return requestJson<BotTournamentResponse>("/api/v1/bots/tournament", { signal });
}

export async function runBotsReplay(payload: BotReplayRequest): Promise<BotReplayResponse> {
  return requestJson<BotReplayResponse>("/api/v1/bots/replay", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function setBotMode(
  botId: string,
  mode: BotMode,
  options?: { reason?: string; daily_stop_limit_rub?: string },
): Promise<BotTournamentBot> {
  return requestJson<BotTournamentBot>(`/api/v1/bots/${encodeURIComponent(botId)}/mode`, {
    method: "POST",
    body: JSON.stringify({ mode, ...(options ?? {}) }),
  });
}

export async function fetchBotTrades(
  botId: string,
  params?: { limit?: number; gated?: boolean },
): Promise<BotTradesResponse> {
  const qs = new URLSearchParams();
  if (params?.limit !== undefined) {
    qs.set("limit", String(params.limit));
  }
  if (params?.gated !== undefined) {
    qs.set("gated", String(params.gated));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<BotTradesResponse>(
    `/api/v1/bots/${encodeURIComponent(botId)}/trades${suffix}`,
  );
}

export async function fetchBotsAnalytics(signal?: AbortSignal): Promise<BotAnalyticsResponse> {
  return requestJson<BotAnalyticsResponse>("/api/v1/bots/analytics", { signal });
}

// ---------------------------------------------------------------------------
// Stage 11: mass Walk-Forward strategy search, candidates, Drift Guard
// ---------------------------------------------------------------------------

export async function runBotsSearch(payload: BotSearchRequest): Promise<BotSearchResponse> {
  return requestJson<BotSearchResponse>("/api/v1/bots/search", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function runBotsPortfolioSearch(
  payload: BotSearchRequest,
): Promise<import("../types/api").PortfolioSearchReport> {
  return requestJson<import("../types/api").PortfolioSearchReport>(
    "/api/v1/bots/search/portfolio",
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export async function fetchBotSignals(params?: {
  ticker?: string;
  bot_id?: string;
  limit?: number;
}): Promise<import("../types/api").BotLiveSignalsResponse> {
  const qs = new URLSearchParams();
  if (params?.ticker) {
    qs.set("ticker", params.ticker);
  }
  if (params?.bot_id) {
    qs.set("bot_id", params.bot_id);
  }
  if (params?.limit !== undefined) {
    qs.set("limit", String(params.limit));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<import("../types/api").BotLiveSignalsResponse>(
    `/api/v1/bots/signals${suffix}`,
  );
}

export async function fetchBotsSearchRun(runId: string): Promise<BotSearchRunResponse> {
  return requestJson<BotSearchRunResponse>(
    `/api/v1/bots/search/${encodeURIComponent(runId)}`,
  );
}

export async function fetchLatestBotsSearch(signal?: AbortSignal): Promise<BotSearchRunResponse> {
  return requestJson<BotSearchRunResponse>("/api/v1/bots/search/latest", { signal });
}

export async function adoptBotCandidate(
  candidateId: string,
  reason?: string,
): Promise<BotCandidateAdoptResponse> {
  return requestJson<BotCandidateAdoptResponse>(
    `/api/v1/bots/candidates/${encodeURIComponent(candidateId)}/adopt`,
    {
      method: "POST",
      body: JSON.stringify(reason ? { reason } : {}),
    },
  );
}

export async function fetchBotsDrift(
  params?: { bot_id?: string; limit?: number },
): Promise<BotDriftEventsResponse> {
  const qs = new URLSearchParams();
  if (params?.bot_id) {
    qs.set("bot_id", params.bot_id);
  }
  if (params?.limit !== undefined) {
    qs.set("limit", String(params.limit));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<BotDriftEventsResponse>(`/api/v1/bots/drift${suffix}`);
}

export interface ScreenerCsvExportParams {
  asset_class?: string;
  preset?: string;
  sort_by?: string;
  sort_dir?: string;
  search?: string | null;
  min_turnover_rub?: string | null;
}

export function buildScreenerCsvExportPath(params?: ScreenerCsvExportParams): string {
  const qs = new URLSearchParams();
  if (params?.asset_class) {
    qs.set("asset_class", params.asset_class);
  }
  if (params?.preset) {
    qs.set("preset", params.preset);
  }
  if (params?.sort_by) {
    qs.set("sort_by", params.sort_by);
  }
  if (params?.sort_dir) {
    qs.set("sort_dir", params.sort_dir);
  }
  if (params?.search) {
    qs.set("search", params.search);
  }
  if (params?.min_turnover_rub) {
    qs.set("min_turnover_rub", params.min_turnover_rub);
  }
  const suffix = qs.toString();
  return `/api/v1/quik/screener/export.csv${suffix ? `?${suffix}` : ""}`;
}

export async function downloadScreenerCsv(
  params?: ScreenerCsvExportParams,
  signal?: AbortSignal,
): Promise<string> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers();
  if (token) {
    headers.set("X-Session-Token", token);
  }
  const response = await fetch(`${base}${buildScreenerCsvExportPath(params)}`, { headers, signal });
  if (!response.ok) {
    throw new ApiError(response.status, `Не удалось экспортировать CSV (${response.status})`);
  }
  const blob = await response.blob();
  const stamp = new Date().toISOString().slice(0, 19).replace(/[-:T]/g, "");
  const filename = `quik_screener_${stamp}.csv`;
  if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }
  return filename;
}

/* ============================================================================
 * Stage 13A — Risk-First Sizing & Alerts API
 * ========================================================================== */

export async function previewRiskSize(
  payload: RiskSizeRequest,
  signal?: AbortSignal,
): Promise<RiskSizeResponse> {
  return requestJson<RiskSizeResponse>("/api/v1/orders/risk-size", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export async function fetchAlerts(params?: {
  ticker?: string;
  status?: string;
}): Promise<AlertView[]> {
  const qs = new URLSearchParams();
  if (params?.ticker) {
    qs.set("ticker", params.ticker);
  }
  if (params?.status) {
    qs.set("status", params.status);
  }
  const suffix = qs.toString();
  return requestJson<AlertView[]>(`/api/v1/alerts${suffix ? `?${suffix}` : ""}`);
}

export async function createAlert(payload: AlertCreatePayload): Promise<AlertView> {
  return requestJson<AlertView>("/api/v1/alerts", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateAlert(
  alertId: string,
  payload: AlertUpdatePayload,
): Promise<AlertView> {
  return requestJson<AlertView>(`/api/v1/alerts/${encodeURIComponent(alertId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deleteAlert(alertId: string): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(`/api/v1/alerts/${encodeURIComponent(alertId)}`, {
    method: "DELETE",
  });
}

export async function fetchAlertEvents(params?: {
  ticker?: string;
  limit?: number;
}): Promise<AlertEventView[]> {
  const qs = new URLSearchParams();
  if (params?.ticker) {
    qs.set("ticker", params.ticker);
  }
  if (typeof params?.limit === "number") {
    qs.set("limit", String(params.limit));
  }
  const suffix = qs.toString();
  return requestJson<AlertEventView[]>(`/api/v1/alerts/events${suffix ? `?${suffix}` : ""}`);
}

/* ============================================================================
 * Stage 13B — DOM Price Drag & Audit Export API
 * ========================================================================== */

export async function moveActiveOrderPrice(
  orderId: string,
  newPrice: string,
): Promise<ActiveOrder> {
  return requestJson<ActiveOrder>(`/api/v1/orders/${encodeURIComponent(orderId)}/price`, {
    method: "PATCH",
    body: JSON.stringify({ new_price: newPrice }),
  });
}

export async function moveConditionalOrderPrice(
  orderId: string,
  triggerPrice: string,
): Promise<{ order: ConditionalOrderView }> {
  return requestJson<{ order: ConditionalOrderView }>(
    `/api/v1/conditional-orders/${encodeURIComponent(orderId)}/price`,
    {
      method: "PATCH",
      body: JSON.stringify({ trigger_price: triggerPrice }),
    },
  );
}

export async function fetchRiskAudit(
  params?: {
    event_type?: string;
    limit?: number;
  },
  signal?: AbortSignal,
): Promise<RiskAuditResponse> {
  const qs = new URLSearchParams();
  if (params?.event_type) {
    qs.set("event_type", params.event_type);
  }
  if (typeof params?.limit === "number") {
    qs.set("limit", String(params.limit));
  }
  const suffix = qs.toString();
  return requestJson<RiskAuditResponse>(`/api/v1/risk/audit${suffix ? `?${suffix}` : ""}`, {
    signal,
  });
}

export async function downloadAuditExport(
  kind: "trades" | "orders" | "risk_audit",
  format: "csv" | "json",
): Promise<string> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers();
  if (token) {
    headers.set("X-Session-Token", token);
  }
  const qs = new URLSearchParams({ kind, format });
  const response = await fetch(`${base}/api/v1/audit/export?${qs.toString()}`, { headers });
  if (!response.ok) {
    throw new ApiError(response.status, `Не удалось экспортировать журнал (${response.status})`);
  }
  const blob = await response.blob();
  const stamp = new Date().toISOString().slice(0, 19).replace(/[-:T]/g, "");
  const filename = `audit_${kind}_${stamp}.${format}`;
  if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }
  return filename;
}

// ---------------------------------------------------------------- Stage 16C Autopilot

import type {
  AutopilotBasisRadarResponse,
  AutopilotBot,
  AutopilotStatus,
  CreateAutopilotBotPayload,
  DeploySandboxFortsPresetResponse,
  UpdateAutopilotBotPayload,
  UpdateAutopilotPortfolioRiskPayload,
} from "../types/api";

export async function fetchAutopilotStatus(signal?: AbortSignal): Promise<AutopilotStatus> {
  return requestJson<AutopilotStatus>(
    "/api/v1/autopilot/status",
    signal ? { signal } : undefined,
  );
}

export async function pauseAutopilot(reason?: string): Promise<AutopilotStatus> {
  return requestJson<AutopilotStatus>("/api/v1/autopilot/pause", {
    method: "POST",
    body: JSON.stringify({ reason: reason ?? null }),
  });
}

export async function resumeAutopilot(reason?: string): Promise<AutopilotStatus> {
  return requestJson<AutopilotStatus>("/api/v1/autopilot/resume", {
    method: "POST",
    body: JSON.stringify({ reason: reason ?? null }),
  });
}

export async function createAutopilotBot(
  payload: CreateAutopilotBotPayload,
): Promise<AutopilotBot> {
  return requestJson<AutopilotBot>("/api/v1/autopilot/bots", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateAutopilotBot(
  botId: string,
  payload: UpdateAutopilotBotPayload,
): Promise<AutopilotBot> {
  return requestJson<AutopilotBot>(
    `/api/v1/autopilot/bots/${encodeURIComponent(botId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    },
  );
}

export async function deleteAutopilotBot(
  botId: string,
): Promise<{ deleted: boolean; bot_id: string }> {
  return requestJson<{ deleted: boolean; bot_id: string }>(
    `/api/v1/autopilot/bots/${encodeURIComponent(botId)}`,
    { method: "DELETE" },
  );
}

export async function deploySandboxFortsPreset(): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>("/api/v1/bots/presets/sandbox-forts", {
    method: "POST",
  });
}

export async function deploySandboxNeoIntradayPreset(): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>(
    "/api/v1/bots/presets/sandbox-neo-intraday",
    {
      method: "POST",
    },
  );
}

export async function deploySandboxBondsPreset(): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>("/api/v1/bots/presets/sandbox-bonds", {
    method: "POST",
  });
}

export async function updateAutopilotPortfolioRisk(
  payload: UpdateAutopilotPortfolioRiskPayload,
): Promise<AutopilotStatus> {
  return requestJson<AutopilotStatus>("/api/v1/autopilot/portfolio-risk", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function deploySandboxEquitiesPreset(): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>("/api/v1/bots/presets/sandbox-equities", {
    method: "POST",
  });
}

export async function deploySandboxPairsPreset(): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>("/api/v1/bots/presets/sandbox-pairs", {
    method: "POST",
  });
}

export async function deploySandboxCommoditiesPreset(): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>(
    "/api/v1/bots/presets/sandbox-commodities",
    {
      method: "POST",
    },
  );
}

export async function deploySandboxPortableAlphaPreset(): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>(
    "/api/v1/bots/presets/sandbox-portable-alpha",
    {
      method: "POST",
    },
  );
}

export async function deploySandboxGlobalMacroPreset(): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>(
    "/api/v1/bots/presets/sandbox-global-macro",
    {
      method: "POST",
    },
  );
}

export async function deploySandboxTacticalNearTermPreset(
  signal?: AbortSignal,
): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>(
    "/api/v1/bots/presets/sandbox-tactical-near-term",
    {
      method: "POST",
      signal,
    },
  );
}

export async function deploySandboxStructuralAlphaPreset(
  signal?: AbortSignal,
): Promise<DeploySandboxFortsPresetResponse> {
  return requestJson<DeploySandboxFortsPresetResponse>(
    "/api/v1/bots/presets/sandbox-structural-alpha",
    {
      method: "POST",
      signal,
    },
  );
}

export async function fetchBasisRadar(
  limit = 12,
  signal?: AbortSignal,
): Promise<AutopilotBasisRadarResponse> {
  return requestJson<AutopilotBasisRadarResponse>(
    `/api/v1/autopilot/basis-radar?limit=${encodeURIComponent(String(limit))}`,
    signal ? { signal } : undefined,
  );
}

// ------------------------------------------------------------------ Stage 18B Options Ecosystem

import type {
  OptionChainResponse,
  OptionIvRadarResponse,
  OptionLeg,
  OptionPresetId,
  OptionPresetResponse,
  OptionPricingModel,
  OptionStrategyAnalysis,
  OptionStrategyRiskPreview,
  OptionUnderlyingLeg,
  OptionUnderlyingsResponse,
} from "../types/options";

export async function fetchOptionUnderlyings(): Promise<OptionUnderlyingsResponse> {
  return requestJson<OptionUnderlyingsResponse>("/api/v1/options/underlyings");
}

export async function fetchOptionChain(
  underlying: string,
  expiry?: string | null,
  signal?: AbortSignal,
): Promise<OptionChainResponse> {
  const params = new URLSearchParams({ underlying });
  if (expiry) params.set("expiry", expiry);
  return requestJson<OptionChainResponse>(
    `/api/v1/options/chain?${params.toString()}`,
    signal ? { signal } : undefined,
  );
}

export async function fetchOptionPreset(
  underlying: string,
  preset: OptionPresetId,
  expiry?: string | null,
  signal?: AbortSignal,
): Promise<OptionPresetResponse> {
  const params = new URLSearchParams({ underlying, preset });
  if (expiry) params.set("expiry", expiry);
  return requestJson<OptionPresetResponse>(
    `/api/v1/options/presets?${params.toString()}`,
    signal ? { signal } : undefined,
  );
}

export async function analyzeOptionStrategyApi(
  payload: {
    underlying_price: string;
    legs: OptionLeg[];
    underlying_leg?: OptionUnderlyingLeg | null;
    iv_shift_pct?: string;
    model?: OptionPricingModel;
    points_count?: number;
  },
  signal?: AbortSignal,
): Promise<OptionStrategyAnalysis> {
  return requestJson<OptionStrategyAnalysis>("/api/v1/options/strategy/analyze", {
    method: "POST",
    body: JSON.stringify(payload),
    ...(signal ? { signal } : {}),
  });
}

export async function previewOptionStrategyRiskApi(
  payload: {
    underlying_price: string;
    legs: OptionLeg[];
    underlying_leg?: OptionUnderlyingLeg | null;
    iv_shift_pct?: string;
    model?: OptionPricingModel;
    points_count?: number;
    allow_uncovered_short?: boolean;
  },
  signal?: AbortSignal,
): Promise<OptionStrategyRiskPreview> {
  return requestJson<OptionStrategyRiskPreview>("/api/v1/options/strategy/preview-risk", {
    method: "POST",
    body: JSON.stringify(payload),
    ...(signal ? { signal } : {}),
  });
}

export async function fetchOptionsIvRadar(
  limit = 12,
  signal?: AbortSignal,
): Promise<OptionIvRadarResponse> {
  return requestJson<OptionIvRadarResponse>(
    `/api/v1/options/iv-radar?limit=${encodeURIComponent(String(limit))}`,
    signal ? { signal } : undefined,
  );
}
