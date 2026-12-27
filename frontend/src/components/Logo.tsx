/** The product's mark and name, in one place so a rebrand changes only this. */

import { MONOGRAM, sealOutline } from '../viewer/seal-geometry';

/** The SHA-256 of "waxtrail", which shapes the mark's edge. */
const NAME_HASH = 'fa9c5a4f9d063914d94194b3b4bcbfa6950ceae52bb7f5b0d6b2b37c8dcc239d';

const EDGE = sealOutline(NAME_HASH, { base: 90, wander: 6 });

/**
 * Shows the wax seal mark beside the name.
 *
 * @returns The logo.
 */
export function Logo() {
  return (
    <>
      <svg width="28" height="28" viewBox="-100 -100 200 200" aria-hidden="true">
        <path d={EDGE} fill="var(--wt-wax-mark)" />
        <g fill="none" stroke="var(--wt-mark-ink)" strokeLinecap="round" strokeLinejoin="round">
          <circle r="64" strokeWidth="7" opacity="0.9" />
          <g transform="scale(1.45)" strokeWidth="8">
            <path d={MONOGRAM.back} />
            <path d={MONOGRAM.front} stroke="var(--wt-wax-mark)" strokeWidth="15" />
            <path d={MONOGRAM.front} />
          </g>
        </g>
      </svg>
      <span className="wt-wordmark">Waxtrail</span>
    </>
  );
}
