/**
 * The address of a mailed link, taken out of the browser's address bar.
 */

import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';

/**
 * Keeps the address a mailed link opened, and removes its token from the
 * address bar and the history before anything else can read or record it.
 *
 * @returns The path and search the page was opened with.
 */
export function useMailedLink(): string {
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const [link] = useState(`${pathname}${search}`);
  useEffect(() => {
    if (search !== '') {
      void navigate(pathname, { replace: true });
    }
  }, [navigate, pathname, search]);
  return link;
}
