import { describe, expect, it } from 'vitest';
import type { GalleryStatus } from '../src/api/types';
import { batchMessage, eligible, intersects, rectangle, selectedIds } from '../src/features/selection';

describe('marquee geometry', () => {
  const a = { x: 1, y: 10 };
  const b = { x: 20, y: 30 };

  it('normalizes all four drag directions', () => {
    const box = { left: 1, top: 10, right: 20, bottom: 30 };
    expect(rectangle(a, b)).toEqual(box);
    expect(rectangle(b, a)).toEqual(box);
    expect(rectangle({ x: 1, y: 30 }, { x: 20, y: 10 })).toEqual(box);
    expect(rectangle({ x: 20, y: 10 }, { x: 1, y: 30 })).toEqual(box);
  });

  it('includes edge intersections, deduplicates gallery IDs and drops cards outside the new area', () => {
    const box = rectangle(a, b);
    const touches = { top: 30, left: 20, bottom: 40, right: 25 };
    const missed = { ...touches, top: 31 };
    expect(intersects(box, touches)).toBe(true);
    expect(intersects(box, missed)).toBe(false);
    const tiles = [{ id: '9', box: touches }, { id: '9', box }, { id: '10', box: missed }];
    expect(selectedIds(tiles, box)).toEqual(new Set(['9']));
    expect(selectedIds(tiles, missed)).toEqual(new Set(['9', '10']));
    expect(selectedIds(tiles, { ...missed, top: 45, bottom: 50 })).toEqual(new Set());
  });
});

describe('batch eligibility', () => {
  const state = (id: string, downloaded = false, status: GalleryStatus['status'] = null): GalleryStatus =>
    ({ id, downloaded, status, job_id: null, error: null });

  it('allows retries but excludes active jobs and downloaded galleries from download', () => {
    const states = [state('1', true), state('2'), state('3', false, 'queued'), state('4', false, 'running'),
      state('5', false, 'failed'), state('6', true, 'running'), state('2')];
    expect(eligible(states, 'download')).toEqual(['2', '5']);
    expect(eligible(states, 'delete')).toEqual(['1']);
  });

  it('includes counts and identifiable failures in the partial result', () => {
    const message = batchMessage({
      counts: { succeeded: 4, skipped: 1, failed: 1 },
      results: [{ id: '5', outcome: 'failed', error: 'test', state: state('5', true) }],
    }, 'delete');
    expect(message).toBe('4 deleted · 1 skipped · 1 failed (#5)');
  });
});
