/**
 * The console's theme choice, kept in the browser and shared by every page.
 */

import { createThemeStore } from '@webbpulse/app-shell/theme';

/** Holds the chosen theme and paints it on the document. */
export const themeStore = createThemeStore({
  storageKey: 'waxtrail-theme',
  defaultPreference: 'system',
  themeColor: { light: '#f4f3f6', dark: '#17131b' },
});
