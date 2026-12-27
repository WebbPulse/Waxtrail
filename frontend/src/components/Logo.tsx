/** The product's mark and name, in one place so a rebrand changes only this. */

/**
 * Shows a placeholder mark beside the name, until the brand is chosen (AUDIT-96).
 *
 * @returns The logo.
 */
export function Logo() {
  return (
    <>
      <img src="/favicon.svg" alt="" width="24" height="24" />
      Waxtrail
    </>
  );
}
