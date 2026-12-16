<script lang="ts">
  import { api } from '../api/client';
  import { urlWith, withBase } from '../app/paths';
  import { navigate } from '../app/router.svelte';
  import Button from './ui/Button.svelte';
  import Input from './ui/Input.svelte';

  let { query, sort }: { query: string; sort: string } = $props();
  let expression = $derived(query);
  let name = $state('');
  let error = $state('');
  let saved = $state<{id: number; name: string; query: string; sort: string}[]>([]);
  let busy = $state(false);

  function target(q: string, order = sort) {
    return urlWith('/downloads/search/', {q, sort: order, advanced: 1});
  }

  async function reload() {
    try { saved = (await api.savedSearches()).items; }
    catch (err) { error = err instanceof Error ? err.message : 'Could not load saved searches.'; }
  }

  $effect(() => { void reload(); });

  async function save(body: Record<string, unknown>) {
    error = '';
    busy = true;
    try {
      await api.saveSearch(body);
      name = '';
      await reload();
    } catch (err) { error = err instanceof Error ? err.message : 'Could not update saved searches.'; }
    finally { busy = false; }
  }
</script>

<section aria-label="Advanced search">
  <form onsubmit={event => { event.preventDefault(); navigate(target(expression.trim())); }}>
    <Input aria-label="Search expression" placeholder={'"field notes" AND language:english'}
      value={expression} maxlength={300} oninput={event => expression = event.currentTarget.value} />
    <Button type="submit">Apply filters</Button>
  </form>
  <details>
    <summary>Search syntax</summary>
    <p>Use uppercase AND, OR, NOT and parentheses. Adjacent terms require all matches.</p>
    <p><code>language:japanese</code> <code>pages&gt;=20</code> <code>downloaded&gt;=2025-01-01</code>
      <code>reading:in-progress</code> <code>collection:"Field notes"</code></p>
  </details>
  <form onsubmit={event => { event.preventDefault(); void save({action:'save',name,query:expression,sort}); }}>
    <Input aria-label="Saved search name" placeholder="Saved search name" maxlength={80} required
      value={name} oninput={event => name = event.currentTarget.value} />
    <Button type="submit" disabled={busy || !name.trim() || !expression.trim()}>Save search</Button>
  </form>
  {#if saved.length}
    <ul aria-label="Saved searches">
      {#each saved as filter (filter.id)}
        <li><a href={withBase(target(filter.query,filter.sort))}>{filter.name}</a>
          <Button aria-label={'Remove ' + filter.name} disabled={busy} onclick={() => void save({ action:'delete',id:filter.id })}>Remove</Button>
        </li>
      {/each}
    </ul>
  {/if}
  {#if error}<p role="alert">{error}</p>{/if}
</section>

<style>
  section { display: grid; max-width: 740px; gap: var(--space-2); margin-bottom: var(--space-4); }
  form, ul, li { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
  form :global(input) { flex: 1 1 16rem; min-width: 0; }
  p { color: var(--muted); overflow-wrap: anywhere; }
  summary, a { color: var(--brand); }
  ul { padding: 0; }
  li { border: 1px solid var(--line); border-radius: var(--radius); padding: var(--space-1) var(--space-2); }
  [role='alert'] { color: var(--danger); }
</style>
