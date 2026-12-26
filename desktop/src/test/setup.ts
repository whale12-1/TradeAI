import "@testing-library/jest-dom/vitest";

// Safe ResizeObserver polyfill for JSDOM so Dockview and responsive panes mount cleanly in tests.
if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class ResizeObserver {
    observe(): void {
      // no-op in JSDOM
    }
    unobserve(): void {
      // no-op in JSDOM
    }
    disconnect(): void {
      // no-op in JSDOM
    }
  };
}
