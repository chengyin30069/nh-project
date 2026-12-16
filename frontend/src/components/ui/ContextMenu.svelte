<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { Point } from '../../features/selection';
  let { anchor, children, close }: { anchor: Point; children: Snippet; close: () => void } = $props();
  let menu: HTMLElement;
  let fitted = $state<Point | null>(null);

  function fit() {
    fitted = {
      x: Math.max(8, Math.min(anchor.x + 8, window.innerWidth - menu.offsetWidth - 8)),
      y: Math.max(8, Math.min(anchor.y + 8, window.innerHeight - menu.offsetHeight - 8)),
    };
  }

  $effect(() => {
    if (anchor && menu) {
      fit();
      menu.focus({ preventScroll: true });
    }
  });

  function outside(event: PointerEvent) {
    if (event.target instanceof Node && !menu.contains(event.target)) close();
  }

  function key(event: KeyboardEvent) {
    if (event.key === 'Escape') {
      event.preventDefault();
      close();
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    const choices = Array.from(menu.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'));
    if (!choices.length) return;
    const active = choices.findIndex(choice => choice === document.activeElement);
    const direction = event.key === 'ArrowDown' ? 1 : -1;
    choices[(active < 0 ? (direction > 0 ? 0 : choices.length - 1) :
      (active + direction + choices.length) % choices.length)]?.focus();
  }
</script>

<svelte:window onpointerdown={outside} onresize={fit} onkeydown={key} />

<section class="menu" aria-label="Batch actions" tabindex="-1" bind:this={menu}
  style:left={fitted ? fitted.x + 'px' : '8px'} style:top={fitted ? fitted.y + 'px' : '8px'}>
  {@render children()}
</section>

<style>
  .menu { position: fixed; z-index: var(--z-menu); width: min(264px, calc(100vw - 16px)); max-height: calc(100dvh - 16px); overflow-y: auto; padding: var(--space-2); background: var(--surface); border: 1px solid var(--line); box-shadow: var(--shadow); border-radius: var(--radius-lg); outline-offset: -2px; }
</style>
