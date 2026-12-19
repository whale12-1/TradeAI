import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";

export const PANEL_STORAGE_KEY = "tradecursor.panelLayout.v1";

export const PANEL_BOUNDS = {
  leftWidth: { min: 200, max: 360, default: 248 },
  copilotWidth: { min: 300, max: 520, default: 356 },
  bottomHeight: { min: 180, max: 460, default: 240 },
} as const;

export type PanelKey = "left" | "copilot" | "bottom";

export interface PanelLayout {
  leftWidth: number;
  copilotWidth: number;
  bottomHeight: number;
}

export const DEFAULT_PANEL_LAYOUT: PanelLayout = {
  leftWidth: PANEL_BOUNDS.leftWidth.default,
  copilotWidth: PANEL_BOUNDS.copilotWidth.default,
  bottomHeight: PANEL_BOUNDS.bottomHeight.default,
};

export function clampValue(value: number, min: number, max: number, fallback: number): number {
  if (!Number.isFinite(value)) {
    return fallback;
  }
  return Math.round(Math.min(max, Math.max(min, value)));
}

export function clampPanelLayout(raw: Partial<PanelLayout> | null | undefined): PanelLayout {
  return {
    leftWidth: clampValue(
      raw?.leftWidth ?? DEFAULT_PANEL_LAYOUT.leftWidth,
      PANEL_BOUNDS.leftWidth.min,
      PANEL_BOUNDS.leftWidth.max,
      DEFAULT_PANEL_LAYOUT.leftWidth,
    ),
    copilotWidth: clampValue(
      raw?.copilotWidth ?? DEFAULT_PANEL_LAYOUT.copilotWidth,
      PANEL_BOUNDS.copilotWidth.min,
      PANEL_BOUNDS.copilotWidth.max,
      DEFAULT_PANEL_LAYOUT.copilotWidth,
    ),
    bottomHeight: clampValue(
      raw?.bottomHeight ?? DEFAULT_PANEL_LAYOUT.bottomHeight,
      PANEL_BOUNDS.bottomHeight.min,
      PANEL_BOUNDS.bottomHeight.max,
      DEFAULT_PANEL_LAYOUT.bottomHeight,
    ),
  };
}

function readPersistedLayout(): PanelLayout {
  try {
    if (typeof window === "undefined" || !window.localStorage) {
      return { ...DEFAULT_PANEL_LAYOUT };
    }
    const raw = window.localStorage.getItem(PANEL_STORAGE_KEY);
    if (!raw) {
      return { ...DEFAULT_PANEL_LAYOUT };
    }
    const parsed = JSON.parse(raw) as Partial<PanelLayout>;
    return clampPanelLayout(parsed);
  } catch {
    return { ...DEFAULT_PANEL_LAYOUT };
  }
}

function writePersistedLayout(layout: PanelLayout): void {
  try {
    if (typeof window === "undefined" || !window.localStorage) {
      return;
    }
    window.localStorage.setItem(PANEL_STORAGE_KEY, JSON.stringify(layout));
  } catch {
    // Ignore storage quota or private-mode access errors.
  }
}

interface ActiveDragState {
  panel: PanelKey;
  startX: number;
  startY: number;
  initialSize: number;
}

export interface UsePanelLayoutResult extends PanelLayout {
  draggingPanel: PanelKey | null;
  startDrag: (panel: PanelKey, event: ReactPointerEvent<HTMLElement>) => void;
  resetPanel: (panel: PanelKey) => void;
  setPanelSize: (panel: PanelKey, size: number) => void;
}

