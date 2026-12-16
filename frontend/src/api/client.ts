import { urlWith, withBase } from '../app/paths';
import type { BatchAction, BatchResult, Catalog, Gallery, GalleryDetail, GalleryStatus, Job, Queue, Reader,
  Collection, CollectionItem, MaintenanceTask, PageResult, ReadingProgress, ReadingState, StorageStatus } from './types';

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export async function request<T>(path: string, { body, signal, keepalive }: { body?: Record<string, unknown>; signal?: AbortSignal; keepalive?: boolean } = {}) {
  const response = await fetch(withBase('/_nh-local/api' + path), {
    ...(body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
    signal, keepalive,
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
  advanced?: number;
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
  reader(id: string, page: string, signal: AbortSignal, entry?: string) {
    return request<Reader>(urlWith(`/catalog/g/${id}/${page}`, {entry}), { signal });
  },
  statuses(ids: string[], signal?: AbortSignal) {
    return request<{ galleries: Record<string, GalleryStatus> }>('/galleries/status', { body: { ids }, signal });
  },
  queue(signal?: AbortSignal) {
    return request<Queue>('/queue?logs=0', { signal });
  },
  reading(id: string) {
    return request<ReadingState>('/reading/' + id);
  },
  updateReading(id: string, body: Record<string, unknown>, keepalive = false) {
    return request<ReadingState>('/reading/' + id, { body, keepalive });
  },
  job(id: string) {
    return request<Job>('/jobs/' + id + '?logs=80');
  },
  savedSearches() {
    return request<{items: {id: number; name: string; query: string; sort: string}[]}>('/saved-searches');
  },
  saveSearch(body: Record<string, unknown>) {
    return request('/saved-searches', {body});
  },
  history(mode: string, page = 1) {
    return request<PageResult<ReadingProgress>>(urlWith('/reading', { mode, page }));
  },
  clearHistory() {
    return request('/reading', { body: { confirm: true } });
  },
  collections(page = 1, q = '', sort = '') {
    return request<PageResult<Collection>>(urlWith('/collections', { page, q, sort }));
  },
  collection(id: number, page: number, q: string, sort: string) {
    return request<PageResult<CollectionItem> & { collection: Pick<Collection, 'id' | 'name'> }>(
      urlWith('/collections/' + id, { page, q, sort }));
  },
  updateCollection(body: Record<string, unknown>) {
    return request<{ id?: number; ok?: boolean }>('/collections', { body });
  },
  storage() { return request<StorageStatus>('/storage'); },
  updateStorage(body: Record<string, unknown>) { return request('/storage', { body }); },
  maintenance() { return request<{ items: MaintenanceTask[] }>('/maintenance'); },
  maintenanceResults(run: number, page: number) {
    return request<PageResult<{id: string; reason: string}>>(urlWith('/maintenance', { run, page }));
  },
  pendingMetadata(page: number) {
    return request<PageResult<{id: string; title: string; error: string | null; retry_at: number | null}>>(
      urlWith('/maintenance', { kind: 'metadata', page }));
  },
  maintain(body: Record<string, unknown>) {
    return request<{ id?: number; ok?: boolean }>('/maintenance', { body });
  },
  controlJob(job: string, action: 'cancel' | 'retry') {
    return request('/queue/control', { body: { job, action } });
  },
  batch(action: BatchAction, ids: string[]) {
    return request<BatchResult>('/batch/' + action, { body: { ids } });
  },
};
