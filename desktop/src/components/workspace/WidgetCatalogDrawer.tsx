import { useEffect, useRef, useState } from "react";
import { ExternalLink, Plus, X } from "lucide-react";
import {
  DEFAULT_WIDGET_CATALOG,
  fetchWidgetCatalog,
  MAX_WORKSPACE_WIDGETS,
  type WidgetCatalogItem,
  type WidgetCategory,
} from "../../lib/workspaceLayoutApi";
import { Button } from "../ui";

const CATEGORY_ORDER: WidgetCategory[] = ["trading", "analytics", "portfolio", "ai"];
const CATEGORY_LABELS: Record<WidgetCategory, string> = {
  trading: "Торговля",
  analytics: "Аналитика",
  portfolio: "Портфель",
  ai: "AI",
};

export interface WidgetCatalogDrawerProps {
  open: boolean;
  widgetCount: number;
  onAddWidget: (item: WidgetCatalogItem, placement: "right" | "below" | "within") => void;
  onPopOutWidget?: (item: WidgetCatalogItem) => void;
  onClose: () => void;
}

export function WidgetCatalogDrawer({
  open,
  widgetCount,
  onAddWidget,
  onPopOutWidget,
  onClose,
}: WidgetCatalogDrawerProps) {
  const [catalog, setCatalog] = useState<WidgetCatalogItem[]>(DEFAULT_WIDGET_CATALOG);
  const [maxWidgets, setMaxWidgets] = useState(MAX_WORKSPACE_WIDGETS);
  const [placement, setPlacement] = useState<"right" | "below" | "within">("right");
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    void fetchWidgetCatalog(controller.signal)
      .then((res) => {
        if (!controller.signal.aborted && Array.isArray(res.widgets) && res.widgets.length > 0) {
          setCatalog(res.widgets);
          setMaxWidgets(res.max_widgets || MAX_WORKSPACE_WIDGETS);
        }
      })
      .catch(() => {
        // Fallback to DEFAULT_WIDGET_CATALOG silently when offline.
      });
    return () => controller.abort();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
      }
    };
    const onMouseDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
    };
  }, [open, onClose]);

  if (!open) return null;
  const atCap = widgetCount >= maxWidgets;

  return (
    <div
      ref={rootRef}
      data-testid="widget-catalog-drawer"
      role="dialog"
      aria-label="Каталог виджетов"
      className="fixed right-3 top-[74px] z-[85] w-[360px] max-h-[calc(100vh-110px)] flex flex-col rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] shadow-2xl overflow-hidden text-[11px] text-[var(--text-primary)]"
    >
      <div className="h-9 shrink-0 px-3 flex items-center justify-between border-b border-[var(--border-subtle)]">
        <div className="flex items-center gap-2">
          <span className="font-semibold">Каталог виджетов</span>
          <span
            data-testid="widget-count-badge"
            className="rounded bg-white/[0.06] px-1.5 py-px text-[10px] font-num tabular-nums text-[var(--text-secondary)]"
          >
            {widgetCount} / {maxWidgets}
          </span>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Закрыть каталог виджетов"
          className="h-6 w-6 rounded flex items-center justify-center text-[var(--text-muted)] hover:bg-white/[0.08] hover:text-[var(--text-primary)] cursor-pointer"
        >
          <X className="h-3.5 w-3.5" strokeWidth={1.5} />
        </button>
      </div>

      <div className="px-3 py-2 flex items-center justify-between gap-2 border-b border-[var(--border-subtle)]">
        <span className="text-[10.5px] text-[var(--text-secondary)]">Куда добавить:</span>
        <div className="flex items-center gap-1">
          {(
            [
              ["right", "Справа"],
              ["below", "Снизу"],
              ["within", "Вкладка"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              data-testid={`widget-placement-${id}`}
              onClick={() => setPlacement(id)}
              className={`h-6 px-2 rounded text-[10.5px] cursor-pointer ${
                placement === id
                  ? "bg-white/[0.10] text-[var(--text-primary)]"
                  : "text-[var(--text-muted)] hover:bg-white/[0.05]"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {atCap && (
        <div
          data-testid="widget-cap-warning"
          className="px-3 py-2 bg-[var(--color-warn-tint)] text-[10.5px] text-[var(--color-warn)] border-b border-[var(--border-subtle)]"
        >
          Достигнут лимит {maxWidgets} виджетов на рабочем столе. Закройте ненужную панель.
        </div>
      )}

      <div className="flex-1 min-h-0 overflow-y-auto p-2 space-y-3">
        {CATEGORY_ORDER.map((category) => {
          const items = catalog.filter((item) => item.category === category);
          if (items.length === 0) return null;
          return (
            <div key={category} className="space-y-1">
              <div className="px-1.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                {CATEGORY_LABELS[category]}
              </div>
              {items.map((item) => (
                <div
                  key={item.widget_type}
                  data-testid={`catalog-item-${item.widget_type}`}
                  className="flex items-center justify-between gap-2 rounded-md px-2 py-1.5 hover:bg-white/[0.05]"
                >
                  <div className="min-w-0">
                    <div className="font-medium text-[var(--text-primary)] truncate">
                      {item.label}
                    </div>
                    <div className="text-[10px] text-[var(--text-muted)] line-clamp-1">
                      {item.description}
                    </div>
                  </div>
                  <div className="flex items-center gap-1 shrink-0">
                    {onPopOutWidget && (
                      <button
                        type="button"
                        data-testid={`popout-catalog-widget-${item.widget_type}`}
                        aria-label={`Открыть ${item.label} в отдельном окне`}
                        title="Открыть в отдельном окне"
                        onClick={() => onPopOutWidget(item)}
                        className="h-6 w-6 rounded flex items-center justify-center text-[var(--text-muted)] hover:bg-white/[0.08] hover:text-[var(--text-primary)] cursor-pointer shrink-0"
                      >
                        <ExternalLink className="h-3 w-3" strokeWidth={1.5} />
                      </button>
                    )}
                    <Button
                      size="xs"
                      variant="ghost"
                      disabled={atCap}
                      data-testid={`add-catalog-widget-${item.widget_type}`}
                      onClick={() => onAddWidget(item, placement)}
                      className="shrink-0"
                    >
                      <Plus className="h-3 w-3" strokeWidth={1.5} />
                      <span>Добавить</span>
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}
