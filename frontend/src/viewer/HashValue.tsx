/**
 * A hash, shortened on screen and copied in full.
 */

import { CopyButton } from '@webbpulse/ui';

import { shortHash } from './format';

/** Props of {@link HashValue}. */
export interface HashValueProps {
  /** The hash in hexadecimal. */
  hash: string;
  /** What the hash is, completing "Copy". */
  subject: string;
}

/**
 * Shows both ends of a hash with a button that copies all of it.
 *
 * @param props - The hash and what it is.
 * @returns The value.
 */
export function HashValue({ hash, subject }: HashValueProps) {
  return (
    <span className="wt-hash">
      <span title={hash}>{shortHash(hash)}</span>
      <CopyButton value={hash} subject={subject} />
    </span>
  );
}
