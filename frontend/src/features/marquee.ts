import { rectangle, selectedIds } from './selection';
import type { Box, Point } from './selection';

interface MarqueeOptions {
  enabled: boolean;
  update: (ids: Set<string>, box: Box) => void;
  complete: () => void;
  cancel: () => void;
}

const controls = 'button:not([data-marquee-cover]),input,select,textarea,label,summary,[role="button"],[contenteditable="true"]';
const threshold = 6;
const edge = 56;

export function marquee(node: HTMLElement, options: MarqueeOptions) {
  let anchor: Point;
  let cursor: Point;
  let origin: Point;
  let pointer: number | null = null;
  let dragging = false;
  let suppressClick = false;
  let frame = 0;
  let dirty = true;
  let topBoundary = edge;
  let cards: { id: string; box: Box }[] = [];

  function point(event: PointerEvent): Point {
    return { x: event.clientX, y: event.clientY };
  }

  function documentPoint(position: Point): Point {
    return { x: position.x + window.scrollX, y: position.y + window.scrollY };
  }

  function measure() {
    cards = Array.from(node.querySelectorAll<HTMLElement>('[data-gallery-id]'), card => {
      const bounds = card.getBoundingClientRect();
      return {
        id: card.dataset.galleryId ?? '',
        box: {
          left: bounds.left + window.scrollX, right: bounds.right + window.scrollX,
          top: bounds.top + window.scrollY, bottom: bounds.bottom + window.scrollY,
        },
      };
    });
    dirty = false;
  }

  function render() {
    if (dirty) measure();
    const box = rectangle(anchor, documentPoint(cursor));
    options.update(selectedIds(cards, box), {
      left: box.left - window.scrollX, right: box.right - window.scrollX,
      top: box.top - window.scrollY, bottom: box.bottom - window.scrollY,
    });
  }

  function schedule() {
    if (!dragging || frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      const bottom = window.innerHeight - edge;
      const speed = cursor.y < topBoundary ? -Math.min(26, (topBoundary - cursor.y) / 2)
        : cursor.y > bottom ? Math.min(26, (cursor.y - bottom) / 2) : 0;
      const scroll = window.scrollY;
      if (speed) window.scrollBy(0, speed);
      render();
      if (scroll !== window.scrollY) schedule();
    });
  }

  function down(event: PointerEvent) {
    if (!options.enabled || pointer !== null || event.pointerType !== 'mouse' || !event.isPrimary || event.button !== 0 ||
        event.ctrlKey || event.metaKey || event.altKey || event.shiftKey ||
        !(event.target instanceof Element) || event.target.closest(controls)) return;
    if (!node.contains(event.target)) {
      const { top, bottom, left, right } = node.getBoundingClientRect();
      if (event.clientY < top || event.clientY >= bottom || (event.clientX >= left && event.clientX < right) ||
          event.clientX >= document.documentElement.clientWidth || event.target.closest('a,header,nav,dialog')) return;
    }
    suppressClick = false;
    pointer = event.pointerId;
    origin = cursor = point(event);
    anchor = documentPoint(origin);
    dirty = true;
    topBoundary = Math.max(edge, parseFloat(getComputedStyle(node).getPropertyValue('--header-height')) || 0);
  }

  function move(event: PointerEvent) {
    if (event.pointerId !== pointer) return;
    cursor = point(event);
    if (!dragging) {
      if (Math.hypot(origin.x - cursor.x, origin.y - cursor.y) < threshold) return;
      dragging = true;
      node.dataset.marqueeActive = 'true';
      node.setPointerCapture(event.pointerId);
      window.getSelection()?.removeAllRanges();
    }
    if (event.cancelable) event.preventDefault();
    schedule();
  }

  function reset() {
    const previous = pointer;
    pointer = null;
    dragging = false;
    delete node.dataset.marqueeActive;
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    if (previous !== null && node.hasPointerCapture(previous)) node.releasePointerCapture(previous);
  }

  function up(event: PointerEvent) {
    if (event.pointerId !== pointer) return;
    const completed = dragging;
    if (completed) {
      cursor = point(event);
      render();
      suppressClick = true;
      setTimeout(() => { suppressClick = false; }, 0);
    }
    reset();
    if (completed) options.complete();
  }

  function cancel(event: Event) {
    if (pointer === null || (event instanceof PointerEvent && event.pointerId !== pointer)) return;
    const active = dragging;
    reset();
    if (active) options.cancel();
  }

  function key(event: KeyboardEvent) {
    if (event.key === 'Escape') cancel(event);
  }

  function click(event: MouseEvent) {
    if (!suppressClick) return;
    suppressClick = false;
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  function nativeDrag(event: DragEvent) {
    if (pointer !== null) event.preventDefault();
  }

  const listeners = new AbortController();
  const { signal } = listeners;
  const observer = new ResizeObserver(() => {
    dirty = true;
    schedule();
  });
  observer.observe(node);
  window.addEventListener('pointerdown', down, { signal });
  node.addEventListener('lostpointercapture', cancel, { signal });
  node.addEventListener('dragstart', nativeDrag, { signal });
  window.addEventListener('pointermove', move, { signal });
  window.addEventListener('pointerup', up, { signal });
  window.addEventListener('pointercancel', cancel, { signal });
  window.addEventListener('blur', cancel, { signal });
  window.addEventListener('keydown', key, { signal });
  window.addEventListener('scroll', schedule, { signal, passive: true });
  window.addEventListener('click', click, { signal, capture: true });
  return {
    update(next: MarqueeOptions) {
      options = next;
      if (!options.enabled) reset();
    },
    destroy() { listeners.abort(); observer.disconnect(); reset(); },
  };
}
