<script lang="ts">
  import { api } from '../api/client';
  import type { Collection, CollectionItem, PageResult, ReadingProgress } from '../api/types';
  import { galleryUrl, urlWith, withBase } from '../app/paths';
  import { navigate } from '../app/router.svelte';
  import Badge from '../components/ui/Badge.svelte';
  import Button from '../components/ui/Button.svelte';
  import Dialog from '../components/ui/Dialog.svelte';
  import EmptyState from '../components/ui/EmptyState.svelte';
  import Input from '../components/ui/Input.svelte';
  import Select from '../components/ui/Select.svelte';

  let { reading = false, params }: { reading?: boolean; params: URLSearchParams } = $props();
  let mode = $derived(params.get('mode') || 'continue');
  let query = $derived(params.get('q') || '');
  let collection = $derived(Number(params.get('id')) || 0);
  let sort = $derived(params.get('sort') || (collection ? 'recent' : 'name'));
  let page = $derived(Math.max(1, Number(params.get('page')) || 1));
  let history = $state<PageResult<ReadingProgress>>();
  let lists = $state<PageResult<Collection>>();
  let items = $state<PageResult<CollectionItem> & { collection: Pick<Collection, 'id' | 'name'> }>();
  let refresh = $state(0);
  let error = $state('');
  let name = $state('');
  let filter = $derived(query);
  let rename = $state(false);
  let confirming = $state(false);
  let busy = $state(false);
  let pending = $state(true);
  let result = $derived(reading ? history : collection ? items : lists);

  function path(values: Record<string, string | number | undefined>) {
    return urlWith(reading ? '/reading/' : '/collections/', {
      id: collection || undefined, mode: reading ? mode : undefined, q: query, sort: reading ? undefined : sort, ...values,
    });
  }

  $effect(() => {
    void refresh;
    let stale = false;
    pending = true;
    error = '';
    const operation = reading ? api.history(mode, page).then(data => { if (!stale) history = data; })
      : collection ? api.collection(collection, page, query, sort).then(data => { if (!stale) items = data; })
      : api.collections(page, query, sort).then(data => { if (!stale) lists = data; });
    operation.catch(err => { if (!stale) error = String(err.message ?? err); }).finally(() => {
      if (!stale) pending = false;
    });
    return () => { stale = true; };
  });

  async function mutate(operation: () => Promise<unknown>) {
    busy = true;
    error = '';
    try {
      await operation();
      confirming = false;
      refresh++;
    } catch (err) {
      error = err instanceof Error ? err.message : 'Could not update library.';
    } finally { busy = false; }
  }
</script>

<svelte:head><title>{reading ? 'Reading history' : 'Collections'} · NH Library</title></svelte:head>

