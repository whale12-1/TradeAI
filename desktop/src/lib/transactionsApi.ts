import type { TransactionsListResponse, TransactionsQueryParams } from "../types/api";
import { ApiError, resolveApiBase, resolveSessionToken } from "./api";
import { extractErrorDetail } from "./apiRequest";

function buildQuery(params: TransactionsQueryParams = {}): string {
  const qs = new URLSearchParams();
  if (params.ticker?.trim()) qs.set("ticker", params.ticker.trim().toUpperCase());
  if (params.status?.trim()) qs.set("status", params.status.trim());
  if (params.action?.trim()) qs.set("action", params.action.trim());
  if (params.source?.trim()) qs.set("source", params.source.trim());
  if (params.broker_mode?.trim()) qs.set("broker_mode", params.broker_mode.trim());
  if (params.only_errors) qs.set("only_errors", "true");
  if (params.since) qs.set("since", params.since);
  if (params.until) qs.set("until", params.until);
  if (typeof params.limit === "number") qs.set("limit", String(params.limit));
  if (typeof params.offset === "number") qs.set("offset", String(params.offset));
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

export async function fetchTransactions(
  params: TransactionsQueryParams = {},
  signal?: AbortSignal,
): Promise<TransactionsListResponse> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers();
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}/api/v1/transactions${buildQuery(params)}`, {
    headers,
    signal,
  });
  if (!response.ok) {
    let detail = `Ошибка сервера (${response.status})`;
    try {
      const body: unknown = await response.json();
      detail = extractErrorDetail(body, detail);
    } catch {
      /* keep status */
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as TransactionsListResponse;
}

export async function exportTransactionsCsv(
  params: TransactionsQueryParams = {},
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string }> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers();
  if (token) headers.set("X-Session-Token", token);
  const response = await fetch(`${base}/api/v1/transactions/export.csv${buildQuery(params)}`, {
    headers,
    signal,
  });
  if (!response.ok) {
    let detail = `Ошибка экспорта CSV (${response.status})`;
    try {
      const body: unknown = await response.json();
      detail = extractErrorDetail(body, detail);
    } catch {
      /* keep status */
    }
    throw new ApiError(response.status, detail);
  }
  const cd = response.headers.get("Content-Disposition") ?? "";
  const match = cd.match(/filename="?([^";]+)"?/i);
  const filename = match?.[1] ?? "tradecursor-transactions.csv";
  const blob = await response.blob();
  return { blob, filename };
}
