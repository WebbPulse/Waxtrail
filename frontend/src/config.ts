/**
 * The console's runtime configuration, read once from the Vite environment.
 */

import { loadAppConfig, type AppConfig, type ViteEnv } from '@webbpulse/config';

/** The API a local dev server talks to when `VITE_API_BASE_URL` is unset. */
export const LOCAL_API_BASE_URL = 'http://localhost:8000';

/**
 * Reads and validates the console's configuration.
 *
 * @param env - The Vite environment bag.
 * @returns The configuration.
 * @throws ConfigError When a variable is malformed.
 */
export function loadConsoleConfig(env: ViteEnv): AppConfig {
  return loadAppConfig(env, { defaultApiBaseUrl: LOCAL_API_BASE_URL, defaultAppName: 'Waxtrail' });
}
