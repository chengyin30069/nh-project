import { SvelteMap } from 'svelte/reactivity';
import { api, invalidateCatalog } from '../api/client';
import type { BatchAction, GalleryStatus, Queue } from '../api/types';
import { batchMessage } from './selection';

const states = new SvelteMap<string, GalleryStatus>();
export const downloads = $state({ queue: null as Queue | null, queueError: '', busy: false, deletionVersion: 0,
  toast: null as { text: string; error: boolean } | null });
let mutation = 0;
let toastTimer: ReturnType<typeof setTimeout>;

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
  const result = await api.statuses(ids, signal);
  if (!signal.aborted && version === mutation) update(Object.values(result.galleries));
}

let queueRequest = 0;

export async function refreshQueue(signal?: AbortSignal) {
  const sequence = ++queueRequest;
  try {
    const queue = await api.queue(signal);
    if (signal?.aborted || sequence !== queueRequest) return;
    downloads.queue = queue;
    downloads.queueError = '';
  } catch (error) {
    if (!signal?.aborted && sequence === queueRequest) downloads.queueError = String(error);
  }
}

export async function applyBatch(action: BatchAction, ids: string[]) {
  if (!ids.length || downloads.busy) return;
  downloads.busy = true;
  mutation++;
  clearTimeout(toastTimer);
  try {
    const result = await api.batch(action, ids);
    update(result.results.map(item => item.state));
    invalidateCatalog();
    if (action === 'delete' && result.results.some(item => !item.state.downloaded)) downloads.deletionVersion++;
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
