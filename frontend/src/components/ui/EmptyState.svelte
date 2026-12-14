<script lang="ts">
  import { LibraryBig } from 'lucide-svelte';
  let { title, detail }: { title: string; detail?: string } = $props();
</script>

<section class="empty">
  <LibraryBig size={27} />
  <h2>{title}</h2>
  {#if detail}<p>{detail}</p>{/if}
</section>

<style>
  .empty { display: grid; justify-items: center; gap: var(--space-2); padding: 64px var(--space-4); border-block: 1px solid var(--line); color: var(--muted); text-align: center; }
  h2 { color: var(--ink); }
  .empty :global(svg) { color: var(--brand); margin-bottom: var(--space-2); }
</style>
