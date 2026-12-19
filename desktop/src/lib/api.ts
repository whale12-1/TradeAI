import type {
  BrokerConnectPayload,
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
  RiskStatus,
  Timeframe,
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

async function tauriInvoke<T>(command: string): Promise<T | null> {
  if (!isTauriRuntime()) {
    return null;
  }
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<T>(command);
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
  // In Vite dev server (browser or Tauri devUrl), relative /api uses Vite proxy cleanly.
  if (typeof window !== "undefined" && window.location.port === "1420") {
    cachedApiBase = "";
    return cachedApiBase;
  }
  if (isTauriRuntime()) {
    const status = await tauriInvoke<TauriBackendStatus>("get_backend_status");
    const host = status?.host || "127.0.0.1";
    const port = status?.port || 8765;
    cachedApiBase = `http://${host}:${port}`;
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

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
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
    try {
      const errBody = (await response.json()) as { detail?: string; message?: string };
      if (typeof errBody.detail === "string" && errBody.detail.trim()) {
        detail = errBody.detail;
      } else if (typeof errBody.message === "string" && errBody.message.trim()) {
        detail = errBody.message;
      }
    } catch {
      // Keep default Russian error message.
    }
    throw new ApiError(response.status, detail);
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

export async function switchBrokerMode(mode: BrokerMode): Promise<BrokerStatus> {
  return requestJson<BrokerStatus>("/api/v1/broker/mode", {
    method: "POST",
    body: JSON.stringify({ mode }),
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
): Promise<Candle[]> {
  const params = new URLSearchParams({ timeframe, limit: String(limit) });
  const payload = await requestJson<Candle[] | { candles?: Candle[] }>(
    `/api/v1/market/${encodeURIComponent(ticker)}/candles?${params.toString()}`,
  );
  if (Array.isArray(payload)) {
    return payload;
  }
  return payload.candles ?? [];
}

export async function fetchOrderbook(ticker: string, depth = 10): Promise<Orderbook> {
  return requestJson<Orderbook>(
    `/api/v1/market/${encodeURIComponent(ticker)}/orderbook?depth=${encodeURIComponent(String(depth))}`,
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
