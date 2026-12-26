import { ApiError, resolveApiBase, resolveSessionToken } from "./api";
import { extractErrorDetail } from "./apiRequest";
import type { LinkGroup } from "./windowLinking";

export type WidgetType =
  | "chart"
  | "dom_pro"
  | "orderbook_tape"
  | "watchlist"
  | "portfolio"
  | "screener"
  | "bonds"
  | "options"
  | "orders_stops"
  | "pocket"
  | "journal"
  | "news"
  | "autopilot"
  | "copilot"
  | "ai_widget";

export type WidgetCategory = "trading" | "analytics" | "portfolio" | "ai";

export const MAX_WORKSPACE_WIDGETS = 24;

export const ALL_WIDGET_TYPES: readonly WidgetType[] = [
  "chart",
  "dom_pro",
  "orderbook_tape",
  "watchlist",
  "portfolio",
  "screener",
  "bonds",
  "options",
  "orders_stops",
  "pocket",
  "journal",
  "news",
  "autopilot",
  "copilot",
  "ai_widget",
] as const;

export interface WidgetInstanceConfig {
  instance_id: string;
  widget_type: WidgetType;
  title?: string | null;
  link_group: LinkGroup;
  ticker?: string | null;
  params: Record<string, unknown>;
}

export interface ModularWorkspaceLayoutV1 {
  schema_version: 1;
  widgets: Record<string, WidgetInstanceConfig>;
  grid: Record<string, unknown>;
}

export interface WidgetCatalogItem {
  widget_type: WidgetType;
  label: string;
  description: string;
  category: WidgetCategory;
  default_width: number;
  default_height: number;
  supports_ticker: boolean;
  supports_link_group: boolean;
  supports_tearoff: boolean;
}

export interface WidgetCatalogResponse {
  widgets: WidgetCatalogItem[];
  max_widgets: number;
}

export const DEFAULT_WIDGET_CATALOG: WidgetCatalogItem[] = [
  {
    widget_type: "chart",
    label: "График",
    description: "Свечной график с индикаторами, рисованием и зонами AI",
    category: "trading",
    default_width: 640,
    default_height: 420,
    supports_ticker: true,
    supports_link_group: true,
    supports_tearoff: true,
  },
  {
    widget_type: "dom_pro",
    label: "DOM Pro",
    description: "Быстрый стакан с 1R, авто-SL/TP, планками и постановкой в карман",
    category: "trading",
    default_width: 340,
    default_height: 420,
    supports_ticker: true,
    supports_link_group: true,
    supports_tearoff: true,
  },
  {
    widget_type: "orderbook_tape",
    label: "Стакан и лента",
    description: "Компактная глубина рынка и живая лента сделок",
    category: "trading",
    default_width: 360,
    default_height: 340,
    supports_ticker: true,
    supports_link_group: true,
    supports_tearoff: false,
  },
  {
    widget_type: "watchlist",
    label: "Котировки",
    description: "Список наблюдения, фьючерсы FORTS и сканер «В игре»",
    category: "portfolio",
    default_width: 260,
    default_height: 480,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "portfolio",
    label: "Портфель",
    description: "Позиции, баланс, P&L и маржинальная сводка счёта",
    category: "portfolio",
    default_width: 280,
    default_height: 360,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "screener",
    label: "Скринер (QUIK)",
    description: "Таблица рынка с формулами, подсветкой и drag-and-drop тикеров",
    category: "analytics",
    default_width: 760,
    default_height: 460,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "bonds",
    label: "Облигации",
    description: "Скринер ОФЗ/ВДО, кривая G-Curve и калькулятор доходности",
    category: "analytics",
    default_width: 740,
    default_height: 460,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "options",
    label: "Опционы (ROPD)",
    description: "Доска опционов, Black-76, улыбка IV и конструктор стратегий",
    category: "analytics",
    default_width: 760,
    default_height: 460,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "orders_stops",
    label: "Заявки и стопы",
    description: "Нижняя панель: стакан, активные/условные заявки, риск-лимиты",
    category: "trading",
    default_width: 720,
    default_height: 280,
    supports_ticker: true,
    supports_link_group: true,
    supports_tearoff: false,
  },
  {
    widget_type: "pocket",
    label: "Карман заявок",
    description: "Transaction Pocket: пакетная проверка и исполнение DRAFT-заявок",
    category: "trading",
    default_width: 460,
    default_height: 260,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "journal",
    label: "Журнал сделок",
    description: "История сделок, статистика дисциплины и разбор AI",
    category: "portfolio",
    default_width: 640,
    default_height: 340,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "news",
    label: "Новости",
    description: "Радар новостей MOEX/ЦБ и шкала шоков",
    category: "analytics",
    default_width: 520,
    default_height: 320,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "autopilot",
    label: "Автопилот",
    description: "Флот стратегий, риск-профиль портфеля, Basis и IV Radar",
    category: "ai",
    default_width: 760,
    default_height: 480,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "copilot",
    label: "AI Copilot",
    description: "Контекстный ассистент трейдера (строго за стеной AI-to-Money)",
    category: "ai",
    default_width: 360,
    default_height: 520,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
  {
    widget_type: "ai_widget",
    label: "AI-виджет",
    description: "Закреплённый read-only ответ AI (подготовка к Stage 24)",
    category: "ai",
    default_width: 340,
    default_height: 260,
    supports_ticker: false,
    supports_link_group: false,
    supports_tearoff: false,
  },
];

async function workspaceRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const [base, token] = await Promise.all([resolveApiBase(), resolveSessionToken()]);
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("X-Session-Token", token);
  }
  const response = await fetch(`${base}${path}`, { ...init, headers });
  if (!response.ok) {
    let detail = `Ошибка сервера (${response.status})`;
    try {
      const payload: unknown = await response.json();
      detail = extractErrorDetail(payload, detail);
    } catch {
      // Keep status message fallback.
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

export function isModularWorkspaceLayout(value: unknown): value is ModularWorkspaceLayoutV1 {
  if (typeof value !== "object" || value === null) return false;
  const obj = value as Partial<ModularWorkspaceLayoutV1>;
  return (
    obj.schema_version === 1 &&
    typeof obj.widgets === "object" &&
    obj.widgets !== null &&
    typeof obj.grid === "object" &&
    obj.grid !== null
  );
}

export function fetchWidgetCatalog(signal?: AbortSignal): Promise<WidgetCatalogResponse> {
  return workspaceRequest<WidgetCatalogResponse>("/api/v1/workspaces/widget-catalog", { signal });
}

export function saveWorkspaceLayout(
  workspaceId: string,
  layout: ModularWorkspaceLayoutV1,
  signal?: AbortSignal,
): Promise<unknown> {
  return workspaceRequest(`/api/v1/workspaces/${encodeURIComponent(workspaceId)}`, {
    method: "PATCH",
    body: JSON.stringify({ layout_version: 1, layout }),
    signal,
  });
}

export function resetWorkspaceLayout(
  workspaceId: string,
  signal?: AbortSignal,
): Promise<unknown> {
  return workspaceRequest(
    `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/reset-layout`,
    { method: "POST", signal },
  );
}
