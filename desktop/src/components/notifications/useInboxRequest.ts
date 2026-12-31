import { useEffect } from "react";
import type { InboxCategory } from "../../lib/notificationsInboxApi";

type InboxLoader = (category: InboxCategory | "all", onlyMine: boolean, signal: AbortSignal) => Promise<void>;

// One request owns the displayed inbox, including the initial badge load.
export function useInboxRequest(open: boolean, category: InboxCategory | "all", onlyMine: boolean, load: InboxLoader) {
  const effectiveCategory = open ? category : "all";
  const effectiveOnlyMine = open && onlyMine;
  useEffect(() => {
    const controller = new AbortController();
    void load(effectiveCategory, effectiveOnlyMine, controller.signal);
    return () => controller.abort();
  }, [effectiveCategory, effectiveOnlyMine, open, load]);
}