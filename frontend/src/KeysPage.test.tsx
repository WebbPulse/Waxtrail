import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { App } from './App';
import type { ApiKey } from './api/schemas';
import { describeCreator } from './components/keys';
import { createSampleFetch, SAMPLE_KEY_PREFIX, SAMPLE_KEYS } from './fixtures/sample-api';

/** The key the console is signed in with, which starts as the sample one does. */
const API_KEY = `${SAMPLE_KEY_PREFIX}_the_rest_of_the_key`;

type Fetch = typeof globalThis.fetch;

/** What to open the keys page with. */
interface Opening {
  /** The keys the tenant has. */
  keys?: readonly ApiKey[];
  /** Answers some requests itself, or returns null for the sample API. */
  answer?: (request: Request) => Response | Promise<Response> | null;
}

/**
 * Signs in and opens the keys page.
 *
 * @param opening - What to open it with.
 * @returns Every request made so far.
 */
function openKeys({ keys = SAMPLE_KEYS, answer = () => null }: Opening = {}): Request[] {
  const sample = createSampleFetch({ total: 3, apiKey: API_KEY, keys });
  const requests: Request[] = [];
  const fetch: Fetch = async (input, init) => {
    const request = new Request(input, init);
    requests.push(request.clone());
    return (await answer(request)) ?? sample(request);
  };
  render(
    <MemoryRouter initialEntries={['/keys']}>
      <App apiBaseUrl="http://api.test" fetch={fetch} />
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText(/API key/), { target: { value: API_KEY } });
  click('Open');
  return requests;
}

/**
 * Clicks a button.
 *
 * @param name - The button's name.
 */
function click(name: string): void {
  fireEvent.click(screen.getByRole('button', { name }));
}

/**
 * Finds a key's row once the list has loaded.
 *
 * @param name - The key's name.
 * @returns The row.
 */
async function rowOf(name: string): Promise<HTMLElement> {
  const list = await screen.findByRole('list', { name: 'API keys' });
  const row = within(list)
    .getAllByRole('listitem')
    .find((item) => item.textContent.startsWith(name));
  if (!row) {
    throw new Error(`No row for ${name}.`);
  }
  return row;
}

/** Opens the create dialog and names the key. */
async function startCreating(name: string): Promise<void> {
  fireEvent.click(await screen.findByRole('button', { name: 'Create key' }));
  const dialog = screen.getByRole('dialog');
  fireEvent.change(within(dialog).getByLabelText(/Name/), { target: { value: name } });
}

/** Submits the create dialog. */
function submitCreate(): void {
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Create key' }));
}

/**
 * Answers an API error.
 *
 * @param status - The status.
 * @returns The response.
 */
function refuse(status: number): Response {
  return Response.json({ detail: { message: 'No.', error_code: 'NO' } }, { status });
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});

