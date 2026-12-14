import type { BatchAction, BatchResult, GalleryStatus } from '../api/types';

export interface Point { x: number; y: number }
export interface Box { left: number; top: number; right: number; bottom: number }

export function rectangle(from: Point, to: Point): Box {
  return {
    left: Math.min(from.x, to.x), right: Math.max(from.x, to.x),
    top: Math.min(from.y, to.y), bottom: Math.max(from.y, to.y),
  };
}

export function intersects(a: Box, b: Box) {
  return a.left <= b.right && a.right >= b.left && a.top <= b.bottom && a.bottom >= b.top;
}

export function selectedIds(cards: { id: string; box: Box }[], box: Box) {
  return new Set(cards.filter(card => intersects(card.box, box)).map(card => card.id));
}

export function canAct(action: BatchAction, state: GalleryStatus) {
  if (state.status === 'queued' || state.status === 'running') return false;
  return action === 'download' ? !state.downloaded : state.downloaded;
}

export function eligible(states: GalleryStatus[], action: BatchAction) {
  return [...new Set(states.filter(state => canAct(action, state)).map(state => state.id))];
}

export function batchMessage(result: BatchResult, action: BatchAction) {
  const { succeeded, skipped, failed } = result.counts;
  const verb = action === 'download' ? 'queued' : 'deleted';
  const errors = result.results.filter(item => item.outcome === 'failed').map(item => '#' + item.id);
  return `${succeeded} ${verb} · ${skipped} skipped · ${failed} failed${errors.length ? ' (' + errors.join(', ') + ')' : ''}`;
}
