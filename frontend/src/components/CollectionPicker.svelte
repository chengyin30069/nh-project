<script lang="ts">
  import { FolderPlus } from 'lucide-svelte';
  import { api } from '../api/client';
  import type { Collection, PageResult } from '../api/types';
  import { withBase } from '../app/paths';
  import Button from './ui/Button.svelte';
  import Select from './ui/Select.svelte';

  let { ids }: { ids: string[] } = $props();
  let open = $state(false);
  let collection = $state('');
  let page = $state(1);
  let choices = $state<PageResult<Collection>>();
  let error = $state('');
  let success = $state('');
  let busy = $state(false);

  $effect(() => {
    if (!open) return;
    const current = page;
    let cancelled = false;
    api.collections(current).then(data => {
      if (!cancelled) choices = data;
    }).catch(err => { if (!cancelled) error = String(err.message ?? err); });
    return () => { cancelled = true; };
  });

  async function change(action: 'add' | 'remove') {
    busy = true;
    error = success = '';
    try {
      for (let start = 0; start < ids.length; start += 100) {
        await api.updateCollection({ action, collection: Number(collection), ids: ids.slice(start, start + 100) });
      }
      success = action === 'add' ? 'Added to collection.' : 'Removed from collection.';
    } catch (err) {
      error = err instanceof Error ? err.message : 'Could not update collection.';
    } finally {
      busy = false;
    }
  }
</script>

<div class="picker">
  <Button aria-expanded={open} disabled={!ids.length} onclick={() => { open = !open; error = success = ''; }}>
    <FolderPlus size={16} /> Collections
  </Button>
  {#if open}
    <div class="choices">
      {#if choices?.items.length}
        <Select label="Choose a collection" value={collection} onchange={event => collection = event.currentTarget.value}>
          <option value="">Choose a collection</option>
          {#each choices.items as option (option.id)}<option value={String(option.id)}>{option.name}</option>{/each}
        </Select>
        {#if choices.pages > 1}
          <Button disabled={page <= 1} onclick={() => { collection = ''; page--; }}>Previous list</Button>
          <Button disabled={page >= choices.pages} onclick={() => { collection = ''; page++; }}>Next list</Button>
        {/if}
        <Button disabled={!collection || !ids.length || busy} onclick={() => void change('add')}>Add</Button>
        <Button disabled={!collection || !ids.length || busy} onclick={() => void change('remove')}>Remove</Button>
      {:else if choices}<a href={withBase('/collections/')}>Create a collection</a>
      {:else if !error}<span role="status">Loading collections…</span>{/if}
      {#if error}<span role="alert">{error}</span>{/if}
      {#if success}<span role="status">{success}</span>{/if}
    </div>
  {/if}
</div>

<style>
  .picker, .choices { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); min-width: 0; }
  a { color: var(--brand); }
  [role='alert'] { color: var(--danger); }
</style>
