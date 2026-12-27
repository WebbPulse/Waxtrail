/**
 * The console's runtime configuration, read once from the Vite environment.
 */

import { loadAppConfig, type AppConfig, type ViteEnv } from '@webbpulse/config';

/** The API a dev server talks to when `VITE_API_BASE_URL` is unset. */
export const LOCAL_API_BASE_URL = 'http://localhost:8000';

/**
 * Reads and validates the console's configuration. A build calls the API on the
 * origin that serves it; a dev server calls the local API.
 *
 * @param env - The Vite environment bag.
 * @returns The configuration.
 * @throws ConfigError When a variable is malformed.
 */
export function loadConsoleConfig(env: ViteEnv): AppConfig {
  const defaultApiBaseUrl = import.meta.env.DEV ? LOCAL_API_BASE_URL : window.location.origin;
  return loadAppConfig(env, { defaultApiBaseUrl, defaultAppName: 'Waxtrail' });
}
