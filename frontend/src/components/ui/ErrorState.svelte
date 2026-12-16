<script lang="ts">
  import { CircleAlert, RotateCw } from 'lucide-svelte';
  import Button from './Button.svelte';
  let { message, retry }: { message: string; retry?: () => void } = $props();
</script>

<div class="error" role="alert">
  <CircleAlert size={20} />
  <div><strong>Unable to load</strong><p>{message}</p></div>
  {#if retry}<Button onclick={retry}><RotateCw size={15} /> Retry</Button>{/if}
</div>

<style>
  .error { display: flex; flex-wrap: wrap; gap: var(--space-3); align-items: center; padding: var(--space-4); background: var(--danger-surface); color: var(--danger); border-radius: var(--radius); }
  .error div { flex: 1 1 180px; }
  p { color: var(--ink); overflow-wrap: anywhere; }
</style>
