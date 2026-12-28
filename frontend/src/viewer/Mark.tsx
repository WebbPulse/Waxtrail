/**
 * The signs beside a check's result and an event's outcome, a different shape
 * for each one so a result never rests on colour alone.
 */

import type { ReactNode } from 'react';

import { scallopedEdge } from './seal-geometry';

/** What a check found. */
export type CheckResult = 'passed' | 'failed' | 'unchecked';

/** Everything a sign can stand for. */
export type Sign = CheckResult | 'event-failed' | 'event-denied';

const EDGE = scallopedEdge();

const SIGNS: Record<Sign, ReactNode> = {
  passed: (
    <>
      <path d={EDGE} fill="currentcolor" />
      <path d="M6.4 10.3l2.4 2.4 4.8-5" stroke="var(--wp-color-surface)" strokeWidth="1.9" />
    </>
  ),
  failed: (
    <>
      <path d={EDGE} />
      <path
        d="M9.6 0.6 L8.2 5.4 L11.6 8.6 L8.4 12 L11.2 15.4 L10 19.4"
        strokeWidth="2"
        strokeLinecap="butt"
      />
    </>
  ),
  unchecked: (
    <>
      <circle cx="10" cy="10" r="8" strokeDasharray="3 2.4" />
      <path d="M7.8 8a2.2 2.2 0 1 1 3.3 1.9c-.7.4-1.1.8-1.1 1.6" />
      <path d="M10 14v.01" strokeWidth="2.2" />
    </>
  ),
  'event-failed': (
    <>
      <path d="M10 1.6 L18.4 10 L10 18.4 L1.6 10Z" />
      <path d="M10 5.8v5.2M10 13.9v.01" strokeWidth="2.1" />
    </>
  ),
  'event-denied': (
    <>
      <path d="M6.6 1.8h6.8l4.8 4.8v6.8l-4.8 4.8H6.6l-4.8-4.8V6.6Z" />
      <path d="M6 10h8" strokeWidth="2.2" />
    </>
  ),
};

/** Props of {@link Mark}. */
export interface MarkProps {
  /** What the sign stands for. */
  result: Sign;
}

/**
 * Draws the sign. The words beside it carry the meaning for assistive tools.
 *
 * @param props - What it stands for.
 * @returns The sign.
 */
export function Mark({ result }: MarkProps) {
  return (
    <svg
      className="wt-mark"
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentcolor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {SIGNS[result]}
    </svg>
  );
}
