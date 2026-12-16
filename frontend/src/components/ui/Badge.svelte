<script lang="ts">
  import type { Snippet } from 'svelte';
  let { children, tone = 'neutral' }: { children: Snippet; tone?: 'neutral' | 'success' | 'warning' | 'danger' | 'violet' } = $props();
</script>

<span class="badge" data-tone={tone}>{@render children()}</span>

<style>
  .badge { display: inline-flex; align-items: center; gap: var(--space-1); max-width: 100%; border-radius: 4px; padding: 3px 6px; color: var(--muted); background: var(--raised); font-weight: 660; font-size: var(--text-xs); line-height: 1.2; }
  [data-tone="success"] { background: #14352f; color: var(--success); }
  [data-tone="warning"] { background: #372c20; color: var(--warning); }
  [data-tone="danger"] { background: var(--danger-surface); color: var(--danger); }
  [data-tone="violet"] { background: #2c2540; color: var(--violet); }
</style>
