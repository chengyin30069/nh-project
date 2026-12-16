import { SvelteMap } from 'svelte/reactivity';
import { api, invalidateCatalog } from '../api/client';
import type { BatchAction, GalleryStatus, Job, MaintenanceTask, Queue } from '../api/types';
import { withBase } from '../app/paths';
import { batchMessage } from './selection';

const states = new SvelteMap<string, GalleryStatus>();
export const downloads = $state({ queue: null as Queue | null, queueError: '', streaming: false, maintenance: null as MaintenanceTask[] | null, busy: false, libraryVersion: 0,
  toast: null as { text: string; error: boolean } | null });
let mutation = 0;
let statusRevision = 0;
let toastTimer: ReturnType<typeof setTimeout>;
let lastCatalogVersion: string | undefined;

function refreshCatalog() {
  invalidateCatalog();
  downloads.libraryVersion++;
}

function applyCatalogVersion(version: string | undefined) {
  if (version === undefined || version === lastCatalogVersion) return;
  const initial = lastCatalogVersion === undefined && version.endsWith('-0');
  lastCatalogVersion = version;
  if (!initial) refreshCatalog();
}

export const stateFor = (initial: GalleryStatus) => states.get(initial.id) ?? initial;

function update(list: GalleryStatus[]) {
  for (const state of list) {
    const previous = states.get(state.id);
    if (previous?.downloaded === state.downloaded && previous.status === state.status &&
        previous.job_id === state.job_id && previous.error === state.error) continue;
    states.delete(state.id);
    states.set(state.id, state);
  }
  while (states.size > 300) {
    const first = states.keys().next().value;
    if (first === undefined) break;
    states.delete(first);
  }
}

export async function refreshStatuses(ids: string[], signal: AbortSignal) {
  if (!ids.length || downloads.busy) return;
  const version = mutation;
  const revision = statusRevision;
  const result = await api.statuses(ids, signal);
  if (!signal.aborted && version === mutation && revision === statusRevision) update(Object.values(result.galleries));
}

let queueRequest = 0;

export async function refreshQueue(signal?: AbortSignal) {
  const sequence = ++queueRequest;
  try {
    const queue = await api.queue(signal);
    if (signal?.aborted || sequence !== queueRequest) return;
    applyCatalogVersion(queue.catalogVersion);
    downloads.queue = queue;
    downloads.queueError = '';
  } catch (error) {
    if (!signal?.aborted && sequence === queueRequest) downloads.queueError = String(error);
  }
}

type FeedUpdate = {
  catalogVersion?: string;
  queue?: Queue;
  queueChanges?: {jobs: Job[]; recent: string[]; counts: Queue['counts']};
  galleries?: Record<string, GalleryStatus>;
  maintenance?: MaintenanceTask[];
};

function applyFeed(data: FeedUpdate) {
  queueRequest++;
  downloads.queueError = '';
  applyCatalogVersion(data.catalogVersion);
  if (data.queue) downloads.queue = data.queue;
  const previous = downloads.queue;
  if (data.queueChanges && previous) {
    const {jobs, recent, counts} = data.queueChanges;
    const all = new Map([...previous.running, ...previous.queued, ...previous.recent].map(job => [job.job_id, job]));
    for (const job of jobs) all.set(job.job_id, job);
    const active = [...all.values()].filter(job => job.status === 'queued' || job.status === 'running');
    downloads.queue = {
      running: active.filter(job => job.status === 'running'),
      queued: active.filter(job => job.status === 'queued').sort((a,b) => a.created_at - b.created_at),
      recent: recent.flatMap(id => all.has(id) ? [all.get(id)!] : []),
      counts,
    };
  }
  if (data.maintenance) downloads.maintenance = data.maintenance;
  if (data.galleries && !downloads.busy) {
    statusRevision++;
    update(Object.values(data.galleries));
  }
}

export function statusPollDelay() {
  if (document.hidden) return 45000;
  const count = (downloads.queue?.counts.running ?? 0) + (downloads.queue?.counts.queued ?? 0);
  return downloads.streaming ? 60000 : count ? 3000 : 15000;
}

export function watchStatuses(ids: string[]) {
  if (!ids.length) return () => {};
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  let pending = false;
  async function sync() {
    clearTimeout(timer);
    if (!document.hidden && !pending) {
      pending = true;
      try {
        for (let index = 0; index < ids.length && !controller.signal.aborted; index += 100) {
          await refreshStatuses(ids.slice(index, index + 100), controller.signal);
        }
      } catch { /* The next poll can recover. */ }
      finally { pending = false; }
    }
    if (!controller.signal.aborted) timer = setTimeout(sync, statusPollDelay());
  }
  timer = setTimeout(sync, statusPollDelay());
  document.addEventListener('visibilitychange', sync);
  return () => {
    controller.abort();
    clearTimeout(timer);
    document.removeEventListener('visibilitychange', sync);
  };
}

export function watchEvents() {
  const controller = new AbortController();
  let stream: EventSource | undefined;
  let reconnect: ReturnType<typeof setTimeout>;
  let reconnectDelay = 1000;
  let timer: ReturnType<typeof setTimeout>;
  let pending = false;
  async function fallback() {
    clearTimeout(timer);
    if (downloads.streaming || pending || controller.signal.aborted) return;
    pending = true;
    await refreshQueue(controller.signal);
    pending = false;
    if (!downloads.streaming && !controller.signal.aborted) timer = setTimeout(fallback, statusPollDelay());
  }
  function event(message: MessageEvent<string>) {
    try {
      applyFeed(JSON.parse(message.data) as FeedUpdate);
      downloads.streaming = true;
      reconnectDelay = 1000;
      clearTimeout(timer);
    } catch {
      downloads.streaming = false;
      void fallback();
    }
  }

  function connect() {
    if (controller.signal.aborted || typeof EventSource === 'undefined') return;
    try {
      const source = new EventSource(withBase('/_nh-local/api/events'));
      stream = source;
      source.addEventListener('snapshot', event);
      source.addEventListener('delta', event);
      source.onerror = () => {
        downloads.streaming = false;
        void fallback();
        if (source.readyState === EventSource.CLOSED && !controller.signal.aborted) {
          reconnect = setTimeout(connect, reconnectDelay);
          reconnectDelay = Math.min(30000, reconnectDelay * 2);
        }
      };
    } catch { void fallback(); }
  }

  connect();
  timer = setTimeout(fallback, stream ? 1000 : 0);
  document.addEventListener('visibilitychange', fallback);
  return () => {
    controller.abort();
    clearTimeout(timer);
    clearTimeout(reconnect);
    stream?.close();
    downloads.streaming = false;
    document.removeEventListener('visibilitychange', fallback);
  };
}

export async function applyBatch(action: BatchAction, ids: string[]) {
  if (!ids.length || downloads.busy) return;
  downloads.busy = true;
  mutation++;
  clearTimeout(toastTimer);
  try {
    const result = await api.batch(action, ids);
    update(result.results.map(item => item.state));
    if (action === 'delete' && result.results.some(item => !item.state.downloaded)) refreshCatalog();
    else invalidateCatalog();
    downloads.toast = { text: batchMessage(result, action), error: result.counts.failed > 0 };
  } catch (error) {
    downloads.toast = { text: String(error), error: true };
  } finally {
    mutation++;
    downloads.busy = false;
    void refreshQueue();
    if (!downloads.toast?.error) toastTimer = setTimeout(() => downloads.toast = null, 5500);
  }
}
