import { urlWith, withBase } from '../app/paths';
import type { BatchAction, BatchResult, Catalog, Gallery, GalleryDetail, GalleryStatus, Queue, Reader } from './types';

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export async function request<T>(path: string, { body, signal }: { body?: Record<string, unknown>; signal?: AbortSignal } = {}) {
  const response = await fetch(withBase('/_nh-local/api' + path), {
    ...(body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
    signal,
    cache: 'no-store',
  });
  if (!response.ok) {
    const details: { error?: string } = await response.json().catch(() => ({}));
    throw new ApiError(details.error || `Request failed (HTTP ${response.status})`, response.status);
  }
  return await response.json() as T;
}

export interface CatalogParams {
  path: string;
  q?: string;
  sort?: string;
  page?: number;
  limit?: number;
}

export const catalogPath = (params: CatalogParams) => urlWith('/catalog', { ...params });

const cache = new Map<string, { data: Catalog; expiry: number }>();
let revision = 0;

export function invalidateCatalog() {
  cache.clear();
  revision++;
}

export const api = {
  async catalog(params: CatalogParams, signal: AbortSignal) {
    const key = catalogPath(params);
    const hit = cache.get(key);
    const requestedRevision = revision;
    if (hit && hit.expiry > Date.now()) return hit.data;
    const data = await request<Catalog>(key, { signal });
    if (requestedRevision === revision && !params.path.startsWith('/downloads/random') && !data.stale) {
      cache.delete(key);
      cache.set(key, { data, expiry: Date.now() + 15000 });
      if (cache.size > 24) {
        const oldest = cache.keys().next().value;
        if (oldest !== undefined) cache.delete(oldest);
      }
    }
    return data;
  },
  async updateUpstream(cookie: string, user_agent: string) {
    await request<{ ok: boolean }>('/settings/upstream', { body: { cookie, user_agent } });
    invalidateCatalog();
  },
  detail(id: string, signal: AbortSignal) {
    return request<GalleryDetail>('/catalog/g/' + id, { signal });
  },
  related(id: string, signal: AbortSignal) {
    return request<{ items: Gallery[] }>('/catalog/g/' + id + '/related', { signal });
  },
  reader(id: string, page: string, signal: AbortSignal) {
    return request<Reader>(`/catalog/g/${id}/${page}`, { signal });
  },
  statuses(ids: string[], signal?: AbortSignal) {
    return request<{ galleries: Record<string, GalleryStatus> }>('/galleries/status', { body: { ids }, signal });
  },
  queue(signal?: AbortSignal) {
    return request<Queue>('/queue', { signal });
  },
  batch(action: BatchAction, ids: string[]) {
    return request<BatchResult>('/batch/' + action, { body: { ids } });
  },
};
