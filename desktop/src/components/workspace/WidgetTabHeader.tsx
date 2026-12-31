import type { IDockviewPanelHeaderProps } from "dockview";
import { ExternalLink, Eye, EyeOff, Maximize2, Minimize2, Sparkles, X } from "lucide-react";
import { useState } from "react";
import { DEFAULT_WIDGET_CATALOG } from "../../lib/workspaceLayoutApi";
import { openDetachedModuleWindow } from "../../lib/tearoff";
import type { Timeframe } from "../../types/api";
import { LinkGroupPicker } from "../ui/LinkGroupPicker";
import { useWorkspaceBridge, type DockableWidgetPanelParams } from "./WorkspaceBridgeContext";

const CATALOG_BY_TYPE = new Map(DEFAULT_WIDGET_CATALOG.map((item) => [item.widget_type, item]));

export function WidgetTabHeader({ api, containerApi, params }: IDockviewPanelHeaderProps<DockableWidgetPanelParams>) {
  const bridge = useWorkspaceBridge();
  const cfg = bridge.getWidgetConfig(params.instanceId);
  const widgetType = cfg?.widget_type ?? params.widgetType;
  const meta = CATALOG_BY_TYPE.get(widgetType);
  const title = cfg?.title || params.title || meta?.label || widgetType;
  const linkGroup = cfg?.link_group ?? params.linkGroup ?? "none";
  const ticker = cfg?.ticker ?? params.ticker ?? null;
  const [isMaximized, setIsMaximized] = useState(false);

  const toggleMaximize = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    if (containerApi.hasMaximizedGroup()) {
      containerApi.exitMaximizedGroup();
      setIsMaximized(false);
    } else {
      api.group?.api.maximize();
      setIsMaximized(true);
    }
  };

  const handleTearOff = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    const rawAiWidgetId = cfg?.params?.ai_widget_id ?? params.params?.ai_widget_id;
    const aiWidgetId = typeof rawAiWidgetId === "string" && rawAiWidgetId ? rawAiWidgetId : undefined;
    const rawTf = cfg?.params?.timeframe;
    const tf = typeof rawTf === "string" ? (rawTf as Timeframe) : bridge.activeTimeframe;
    const detach = bridge.tearOffWidget ?? openDetachedModuleWindow;
    void detach({
      widget: widgetType,
      instance: params.instanceId,
      ticker: ticker || bridge.activeTicker,
      tf,
      link: linkGroup,
      ...(aiWidgetId ? { aiWidgetId } : {}),
    });
  };

  const handleClose = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    bridge.closeWidget(params.instanceId);
  };

  const isAttachedToAi = Boolean(
    bridge.attachedAiWidgets?.some((w) => w.instance_id === params.instanceId),
  );
  const aiVisible = cfg?.params?.ai_visible !== false;

  const handleToggleAiVisible = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    bridge.updateWidgetConfig(params.instanceId, {
      params: { ...(cfg?.params ?? {}), ai_visible: !aiVisible },
    });
  };

  const handleToggleAttachAi = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    bridge.onToggleAttachWidgetToAi?.({
      instance_id: params.instanceId,
      widget_type: widgetType,
      title,
      ticker: ticker ?? (meta?.supports_ticker ? bridge.activeTicker : null),
      metrics: ticker ? { ticker } : {},
    });
  };

  return (
    <div
      data-testid={`widget-tab-${params.instanceId}`}
      className="flex h-full items-center gap-1.5 px-1 text-[11px] select-none min-w-0"
    >
      <span className="truncate font-medium text-[var(--text-primary)]">{title}</span>
      {meta?.supports_ticker && ticker && (
        <span className="shrink-0 rounded bg-white/[0.06] px-1 text-[9.5px] font-medium text-[var(--text-secondary)]">
          {ticker}
        </span>
      )}
      {meta?.supports_link_group && (
        <span
          className="shrink-0 flex items-center"
          onClick={(e) => e.stopPropagation()}
          data-testid={`widget-link-${params.instanceId}`}
        >
          <LinkGroupPicker
            value={linkGroup}
            onChange={(next) => bridge.updateWidgetConfig(params.instanceId, { link_group: next })}
          />
        </span>
      )}
      {widgetType !== "copilot" && (
        <button
          type="button"
          data-testid={`widget-ai-visible-${params.instanceId}`}
          aria-pressed={aiVisible}
          aria-label={aiVisible ? "Скрыть виджет от AI" : "Показать виджет для AI"}
          title={
            aiVisible
              ? "Виден AI в контексте доски (нажмите, чтобы скрыть)"
              : "Скрыт от AI (нажмите, чтобы разрешить)"
          }
          onClick={handleToggleAiVisible}
          className={`h-4 w-4 rounded flex items-center justify-center cursor-pointer shrink-0 transition-colors ${
            aiVisible
              ? "text-[var(--text-muted)] hover:bg-white/[0.08] hover:text-[var(--text-primary)]"
              : "text-[var(--color-warn)] bg-[var(--color-warn-tint)]"
          }`}
        >
          {aiVisible ? (
            <Eye className="h-2.5 w-2.5" strokeWidth={1.5} />
          ) : (
            <EyeOff className="h-2.5 w-2.5" strokeWidth={1.5} />
          )}
        </button>
      )}
      {widgetType !== "copilot" && bridge.onToggleAttachWidgetToAi && (
        <button
          type="button"
          data-testid={`widget-attach-ai-${params.instanceId}`}
          aria-pressed={isAttachedToAi}
          title="Добавить контекст виджета в AI Copilot"
          onClick={handleToggleAttachAi}
          className={`h-4 px-1 rounded flex items-center gap-0.5 text-[9.5px] cursor-pointer shrink-0 transition-colors ${
            isAttachedToAi
              ? "bg-[var(--color-accent-tint)] text-[var(--color-accent)]"
              : "text-[var(--text-muted)] hover:bg-white/[0.08] hover:text-[var(--text-primary)]"
          }`}
        >
          <Sparkles className="h-2.5 w-2.5" strokeWidth={1.5} />
          <span>+ В ИИ</span>
        </button>
      )}
      <button
        type="button"
        data-testid={`widget-maximize-${params.instanceId}`}
        aria-label={isMaximized ? "Восстановить панель" : "Развернуть панель"}
        title={isMaximized ? "Восстановить" : "Развернуть"}
        onClick={toggleMaximize}
        className="h-4 w-4 rounded flex items-center justify-center text-[var(--text-muted)] hover:bg-white/[0.08] hover:text-[var(--text-primary)] cursor-pointer shrink-0"
      >
        {isMaximized ? (
          <Minimize2 className="h-3 w-3" strokeWidth={1.5} />
        ) : (
          <Maximize2 className="h-3 w-3" strokeWidth={1.5} />
        )}
      </button>
      <button
        type="button"
        data-testid={`widget-tearoff-${params.instanceId}`}
        aria-label="Вынести в отдельное окно"
        title="Вынести модуль в отдельное окно"
        onClick={handleTearOff}
        className="h-4 w-4 rounded flex items-center justify-center text-[var(--text-muted)] hover:bg-white/[0.08] hover:text-[var(--text-primary)] cursor-pointer shrink-0"
      >
        <ExternalLink className="h-3 w-3" strokeWidth={1.5} />
      </button>
      <button
        type="button"
        data-testid={`widget-close-${params.instanceId}`}
        aria-label="Закрыть виджет"
        title="Закрыть"
        onClick={handleClose}
        className="h-4 w-4 rounded flex items-center justify-center text-[var(--text-muted)] hover:bg-white/[0.08] hover:text-[var(--color-down)] cursor-pointer shrink-0"
      >
        <X className="h-3 w-3" strokeWidth={1.5} />
      </button>
    </div>
  );
}
