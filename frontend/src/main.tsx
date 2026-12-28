/**
 * Browser entry point: mounts the console into the root element. Under
 * the dev server's fixtures mode it runs on made-up events and says so. No build
 * can turn that on: `__SAMPLE_DATA__` is fixed to false when Vite builds.
 */

import '@fontsource-variable/instrument-sans';
import '@fontsource-variable/jetbrains-mono';
import '@fontsource/libre-caslon-text/400.css';
import '@webbpulse/ui/styles.css';
import './theme.css';
import './styles.css';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';

import { App, type AppProps } from './App';
import { loadConsoleConfig } from './config';
import { themeStore } from './theme-store';

/**
 * Chooses the API the console talks to.
 *
 * @returns The configured API, or the sample one in fixtures mode.
 */
async function appProps(): Promise<AppProps> {
  const { apiBaseUrl } = loadConsoleConfig(import.meta.env);
  if (__SAMPLE_DATA__) {
    const { sampleFetch } = await import('./fixtures/sample-api');
    return { apiBaseUrl, fetch: sampleFetch, sampleData: true };
  }
  return { apiBaseUrl };
}

const container = document.getElementById('root');
if (container === null) {
  throw new Error('The #root element is missing from index.html.');
}

themeStore.apply();
const props = await appProps();
createRoot(container).render(
  <StrictMode>
    <BrowserRouter>
      <App {...props} />
    </BrowserRouter>
  </StrictMode>,
);
