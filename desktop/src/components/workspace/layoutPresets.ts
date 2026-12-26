import type { DockviewApi } from "dockview";
import type { WidgetInstanceConfig } from "../../lib/workspaceLayoutApi";
import type { WorkspaceViewType } from "../../types/api";
import type { DockableWidgetPanelParams } from "./WorkspaceBridgeContext";

export type LayoutPresetId = "classic" | "scalping" | "quad_charts" | "ai_research" | "bonds";

export interface LayoutPresetMeta {
  id: LayoutPresetId;
  label: string;
  description: string;
}

export const LAYOUT_PRESETS: readonly LayoutPresetMeta[] = [
  {
    id: "classic",
    label: "Классический",
    description: "Котировки слева, график, заявки снизу, Copilot справа",
  },
  {
    id: "scalping",
    label: "Скальпинг",
    description: "2 графика + 2 DOM Pro + заявки и карман снизу",
  },
  {
    id: "quad_charts",
    label: "4 графика",
    description: "Сетка 2×2 с независимыми графиками и списком котировок",
  },
  {
    id: "ai_research",
    label: "AI-исследование",
    description: "График, скринер, новости и широкий Copilot / AI-виджет",
  },
  {
    id: "bonds",
    label: "Облигации",
    description: "Облигации / G-Curve, график, портфель и карман",
  },
] as const;

export function presetIdForViewType(viewType: WorkspaceViewType | string): LayoutPresetId {
  if (viewType === "bonds") return "bonds";
  return "classic";
}

function addPanel(
  api: DockviewApi,
  registry: Record<string, WidgetInstanceConfig>,
  cfg: WidgetInstanceConfig,
  position?: { referencePanel: string; direction: "left" | "right" | "above" | "below" | "within" },
  size?: { initialWidth?: number; initialHeight?: number },
): void {
  registry[cfg.instance_id] = cfg;
  const params: DockableWidgetPanelParams = {
    instanceId: cfg.instance_id,
    widgetType: cfg.widget_type,
    title: cfg.title ?? null,
    linkGroup: cfg.link_group,
    ticker: cfg.ticker ?? null,
    params: cfg.params,
  };
  api.addPanel({
    id: cfg.instance_id,
    component: cfg.widget_type,
    tabComponent: "tc_tab",
    title: cfg.title ?? cfg.widget_type,
    params,
    ...(position ? { position } : {}),
    ...(size?.initialWidth !== undefined ? { initialWidth: size.initialWidth } : {}),
    ...(size?.initialHeight !== undefined ? { initialHeight: size.initialHeight } : {}),
  });
}

export function buildSingleViewLayout(
  api: DockviewApi,
  widgetType: "screener" | "bonds" | "autopilot" | "options",
  title: string,
): Record<string, WidgetInstanceConfig> {
  api.clear();
  const widgets: Record<string, WidgetInstanceConfig> = {};
  addPanel(api, widgets, {
    instance_id: `${widgetType}-main`,
    widget_type: widgetType,
    title,
    link_group: "none",
    ticker: null,
    params: {},
  });
  return widgets;
}

