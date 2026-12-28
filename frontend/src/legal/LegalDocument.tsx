/**
 * The console's dressing for the shared legal page: its dates, its contact
 * address, its styling and the browser tab's title.
 */

import { LegalPage } from '@webbpulse/app-shell/legal';
import { useEffect, type ReactNode } from 'react';

import { LEGAL_CONTACT_EMAIL, LEGAL_EFFECTIVE_DATE, LEGAL_EFFECTIVE_DATE_ISO } from './facts';

/** Props of {@link LegalDocument}. */
export interface LegalDocumentProps {
  /** The page's heading. */
  title: string;
  /** What the page covers, in a line. */
  summary: string;
  /** The page's sections. */
  children: ReactNode;
}

/**
 * Renders a legal page and names it in the browser tab while it is open.
 *
 * @param props - The heading, the summary and the sections.
 * @returns The page.
 */
export function LegalDocument({ title, summary, children }: LegalDocumentProps) {
  useEffect(() => {
    const previous = document.title;
    document.title = `${title} | Waxtrail`;
    return () => {
      document.title = previous;
    };
  }, [title]);
  return (
    <LegalPage
      title={title}
      summary={summary}
      effectiveDate={LEGAL_EFFECTIVE_DATE}
      effectiveDateTime={LEGAL_EFFECTIVE_DATE_ISO}
      contactEmail={LEGAL_CONTACT_EMAIL}
      classNames={{ article: 'wt-legal', effectiveDate: 'wt-legal-date' }}
    >
      {children}
    </LegalPage>
  );
}
