import { renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useInboxRequest } from "../components/notifications/useInboxRequest";
import type { InboxCategory } from "../lib/notificationsInboxApi";

it("replaces the outstanding all-inbox request with exactly one filtered request", () => {
  const load = vi.fn<(category: InboxCategory | "all", onlyMine: boolean, signal: AbortSignal) => Promise<void>>()
    .mockResolvedValue(undefined);
  const { rerender, unmount } = renderHook(
    ({ category }: { category: InboxCategory | "all" }) => useInboxRequest(true, category, false, load),
    { initialProps: { category: "all" } },
  );
  rerender({ category: "execution" });
  expect(load.mock.calls.map(([category, onlyMine]) => [category, onlyMine])).toEqual([
    ["all", false], ["execution", false],
  ]);
  const [initial, filtered] = load.mock.calls.map(([, , signal]) => signal);
  expect(initial?.aborted).toBe(true);
  expect(filtered?.aborted).toBe(false);
  unmount();
  expect(filtered?.aborted).toBe(true);
});