describe('the key list', () => {
  it('counts the keys and shows working ones first', async () => {
    openKeys();
    await rowOf('Production ingest');
    expect(screen.getByText('3 active of 4')).toBeTruthy();
    const rows = within(screen.getByRole('list', { name: 'API keys' })).getAllByRole('listitem');
    expect(rows.at(-1)?.textContent).toContain('Revoked');
  });

  it('reads every page before it gives a total', async () => {
    openKeys({
      answer: (request) => {
        const url = new URL(request.url);
        if (url.pathname !== '/v1/api-keys') {
          return null;
        }
        return url.searchParams.get('cursor') === 'two'
          ? Response.json({ items: SAMPLE_KEYS.slice(2), next_cursor: null })
          : Response.json({ items: SAMPLE_KEYS.slice(0, 2), next_cursor: 'two' });
      },
    });
    expect(await screen.findByText('3 active of 4')).toBeTruthy();
  });

  it('offers no changes on a key that has stopped working', async () => {
    openKeys();
    expect(within(await rowOf('Old ingest')).queryByRole('button')).toBeNull();
  });

  it('says who created each key', async () => {
    openKeys();
    expect((await rowOf('Production ingest')).textContent).toContain('by key Console admin');
    expect((await rowOf('Console admin')).textContent).toContain(
      'by person 01MAVSAMPLEPERSON000000001',
    );
    expect((await rowOf('Old ingest')).textContent).toContain('by an unrecorded creator');
  });

  it.each([
    ['user:me', 'by you'],
    ['user:someone', 'by person someone'],
    ['svc-01MAVSAMPLETENANT', 'by Waxtrail'],
    ['key_deleted', 'by key key_deleted'],
    ['', 'by an unrecorded creator'],
    [undefined, 'by an unrecorded creator'],
  ])('reads the creator %s as "%s"', (created_by, words) => {
    const [key] = SAMPLE_KEYS;
    expect(describeCreator({ ...key!, created_by }, SAMPLE_KEYS, 'user:me')).toBe(words);
  });

  it('marks the key the reader is signed in with', async () => {
    openKeys();
    expect((await rowOf('Console admin')).textContent).toContain('Signed in with this key');
    expect((await rowOf('Production ingest')).textContent).not.toContain('Signed in');
  });

  it('says which scope is missing and hides every action', async () => {
    openKeys({
      answer: (request) => (request.url.includes('/v1/api-keys') ? refuse(403) : null),
    });
    expect(await screen.findByText('This key cannot manage API keys')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Create key' })).toBeNull();
    expect(screen.queryByRole('list', { name: 'API keys' })).toBeNull();
  });
});

describe('creating a key', () => {
  it('asks for the least scope by default and sends what was chosen', async () => {
    const requests = openKeys();
    await startCreating('Billing service');
    submitCreate();
    await screen.findByText('Copy your new key');
    const post = requests.find((request) => request.method === 'POST');
    expect(await post?.json()).toEqual({
      name: 'Billing service',
      scopes: ['events:write'],
      expires_at: null,
    });
  });

  it('shows the secret once, and Escape cannot lose it', async () => {
    openKeys();
    await startCreating('Billing service');
    submitCreate();
    const secret = await screen.findByText(/made_up_secret/);
    fireEvent.keyDown(secret, { key: 'Escape' });
    expect(screen.getByText(/made_up_secret/)).toBeTruthy();
    click('I have stored it');
    expect(screen.queryByText(/made_up_secret/)).toBeNull();
    await rowOf('Billing service');
    expect(document.body.textContent).not.toContain('made_up_secret');
  });

  it('keeps the secret out of storage, the address and the log', async () => {
    const logs = (['log', 'warn', 'error', 'info', 'debug'] as const).map((level) =>
      vi.spyOn(console, level),
    );
    openKeys();
    await startCreating('Billing service');
    submitCreate();
    await screen.findByText(/made_up_secret/);
    const kept = JSON.stringify([
      { ...localStorage },
      { ...sessionStorage },
      location.href,
      logs.map((log) => log.mock.calls),
    ]);
    expect(kept).not.toContain('made_up_secret');
  });

  it('offers only the scopes the reader holds', async () => {
    const keys = SAMPLE_KEYS.map((key) =>
      key.prefix === SAMPLE_KEY_PREFIX ? { ...key, scopes: ['events:read', 'org:manage'] } : key,
    );
    openKeys({ keys });
    await startCreating('Reader');
    expect(screen.queryByRole('checkbox', { name: 'events:write' })).toBeNull();
    expect(screen.getByRole('checkbox', { name: 'events:read' })).toBeTruthy();
  });

  it('refuses a key without a scope', async () => {
    const requests = openKeys();
    await startCreating('Nothing');
    fireEvent.click(screen.getByRole('checkbox', { name: 'events:write' }));
    submitCreate();
    expect(await screen.findByText('Choose at least one scope.')).toBeTruthy();
    expect(requests.some((request) => request.method === 'POST')).toBe(false);
  });

  it('warns that a key may exist when no answer came back', async () => {
    openKeys({
      answer: (request) =>
        request.method === 'POST' ? Promise.reject(new TypeError('Failed to fetch')) : null,
    });
    await startCreating('Lost');
    submitCreate();
    expect(await screen.findByText(/the key may exist without its secret/)).toBeTruthy();
  });
});

describe('rotating a key', () => {
  it('keeps the new secret on screen and sends the grace period', async () => {
    const requests = openKeys();
    fireEvent.click(within(await rowOf('Production ingest')).getByText('Rotate'));
    click('Rotate key');
    await screen.findByText(/made_up_secret/);
    await waitFor(() => {
      expect(screen.queryByText('Rotate Production ingest?')).toBeNull();
    });
    expect(screen.getByText(/made_up_secret/)).toBeTruthy();
    const post = requests.find((request) => request.method === 'POST');
    expect(post?.url).toContain('/v1/api-keys/key_ingest/rotate');
    expect(await post?.json()).toEqual({ grace_seconds: 86400 });
  });

  it('explains a key that was already rotated', async () => {
    openKeys({ answer: (request) => (request.method === 'POST' ? refuse(409) : null) });
    fireEvent.click(within(await rowOf('Production ingest')).getByText('Rotate'));
    click('Rotate key');
    expect(await screen.findByText(/already rotated/)).toBeTruthy();
  });
});

describe('revoking a key', () => {
  it('warns about the keys it created, then shows it revoked', async () => {
    openKeys();
    fireEvent.click(within(await rowOf('Production ingest')).getByText('Revoke'));
    expect(screen.getByText(/Every key created with it is revoked too/)).toBeTruthy();
    expect(screen.queryByText(/signs you out/)).toBeNull();
    click('Revoke key');
    expect(await screen.findByText('2 active of 4')).toBeTruthy();
    expect(screen.queryByText('Revoke Production ingest?')).toBeNull();
  });

  it('warns the reader about revoking their own key', async () => {
    openKeys();
    fireEvent.click(within(await rowOf('Console admin')).getByText('Revoke'));
    expect(screen.getByText(/signs you out/)).toBeTruthy();
  });

  it('changes nothing when the reader backs out', async () => {
    const requests = openKeys();
    fireEvent.click(within(await rowOf('Production ingest')).getByText('Revoke'));
    click('Cancel');
    expect(requests.some((request) => request.method === 'DELETE')).toBe(false);
  });
});
