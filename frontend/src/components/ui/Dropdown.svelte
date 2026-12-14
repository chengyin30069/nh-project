<script lang="ts">
  import type { Snippet } from 'svelte';
  import { ChevronDown } from 'lucide-svelte';
  let { label, children }: { label: string; children: Snippet } = $props();
  let details: HTMLDetailsElement;
</script>

<svelte:window onkeydown={event => { if (event.key === 'Escape' && details.open) details.open = false; }} />

<details bind:this={details}>
  <summary class="control">{label}<ChevronDown size={14} /></summary>
  <div class="options">{@render children()}</div>
</details>

<style>
  details { position: relative; }
  summary { list-style: none; justify-content: space-between; }
  summary::-webkit-details-marker { display: none; }
  .options { position: absolute; z-index: var(--z-menu); right: 0; top: calc(100% + 6px); display: grid; min-width: 11rem; padding: var(--space-2); background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); box-shadow: var(--shadow); }
</style>
