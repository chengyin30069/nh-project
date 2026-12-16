<script lang="ts">
  import type { Snippet } from 'svelte';
  let { text, children }: { text: string; children: Snippet } = $props();
</script>

<span class="tooltip">
  {@render children()}
  <span class="hint" aria-hidden="true">{text}</span>
</span>

<style>
  .tooltip { position: relative; display: inline-flex; }
  .hint { pointer-events: none; display: none; position: absolute; right: 0; top: calc(100% + 6px); z-index: var(--z-menu); background: var(--raised); color: var(--ink); white-space: nowrap; padding: 4px 8px; border-radius: var(--radius); border: 1px solid var(--line); font-size: var(--text-xs); }
  @media (hover: hover) { .tooltip:hover .hint, .tooltip:focus-within .hint { display: block; } }
</style>
