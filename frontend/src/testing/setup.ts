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

/**
 * Answers that no media query matches, standing in for the browser's in jsdom,
 * which has none.
 *
 * @param media - The query.
 * @returns The answer, which never changes.
 */
function matchNoMedia(media: string): MediaQueryList {
  return Object.assign(new EventTarget(), {
    matches: false,
    media,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
  });
}

if (typeof window !== 'undefined' && !('matchMedia' in window)) {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: matchNoMedia,
  });
}

/** Scrolls nowhere, standing in for the browser's in jsdom, which has no layout. */
function scrollNowhere(): void {}

if (typeof Element !== 'undefined' && !('scrollIntoView' in Element.prototype)) {
  Object.defineProperty(Element.prototype, 'scrollIntoView', {
    configurable: true,
    value: scrollNowhere,
  });
}
