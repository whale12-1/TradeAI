import { useCallback, useRef, useState, type DragEvent } from "react";
import { isTickerDrag, readDraggedTicker } from "./tickerDrag";

export interface TickerDropBindings {
  onDragEnter: (event: DragEvent<HTMLElement>) => void;
  onDragOver: (event: DragEvent<HTMLElement>) => void;
  onDragLeave: (event: DragEvent<HTMLElement>) => void;
  onDrop: (event: DragEvent<HTMLElement>) => void;
}

export interface TickerDropState {
  dragging: boolean;
  hoverTicker: string | null;
  bindings: TickerDropBindings;
}

/**
 * Drop-target bindings for a screener ticker drag. The drop handler only
 * forwards the normalized ticker; it never touches order state.
 */
export function useTickerDropTarget(onDropTicker?: (ticker: string) => void): TickerDropState {
  const [dragging, setDragging] = useState(false);
  const [hoverTicker, setHoverTicker] = useState<string | null>(null);
  const depthRef = useRef(0);

  const reset = useCallback(() => {
    depthRef.current = 0;
    setDragging(false);
    setHoverTicker(null);
  }, []);

  const onDragEnter = useCallback(
    (event: DragEvent<HTMLElement>) => {
      if (!onDropTicker || !isTickerDrag(event.dataTransfer)) {
        return;
      }
      event.preventDefault();
      depthRef.current += 1;
      setDragging(true);
      const ticker = readDraggedTicker(event.dataTransfer);
      if (ticker) {
        setHoverTicker(ticker);
      }
    },
    [onDropTicker],
  );

  const onDragOver = useCallback(
    (event: DragEvent<HTMLElement>) => {
      if (!onDropTicker || !isTickerDrag(event.dataTransfer)) {
        return;
      }
      event.preventDefault();
      try {
        event.dataTransfer.dropEffect = "copy";
      } catch {
        // Read-only DataTransfer in some environments.
      }
      setDragging(true);
    },
    [onDropTicker],
  );

  const onDragLeave = useCallback((event: DragEvent<HTMLElement>) => {
    const next = event.relatedTarget as Node | null;
    if (next && event.currentTarget.contains(next)) {
      return;
    }
    depthRef.current = 0;
    setDragging(false);
    setHoverTicker(null);
  }, []);

  const onDrop = useCallback(
    (event: DragEvent<HTMLElement>) => {
      if (!onDropTicker || !isTickerDrag(event.dataTransfer)) {
        return;
      }
      const ticker = readDraggedTicker(event.dataTransfer);
      if (!ticker) {
        reset();
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      reset();
      onDropTicker(ticker);
    },
    [onDropTicker, reset],
  );

  return { dragging, hoverTicker, bindings: { onDragEnter, onDragOver, onDragLeave, onDrop } };
}
