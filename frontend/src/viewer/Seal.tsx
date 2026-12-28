/**
 * A wax seal whose rim and edge come from a hash. It takes only props, so the
 * console and the embeddable viewer share it.
 */

import { useId } from 'react';

import { MONOGRAM, rimNotches, sealOutline } from './seal-geometry';

const CRACK = 'M-6 -104 L-1 -64 L-13 -38 L3 -12 L-7 12 L9 38 L-1 62 L8 104';

const HASH = /^[0-9a-f]{64}$/i;

/** How a seal looks: pressed in wax, split in two, or only sketched. */
export type SealState = 'pressed' | 'cracked' | 'sketched';

/** Props of {@link Relief}. */
interface ReliefProps {
  /** The notches' path data. */
  notches: string;
  /** The colour of the lines. */
  stroke: string;
  /** The colour that parts the W's two strokes, when they should be parted. */
  gap?: string;
}

/**
 * Draws the lines pressed into the wax.
 *
 * @param props - The notches and the colours.
 * @returns The lines.
 */
function Relief({ notches, stroke, gap }: ReliefProps) {
  return (
    <g fill="none" stroke={stroke} strokeLinecap="round" strokeLinejoin="round">
      <path d={notches} strokeWidth="2.4" />
      <circle r="40" strokeWidth="2.6" />
      <path d={MONOGRAM.back} strokeWidth="6.5" />
      {gap ? <path d={MONOGRAM.front} stroke={gap} strokeWidth="12" /> : null}
      <path d={MONOGRAM.front} strokeWidth="6.5" />
    </g>
  );
}

/** Props of {@link Wax}. */
interface WaxProps {
  /** The edge's path data. */
  outline: string;
  /** The notches' path data. */
  notches: string;
  /** The prefix of this seal's gradient names. */
  id: string;
}

/**
 * Draws the wax itself.
 *
 * @param props - The seal's shapes and its gradient names.
 * @returns The wax.
 */
function Wax({ outline, notches, id }: WaxProps) {
  return (
    <>
      <path d={outline} fill={`url(#${id}spill)`} />
      <path d={outline} fill="none" stroke={`url(#${id}ridge)`} strokeWidth="1.6" opacity="0.6" />
      <circle r="72" fill="none" stroke={`url(#${id}ridge)`} strokeWidth="6" />
      <circle r="69" fill={`url(#${id}face)`} />
      <g transform="translate(-1.1 -1.1)" opacity="0.9">
        <Relief notches={notches} stroke="var(--wt-seal-cut-dark)" />
      </g>
      <g transform="translate(1 1)" opacity="0.55">
        <Relief notches={notches} stroke="var(--wt-seal-cut-light)" />
      </g>
      <Relief notches={notches} stroke="var(--wt-seal-cut)" gap="var(--wt-seal-cut-face)" />
    </>
  );
}

/** Props of {@link Seal}. */
export interface SealProps {
  /** The hash to draw, 64 hexadecimal digits. */
  hash: string;
  /** The width and height in pixels. */
  size: number;
  /** How it looks. Defaults to pressed. */
  state?: SealState;
}

/**
 * Draws a hash as a seal. It is decoration: the hash and what a check found are
 * always written beside it.
 *
 * @param props - The hash, the size and the look.
 * @returns The seal, or nothing when the text is not a hash.
 */
export function Seal({ hash, size, state = 'pressed' }: SealProps) {
  const id = useId();
  if (!HASH.test(hash)) {
    return null;
  }
  const outline = sealOutline(hash);
  const notches = rimNotches(hash);
  const wax = <Wax outline={outline} notches={notches} id={id} />;
  return (
    <svg
      className="wt-seal"
      data-seal={state}
      width={size}
      height={size}
      viewBox="-104 -104 208 208"
      aria-hidden="true"
    >
      <defs>
        <radialGradient id={`${id}face`} cx="38%" cy="32%" r="75%">
          <stop offset="0" stopColor="var(--wt-seal-face-light)" />
          <stop offset="0.5" stopColor="var(--wt-seal-face)" />
          <stop offset="1" stopColor="var(--wt-seal-face-dark)" />
        </radialGradient>
        <radialGradient id={`${id}spill`} cx="40%" cy="34%" r="70%">
          <stop offset="0" stopColor="var(--wt-seal-spill-light)" />
          <stop offset="0.7" stopColor="var(--wt-seal-spill)" />
          <stop offset="1" stopColor="var(--wt-seal-spill-dark)" />
        </radialGradient>
        <linearGradient id={`${id}ridge`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="var(--wt-seal-ridge-light)" />
          <stop offset="0.45" stopColor="var(--wt-seal-ridge)" />
          <stop offset="1" stopColor="var(--wt-seal-ridge-dark)" />
        </linearGradient>
        <clipPath id={`${id}left`}>
          <path d={`${CRACK} L-110 104 L-110 -104Z`} />
        </clipPath>
        <clipPath id={`${id}right`}>
          <path d={`${CRACK} L110 104 L110 -104Z`} />
        </clipPath>
      </defs>
      {state === 'pressed' ? wax : null}
      {state === 'cracked' ? (
        <>
          <g clipPath={`url(#${id}left)`} transform="rotate(-3 -40 0) translate(-3 -1)">
            {wax}
            <path d={CRACK} fill="none" stroke="var(--wt-seal-crack)" strokeWidth="2.4" />
          </g>
          <g clipPath={`url(#${id}right)`} transform="rotate(4 40 0) translate(4 3)">
            {wax}
            <path d={CRACK} fill="none" stroke="var(--wt-seal-cut-light)" strokeWidth="1.6" />
          </g>
        </>
      ) : null}
      {state === 'sketched' ? (
        <g fill="none" stroke="currentcolor">
          <path d={outline} strokeWidth="2" strokeDasharray="5 5" />
          <circle r="72" strokeWidth="1.5" />
          <Relief notches={notches} stroke="currentcolor" gap="var(--wp-color-background)" />
        </g>
      ) : null}
    </svg>
  );
}

/**
 * Draws the small seal that marks an event on the chain.
 *
 * @returns The seal.
 */
export function SpineSeal() {
  return (
    <svg
      className="wt-spine-seal"
      width="12"
      height="12"
      viewBox="-10 -10 20 20"
      aria-hidden="true"
    >
      <circle r="8.5" fill="var(--wt-wax-mark)" />
      <circle r="5" fill="none" stroke="var(--wt-mark-ink)" strokeWidth="1.3" opacity="0.75" />
    </svg>
  );
}