export function applyLayoutPreset(
  api: DockviewApi,
  presetId: LayoutPresetId,
  options: {
    activeTicker: string;
    includeCopilot?: boolean;
    includeLeftSidebar?: boolean;
  },
): Record<string, WidgetInstanceConfig> {
  api.clear();
  const ticker = options.activeTicker || "SBER";
  const widgets: Record<string, WidgetInstanceConfig> = {};

  if (presetId === "classic") {
    addPanel(api, widgets, {
      instance_id: "chart-main",
      widget_type: "chart",
      title: "График",
      link_group: "blue",
      ticker,
      params: {},
    });
    if (options.includeLeftSidebar !== false) {
      addPanel(
        api,
        widgets,
        {
          instance_id: "watchlist-main",
          widget_type: "watchlist",
          title: "Котировки",
          link_group: "none",
          ticker: null,
          params: {},
        },
        { referencePanel: "chart-main", direction: "left" },
        { initialWidth: 248 },
      );
    }
    addPanel(
      api,
      widgets,
      {
        instance_id: "orders-main",
        widget_type: "orders_stops",
        title: "Заявки и стакан",
        link_group: "blue",
        ticker,
        params: {},
      },
      { referencePanel: "chart-main", direction: "below" },
      { initialHeight: 268 },
    );
    if (options.includeCopilot) {
      addPanel(
        api,
        widgets,
        {
          instance_id: "copilot-main",
          widget_type: "copilot",
          title: "AI Copilot",
          link_group: "none",
          ticker: null,
          params: {},
        },
        { referencePanel: "chart-main", direction: "right" },
        {
          initialWidth:
            typeof window !== "undefined" && window.innerWidth >= 1440 ? 360 : 330,
        },
      );
    }
    return widgets;
  }

  if (presetId === "scalping") {
    addPanel(api, widgets, {
      instance_id: "chart-scalp-1",
      widget_type: "chart",
      title: "График 1",
      link_group: "blue",
      ticker,
      params: {},
    });
    addPanel(
      api,
      widgets,
      {
        instance_id: "dom-scalp-1",
        widget_type: "dom_pro",
        title: "DOM Pro 1",
        link_group: "blue",
        ticker,
        params: {},
      },
      { referencePanel: "chart-scalp-1", direction: "right" },
      { initialWidth: 280 },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "chart-scalp-2",
        widget_type: "chart",
        title: "График 2",
        link_group: "green",
        ticker: ticker === "GAZP" ? "SBER" : "GAZP",
        params: {},
      },
      { referencePanel: "dom-scalp-1", direction: "right" },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "dom-scalp-2",
        widget_type: "dom_pro",
        title: "DOM Pro 2",
        link_group: "green",
        ticker: ticker === "GAZP" ? "SBER" : "GAZP",
        params: {},
      },
      { referencePanel: "chart-scalp-2", direction: "right" },
      { initialWidth: 280 },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "orders-scalp",
        widget_type: "orders_stops",
        title: "Заявки",
        link_group: "blue",
        ticker,
        params: {},
      },
      { referencePanel: "chart-scalp-1", direction: "below" },
      { initialHeight: 220 },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "pocket-scalp",
        widget_type: "pocket",
        title: "Карман",
        link_group: "none",
        ticker: null,
        params: {},
      },
      { referencePanel: "orders-scalp", direction: "within" },
    );
    return widgets;
  }

  if (presetId === "quad_charts") {
    addPanel(api, widgets, {
      instance_id: "chart-q1",
      widget_type: "chart",
      title: "График 1",
      link_group: "blue",
      ticker,
      params: {},
    });
    addPanel(
      api,
      widgets,
      {
        instance_id: "watchlist-quad",
        widget_type: "watchlist",
        title: "Котировки",
        link_group: "none",
        ticker: null,
        params: {},
      },
      { referencePanel: "chart-q1", direction: "left" },
      { initialWidth: 220 },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "chart-q2",
        widget_type: "chart",
        title: "График 2",
        link_group: "green",
        ticker: ticker === "GAZP" ? "SBER" : "GAZP",
        params: {},
      },
      { referencePanel: "chart-q1", direction: "right" },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "chart-q3",
        widget_type: "chart",
        title: "График 3",
        link_group: "amber",
        ticker: ticker === "LKOH" ? "ROSN" : "LKOH",
        params: {},
      },
      { referencePanel: "chart-q1", direction: "below" },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "chart-q4",
        widget_type: "chart",
        title: "График 4",
        link_group: "red",
        ticker: ticker === "IMOEXF" ? "YDEX" : "IMOEXF",
        params: {},
      },
      { referencePanel: "chart-q2", direction: "below" },
    );
    return widgets;
  }

  if (presetId === "ai_research") {
    addPanel(api, widgets, {
      instance_id: "chart-ai",
      widget_type: "chart",
      title: "График",
      link_group: "blue",
      ticker,
      params: {},
    });
    addPanel(
      api,
      widgets,
      {
        instance_id: "screener-ai",
        widget_type: "screener",
        title: "Скринер",
        link_group: "none",
        ticker: null,
        params: {},
      },
      { referencePanel: "chart-ai", direction: "below" },
      { initialHeight: 280 },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "news-ai",
        widget_type: "news",
        title: "Новости",
        link_group: "none",
        ticker: null,
        params: {},
      },
      { referencePanel: "screener-ai", direction: "within" },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "copilot-ai",
        widget_type: "copilot",
        title: "AI Copilot",
        link_group: "none",
        ticker: null,
        params: {},
      },
      { referencePanel: "chart-ai", direction: "right" },
      { initialWidth: 420 },
    );
    addPanel(
      api,
      widgets,
      {
        instance_id: "ai-widget-1",
        widget_type: "ai_widget",
        title: "AI-виджет",
        link_group: "none",
        ticker: null,
        params: {},
      },
      { referencePanel: "copilot-ai", direction: "below" },
      { initialHeight: 190 },
    );
    return widgets;
  }

  // bonds preset
  addPanel(api, widgets, {
    instance_id: "bonds-main",
    widget_type: "bonds",
    title: "Облигации",
    link_group: "none",
    ticker: null,
    params: {},
  });
  addPanel(
    api,
    widgets,
    {
      instance_id: "chart-bonds",
      widget_type: "chart",
      title: "График",
      link_group: "blue",
      ticker,
      params: {},
    },
    { referencePanel: "bonds-main", direction: "right" },
    { initialWidth: 420 },
  );
  addPanel(
    api,
    widgets,
    {
      instance_id: "portfolio-bonds",
      widget_type: "portfolio",
      title: "Портфель",
      link_group: "none",
      ticker: null,
      params: {},
    },
    { referencePanel: "bonds-main", direction: "below" },
    { initialHeight: 220 },
  );
  addPanel(
    api,
    widgets,
    {
      instance_id: "pocket-bonds",
      widget_type: "pocket",
      title: "Карман",
      link_group: "none",
      ticker: null,
      params: {},
    },
    { referencePanel: "chart-bonds", direction: "below" },
    { initialHeight: 220 },
  );
  return widgets;
}