export function usePanelLayout(): UsePanelLayoutResult {
  const [layout, setLayout] = useState<PanelLayout>(() => readPersistedLayout());
  const [draggingPanel, setDraggingPanel] = useState<PanelKey | null>(null);

  const layoutRef = useRef<PanelLayout>(layout);
  layoutRef.current = layout;

  const dragRef = useRef<ActiveDragState | null>(null);
  const cleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    writePersistedLayout(layout);
  }, [layout]);

  const setPanelSize = useCallback((panel: PanelKey, size: number) => {
    setLayout((prev) => {
      if (panel === "left") {
        const next = clampValue(
          size,
          PANEL_BOUNDS.leftWidth.min,
          PANEL_BOUNDS.leftWidth.max,
          DEFAULT_PANEL_LAYOUT.leftWidth,
        );
        return prev.leftWidth === next ? prev : { ...prev, leftWidth: next };
      }
      if (panel === "copilot") {
        const next = clampValue(
          size,
          PANEL_BOUNDS.copilotWidth.min,
          PANEL_BOUNDS.copilotWidth.max,
          DEFAULT_PANEL_LAYOUT.copilotWidth,
        );
        return prev.copilotWidth === next ? prev : { ...prev, copilotWidth: next };
      }
      const next = clampValue(
        size,
        PANEL_BOUNDS.bottomHeight.min,
        PANEL_BOUNDS.bottomHeight.max,
        DEFAULT_PANEL_LAYOUT.bottomHeight,
      );
      return prev.bottomHeight === next ? prev : { ...prev, bottomHeight: next };
    });
  }, []);

  const resetPanel = useCallback(
    (panel: PanelKey) => {
      if (panel === "left") {
        setPanelSize("left", DEFAULT_PANEL_LAYOUT.leftWidth);
      } else if (panel === "copilot") {
        setPanelSize("copilot", DEFAULT_PANEL_LAYOUT.copilotWidth);
      } else {
        setPanelSize("bottom", DEFAULT_PANEL_LAYOUT.bottomHeight);
      }
    },
    [setPanelSize],
  );

  const stopActiveDrag = useCallback(() => {
    if (cleanupRef.current) {
      cleanupRef.current();
      cleanupRef.current = null;
    }
    dragRef.current = null;
    setDraggingPanel(null);
  }, []);

  useEffect(() => {
    return () => {
      stopActiveDrag();
    };
  }, [stopActiveDrag]);

  const startDrag = useCallback(
    (panel: PanelKey, event: ReactPointerEvent<HTMLElement>) => {
      if (event.button !== 0 && event.pointerType === "mouse") {
        return;
      }
      event.preventDefault();
      stopActiveDrag();

      const current = layoutRef.current;
      const initialSize =
        panel === "left"
          ? current.leftWidth
          : panel === "copilot"
            ? current.copilotWidth
            : current.bottomHeight;

      dragRef.current = {
        panel,
        startX: event.clientX,
        startY: event.clientY,
        initialSize,
      };
      setDraggingPanel(panel);

      const prevCursor = document.body.style.cursor;
      const prevUserSelect = document.body.style.userSelect;
      document.body.style.cursor = panel === "bottom" ? "row-resize" : "col-resize";
      document.body.style.userSelect = "none";

      const onPointerMove = (moveEvent: PointerEvent) => {
        const active = dragRef.current;
        if (!active) {
          return;
        }
        if (active.panel === "left") {
          setPanelSize("left", active.initialSize + (moveEvent.clientX - active.startX));
        } else if (active.panel === "copilot") {
          setPanelSize("copilot", active.initialSize - (moveEvent.clientX - active.startX));
        } else {
          setPanelSize("bottom", active.initialSize - (moveEvent.clientY - active.startY));
        }
      };

      const onPointerEnd = () => {
        stopActiveDrag();
      };

      window.addEventListener("pointermove", onPointerMove);
      window.addEventListener("pointerup", onPointerEnd);
      window.addEventListener("pointercancel", onPointerEnd);

      cleanupRef.current = () => {
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", onPointerEnd);
        window.removeEventListener("pointercancel", onPointerEnd);
        document.body.style.cursor = prevCursor;
        document.body.style.userSelect = prevUserSelect;
      };
    },
    [setPanelSize, stopActiveDrag],
  );

  return {
    leftWidth: layout.leftWidth,
    copilotWidth: layout.copilotWidth,
    bottomHeight: layout.bottomHeight,
    draggingPanel,
    startDrag,
    resetPanel,
    setPanelSize,
  };
}
