import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, catalogPath, invalidateCatalog, request } from '../src/api/client';
import { classify, galleryUrl, isAppPath, withBase, withoutBase } from '../src/app/paths';

afterEach(() => {
  vi.unstubAllGlobals();
  invalidateCatalog();
});

describe('gallery routes', () => {
  it('honors prefix boundaries and keeps external images intact', () => {
    expect(withBase('/g/7/2/', '/nh')).toBe('/nh/g/7/2/');
    expect(withBase('https://t1.nhentai.net/a.jpg', '/nh')).toBe('https://t1.nhentai.net/a.jpg');
    expect(withBase('//t1.nhentai.net/a.jpg', '/nh')).toBe('//t1.nhentai.net/a.jpg');
    expect(withoutBase('/nh', '/nh')).toBe('/');
    expect(withoutBase('/nh/g/7/', '/nh')).toBe('/g/7/');
    expect(withoutBase('/nh-other/tracks/', '/nh')).toBeNull();
  });

  it('supports gallery, taxonomy, and search deep links', () => {
    expect(classify('/downloads/artist/alice/').taxonomy?.[2]).toBe('alice');
    expect(classify('/downloads/search').local).toBe(true);
    expect(classify(galleryUrl('9', '02')).gallery?.[2]).toBe('02');
    expect(isAppPath('/preview-media/9/2')).toBe(false);
    expect(isAppPath('/random/')).toBe(false);
  });

  it('encodes structured search without changing syntax', () => {
    const url = new URL(catalogPath({ path: '/downloads/search', q: 'artist:"Alice & Bob" 猫', sort: 'id', page: 2 }), 'http://localhost');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      path: '/downloads/search', q: 'artist:"Alice & Bob" 猫', sort: 'id', page: '2',
    });
  });
});

describe('API client', () => {
  it('forwards cancellation and reports the server error', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response('{"error":"Unavailable"}', { status: 502 }));
    vi.stubGlobal('fetch', fetcher);
    const { signal } = new AbortController();
    await expect(request('/catalog', { signal })).rejects.toMatchObject({ message: 'Unavailable', status: 502 });
    expect(fetcher).toHaveBeenCalledWith('/_nh-local/api/catalog', { signal, cache: 'no-store' });
  });

  it('sends a single JSON batch and retains partial failures', async () => {
    const data = { counts: { succeeded: 1, skipped: 0, failed: 1 }, results: [{ id: '9', outcome: 'failed' }] };
    const fetcher = vi.fn().mockResolvedValue(Response.json(data));
    vi.stubGlobal('fetch', fetcher);
    await expect(api.batch('delete', ['8', '9'])).resolves.toEqual(data);
    expect(fetcher).toHaveBeenCalledWith('/_nh-local/api/batch/delete', expect.objectContaining({
      method: 'POST', body: '{"ids":["8","9"]}',
    }));
  });

  it('caches repeated catalog requests and invalidates following a batch', async () => {
    const data = { page: 1, pages: 1, total: 0, items: [], entries: [] };
    const fetcher = vi.fn().mockImplementation(() => Promise.resolve(Response.json(data)));
    vi.stubGlobal('fetch', fetcher);
    const params = { path: '/downloads' };
    const { signal } = new AbortController();
    await api.catalog(params, signal);
    await api.catalog(params, signal);
    expect(fetcher).toHaveBeenCalledTimes(1);
    invalidateCatalog();
    await api.catalog(params, signal);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});
