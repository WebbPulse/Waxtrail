/**
 * One form's request: whether it is in flight and why the last one failed.
 */

import { useState } from 'react';

/** A form's request. */
export interface Submission {
  /** True while the request is in flight. */
  busy: boolean;
  /** Why the last request failed, or null. */
  problem: string | null;
  /** Runs a request that resolves to a problem, or to null when it worked. */
  submit: (work: () => Promise<string | null>) => Promise<void>;
}

/**
 * Tracks a form's request.
 *
 * @param explainFailure - Words an error the request threw.
 * @returns The request's state and the function that runs one.
 */
export function useSubmission(explainFailure: (error: unknown) => string): Submission {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  /**
   * Runs a request.
   *
   * @param work - The request.
   */
  async function submit(work: () => Promise<string | null>): Promise<void> {
    setBusy(true);
    setProblem(null);
    try {
      setProblem(await work());
    } catch (error) {
      setProblem(explainFailure(error));
    }
    setBusy(false);
  }

  return { busy, problem, submit };
}
