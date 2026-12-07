// Tests for the token hand-off that makes the bundled web UI work under `hachi serve`.
// The CLI opens the page at `#token=<token>`; the client stores that token for the tab,
// removes the fragment from the address bar, and sends the bearer header on every call.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { apiGet, authHeaders, captureTokenFromUrlHash } from './client';

const TOKEN_FRAGMENT = '#token=tab-token';

beforeEach(() => {
  sessionStorage.clear();
  window.history.replaceState(null, '', '/');
});

afterEach(() => {
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.resetModules();
});

describe('captureTokenFromUrlHash', () => {
  it('stores the token and sends it as a bearer header', () => {
    window.history.replaceState(null, '', `/${TOKEN_FRAGMENT}`);

    captureTokenFromUrlHash();

    expect(sessionStorage.length).toBe(1);
    expect(authHeaders()).toEqual({ Authorization: 'Bearer tab-token' });
  });

  it('removes the fragment and keeps the path and query string', () => {
    window.history.replaceState(null, '', `/conversation?session=abc${TOKEN_FRAGMENT}`);

    captureTokenFromUrlHash();

    expect(window.location.pathname).toBe('/conversation');
    expect(window.location.search).toBe('?session=abc');
    expect(window.location.hash).toBe('');
    expect(window.location.href).not.toContain('tab-token');
  });

  it('keeps the token after the fragment is gone', () => {
    window.history.replaceState(null, '', `/${TOKEN_FRAGMENT}`);
    captureTokenFromUrlHash();

    // A refresh of the same tab has no fragment, so the token must come from storage.
    window.history.replaceState(null, '', '/');
    captureTokenFromUrlHash();

    expect(authHeaders()).toEqual({ Authorization: 'Bearer tab-token' });
  });

  it('captures nothing when the fragment holds no token', () => {
    window.history.replaceState(null, '', '/#section');

    captureTokenFromUrlHash();

    expect(sessionStorage.length).toBe(0);
    expect(window.location.hash).toBe('#section');
  });

  it('leaves an explicit Authorization header alone', () => {
    window.history.replaceState(null, '', `/${TOKEN_FRAGMENT}`);
    captureTokenFromUrlHash();

    expect(authHeaders({ Authorization: 'Bearer other' })).toEqual({
      Authorization: 'Bearer other',
    });
  });
});

describe('API requests', () => {
  it('carry the captured token in the Authorization header', async () => {
    window.history.replaceState(null, '', `/${TOKEN_FRAGMENT}`);
    captureTokenFromUrlHash();
    const fetchMock = vi.fn(async () => new Response('{"ok":true}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    await apiGet('/config');

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/config',
      expect.objectContaining({ headers: { Authorization: 'Bearer tab-token' } }),
    );
  });

  it('fall back to the build-time token when the page holds none', async () => {
    vi.stubEnv('VITE_HACHI_TOKEN', 'build-token');
    vi.resetModules();

    const client = await import('./client');

    expect(client.authHeaders()).toEqual({ Authorization: 'Bearer build-token' });
  });
});
