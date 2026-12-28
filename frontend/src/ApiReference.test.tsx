import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import published from '../public/openapi.json?raw';
import { App } from './App';
import { createSampleFetch } from './fixtures/sample-api';
import { ReferenceSchema, sections } from './reference/schema';

/** The key the sample API accepts. */
const API_KEY = 'wax_read_only_test_key';

/**
 * Opens the console without signing in.
 *
 * @param path - The address to open.
 * @param answer - What the site serves as the reference.
 * @returns The site's transport and the API's.
 */
function open(path: string, answer: () => Response = () => new Response(published)) {
  const site = vi.fn<typeof fetch>(() => Promise.resolve(answer()));
  vi.stubGlobal('fetch', site);
  const api = vi.fn(createSampleFetch({ total: 3, apiKey: API_KEY }));
  render(
    <MemoryRouter initialEntries={[path]}>
      <App apiBaseUrl="http://api.test" fetch={api} />
    </MemoryRouter>,
  );
  return { site, api };
}

/**
 * Finds one route's entry.
 *
 * @param name - The route's heading.
 * @returns Queries inside it.
 */
async function entry(name: string) {
  return within(await screen.findByRole('article', { name }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('the API reference', () => {
  it('shows every published route to a reader who is not signed in', async () => {
    const { site, api } = open('/reference');
    const reference = ReferenceSchema.parse(JSON.parse(published));
    const routes = sections(reference).flatMap((section) => section.routes);

    expect(await screen.findAllByRole('article')).toHaveLength(routes.length);
    expect(new Set(routes.map(({ id }) => id)).size).toBe(routes.length);
    for (const { path, method, operation } of routes) {
      const article = await entry(operation.summary);
      expect(article.getByText(method)).toBeTruthy();
      expect(article.getByText(path, { exact: false, selector: 'code' })).toBeTruthy();
    }
    expect(site).toHaveBeenCalledTimes(1);
    expect(api).not.toHaveBeenCalled();
  });

  it('shows a route’s scope, fields, limits and errors', async () => {
    open('/reference');
    const record = await entry('Record events');

    expect(record.getByText(/^Needs a key with/).textContent).toBe(
      'Needs a key with events:write.',
    );
    expect(record.getByText('1 to 100 items')).toBeTruthy();
    expect(record.getAllByText('organization_id').length).toBeGreaterThan(0);
    expect(record.getByText('413')).toBeTruthy();
    expect(record.getByText('The body is over 1 MiB.')).toBeTruthy();
    expect((await entry('Get a token for a workload')).getByText('Needs no key.')).toBeTruthy();
    expect(
      (await entry('Describe your key')).getByText('Any working key can call this.'),
    ).toBeTruthy();
  });

  it('links each route from the contents', async () => {
    open('/reference');
    const contents = within(await screen.findByRole('navigation', { name: 'API reference' }));
    for (const link of contents.getAllByRole('link')) {
      const id = link.getAttribute('href')?.slice(1) ?? '';
      expect(document.getElementById(id)?.tagName).toBe('ARTICLE');
    }
  });

  it('offers another try when the site answers with something else', async () => {
    let answer = new Response('<!doctype html><title>Waxtrail</title>');
    const { site } = open('/reference', () => answer);
    expect(await screen.findByText('The API reference could not be loaded.')).toBeTruthy();
    expect(screen.queryByRole('article')).toBeNull();

    answer = new Response(published);
    fireEvent.click(screen.getByRole('button', { name: /again|retry/i }));

    expect((await screen.findAllByRole('article')).length).toBeGreaterThan(0);
    expect(site).toHaveBeenCalledTimes(2);
  });

  it('is linked from sign-in, and leaves the rest of the console behind it', async () => {
    open('/keys');
    expect(screen.getByLabelText(/API key/)).toBeTruthy();
    fireEvent.click(screen.getByRole('link', { name: 'Read the API reference' }));
    expect(await screen.findByRole('heading', { name: 'API reference' })).toBeTruthy();
    fireEvent.click(screen.getByRole('link', { name: /Waxtrail/ }));
    expect(screen.getByLabelText(/API key/)).toBeTruthy();
  });

  it('keeps the session of a reader who opens it from the keys page', async () => {
    open('/keys');
    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: API_KEY } });
    fireEvent.click(screen.getByRole('button', { name: 'Open' }));
    fireEvent.click(await screen.findByRole('link', { name: 'See what a key can call' }));
    await screen.findByRole('heading', { name: 'API reference' });
    fireEvent.click(screen.getByRole('link', { name: 'Keys' }));
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'API keys' })).toBeTruthy();
    });
  });
});