{#if collection && !reading}<a class="back" href={withBase('/collections/')}>All collections</a>{/if}
<div class="header">
  <h1>{reading ? 'Reading history' : collection ? items?.collection.name ?? 'Collection' : 'Collections'}</h1>
  {#if reading}
    <Button tone="danger" disabled={busy} onclick={() => confirming = true}>Clear history</Button>
  {:else if collection && items}
    <Button onclick={() => { name = items?.collection.name ?? ''; rename = !rename; }}>Rename</Button>
    <Button tone="danger" disabled={busy} onclick={() => confirming = true}>Delete collection</Button>
  {/if}
</div>

{#if reading}
  <nav class="filters" aria-label="Reading history views">
    {#each [['continue', 'Continue reading'], ['recent', 'Recent'], ['completed', 'Completed']] as [value, label]}
      <a class="control" aria-current={mode === value ? 'page' : undefined} href={withBase(path({mode: value, page: undefined}))}>{label}</a>
    {/each}
  </nav>
{:else}
  <div class="filters">
    <form onsubmit={event => { event.preventDefault(); navigate(path({q: filter.trim(), page: undefined})); }}>
      <Input type="search" aria-label="Filter collections" placeholder={collection ? 'Find a gallery' : 'Find a collection'} value={filter} oninput={event => filter = event.currentTarget.value} />
      <Button type="submit">Search</Button>
    </form>
    <Select label="Sort collections" value={sort} onchange={event => navigate(path({sort: event.currentTarget.value, page: undefined}))}>
      {#if collection}<option value="recent">Recently added</option><option value="title">Title</option><option value="id">Gallery ID</option>
      {:else}<option value="name">Name</option><option value="count">Gallery count</option>{/if}
    </Select>
  </div>
  {#if !collection || rename}
    <form class="filters" onsubmit={event => {
      event.preventDefault();
      void mutate(async () => {
        await api.updateCollection({action: collection ? 'rename' : 'create', collection, name});
        name = '';
        rename = false;
      });
    }}>
      <Input aria-label="Collection name" placeholder="Collection name" maxlength={80} required value={name} oninput={event => name = event.currentTarget.value} />
      <Button type="submit" tone="primary" disabled={busy || !name.trim()}>{collection ? 'Save name' : 'Create collection'}</Button>
    </form>
  {/if}
{/if}

{#if error}<p class="error" role="alert">{error}</p>{/if}
{#if pending}<p class="muted" role="status">Loading…</p>
{:else if !result?.items.length && !error}
  <EmptyState title={reading ? 'No reading activity' : collection ? 'No matching galleries' : 'No collections'}
    detail={reading ? 'Pages you open in the reader appear here.' : collection ? 'Add galleries from a detail page or a selection.' : 'Create a collection to save galleries.'} />
{:else}
  <ul class="results">
    {#if reading}
      {#each history?.items ?? [] as item (item.id)}
        <li>
          <div>
            <a href={withBase(galleryUrl(item.id))}>{item.title || 'Gallery #' + item.id}</a>
            <p class="muted">Page {item.last_page} · {new Date(item.last_read_at * 1000).toLocaleDateString()}</p>
          </div>
          {#if !item.available}<Badge tone="warning">Archive unavailable</Badge>
          {:else}<a class="control" href={withBase(galleryUrl(item.id, item.last_page))}>Resume reading</a>{/if}
        </li>
      {/each}
    {:else if collection}
      {#each items?.items ?? [] as item (item.id)}
        <li>
          <div><a href={withBase(galleryUrl(item.id))}>{item.title}</a>
            {#if !item.available}<p class="muted">Archive unavailable</p>{/if}</div>
          <Button disabled={busy} onclick={() => void mutate(() => api.updateCollection({action:'remove', collection, ids:[item.id]}))}>Remove</Button>
        </li>
      {/each}
    {:else}
      {#each lists?.items ?? [] as item (item.id)}
        <li><a href={withBase(urlWith('/collections/', {id: item.id}))}>{item.name}</a><span class="muted">{item.count} galleries</span></li>
      {/each}
    {/if}
  </ul>
{/if}
{#if result && result.pages > 1}
  <nav class="filters" aria-label="Pagination">
    {#if page > 1}<a class="control" href={withBase(path({page: page - 1}))}>Previous</a>{/if}
    <span>Page {page} of {result.pages}</span>
    {#if page < result.pages}<a class="control" href={withBase(path({page: page + 1}))}>Next</a>{/if}
  </nav>
{/if}

<Dialog count={confirming ? 1 : 0} headingText={reading ? 'Clear reading history?' : 'Delete this collection?'}
  confirmLabel={reading ? 'Clear history' : 'Delete collection'}
  detail={reading ? 'Recent, continued and completed reading records will be removed.' : 'The collection and its memberships will be removed.'}
  oncancel={() => confirming = false} onconfirm={() => void mutate(async () => {
    if (reading) await api.clearHistory();
    else {
      await api.updateCollection({action: 'delete', collection, confirm: true});
      navigate('/collections/');
    }
  })} />

<style>
  .header, .filters, form, li { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2) var(--space-3); }
  .header { margin-block: var(--space-2) var(--space-4); }
  .header h1, li > :first-child { flex: 1 1 12rem; min-width: 0; overflow-wrap: anywhere; }
  .filters { margin-bottom: var(--space-3); }
  .results { list-style: none; padding: 0; }
  li { padding: var(--space-3) 0; border-top: 1px solid var(--line); }
  li a, .back { color: var(--brand); }
  [aria-current='page'] { color: var(--brand); border-color: var(--brand); }
  .error { color: var(--danger); }
</style>
