/**
 * Vitest setup: gives jsdom the browser APIs the shared Radix-based
 * `@webbpulse/ui` controls measure themselves with.
 */

/**
 * A `ResizeObserver` that never reports, standing in for the browser's in
 * jsdom, which has none.
 */
class InertResizeObserver implements ResizeObserver {
  /** Starts watching an element; jsdom never resizes, so it never reports. */
  observe(): void {}

  /** Stops watching an element. */
  unobserve(): void {}

  /** Stops watching every element. */
  disconnect(): void {}
}

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = InertResizeObserver;
}
