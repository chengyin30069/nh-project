<script lang="ts">
  import { CheckCircle2, CircleAlert, X } from 'lucide-svelte';
  import IconButton from './IconButton.svelte';
  let { message, error, close }: { message: string; error: boolean; close: () => void } = $props();
</script>

<aside class="toast" data-error={error}>
  {#if error}<CircleAlert size={20} />{:else}<CheckCircle2 size={20} />{/if}
  <span role={error ? 'alert' : 'status'}>{message}</span>
  <IconButton label="Dismiss notification" onclick={close}><X size={16} /></IconButton>
</aside>

<style>
  .toast { position: fixed; z-index: var(--z-toast); right: var(--space-5); bottom: var(--space-5); display: flex; align-items: center; gap: var(--space-3); max-width: min(510px, calc(100vw - 32px)); padding: 8px 12px; background: var(--raised); border: 1px solid var(--line); border-radius: var(--radius-lg); box-shadow: var(--shadow); }
  .toast :global(> svg) { color: var(--success); flex-shrink: 0; }
  .toast[data-error="true"] :global(> svg) { color: var(--danger); }
  .toast span { overflow-wrap: anywhere; }
  @media (max-width: 600px) { .toast { right: var(--space-4); bottom: var(--space-4); } }
</style>
