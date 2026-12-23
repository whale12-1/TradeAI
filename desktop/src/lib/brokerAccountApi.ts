import type { BrokerAccount, MarginLimitsView } from "../types/brokerAccount";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";

async function brokerRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers(init?.headers);
  if (init?.body) headers.set("Content-Type", "application/json");
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}${path}`, { ...init, headers });
  if (!response.ok) {
    let data: unknown;
    let message = `Ошибка сервера (${response.status})`;
    try {
      data = await response.json();
      if (data && typeof data === "object" && "detail" in data && typeof data.detail === "string") {
        message = data.detail;
      }
    } catch {
      // Keep the status-based message for non-JSON responses.
    }
    throw new ApiError(response.status, message, data);
  }
  return (await response.json()) as T;
}

export function fetchBrokerAccounts(signal?: AbortSignal): Promise<BrokerAccount[]> {
  return brokerRequest("/api/v1/broker/accounts", { signal });
}

export function selectBrokerAccount(accountId: string, signal?: AbortSignal): Promise<BrokerAccount> {
  return brokerRequest("/api/v1/broker/accounts/select", {
    method: "POST",
    body: JSON.stringify({ account_id: accountId }),
    signal,
  });
}

export function fetchMarginLimits(signal?: AbortSignal): Promise<MarginLimitsView> {
  return brokerRequest("/api/v1/broker/margin-limits", { signal });
}