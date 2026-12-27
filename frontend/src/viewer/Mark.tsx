/**
 * The sign beside a check's result, a different shape for each one so a result
 * never rests on colour alone.
 */

/** What a check found. */
export type CheckResult = 'passed' | 'failed' | 'unchecked';

const SIGNS: Record<CheckResult, string> = { passed: '✓', failed: '✕', unchecked: '?' };

/** Props of {@link Mark}. */
export interface MarkProps {
  /** What the check found. */
  result: CheckResult;
}

/**
 * Draws the sign. The words beside it carry the meaning for assistive tools.
 *
 * @param props - The result.
 * @returns The sign.
 */
export function Mark({ result }: MarkProps) {
  return (
    <span className="wt-mark" aria-hidden="true">
      {SIGNS[result]}
    </span>
  );
}
