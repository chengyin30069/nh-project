<script lang="ts">
  import type { Snippet } from 'svelte';
  import { Shuffle, ArrowLeft, Archive, Compass, RotateCw, SlidersHorizontal } from 'lucide-svelte';
  import { api } from '../api/client';
  import type { Catalog } from '../api/types';
  import { classify, directories, urlWith, withBase } from '../app/paths';
  import { navigate } from '../app/router.svelte';
  import { downloads, stateFor } from '../features/downloads.svelte';
  import AdvancedSearch from '../components/AdvancedSearch.svelte';
  import GalleryGrid from '../components/GalleryGrid.svelte';
  import Button from '../components/ui/Button.svelte';
  import Badge from '../components/ui/Badge.svelte';
  import Input from '../components/ui/Input.svelte';
  import Range from '../components/ui/Range.svelte';
  import Select from '../components/ui/Select.svelte';
  import Skeleton from '../components/ui/Skeleton.svelte';
  import Pagination from '../components/ui/Pagination.svelte';
  import ErrorState from '../components/ui/ErrorState.svelte';
  import EmptyState from '../components/ui/EmptyState.svelte';

  let { path, params }: { path: string; params: URLSearchParams } = $props();
  let info = $derived(classify(path));
  let query = $derived(params.get('q') ?? '');
  let advanced = $derived(info.local && info.search && params.get('advanced') === '1');
  let sorting = $derived(params.get('sort') || (info.directory ? 'count' : info.search ? (info.local ? 'relevance' : 'recent') : info.taxonomy ? (info.local ? 'id' : 'recent') : info.local ? 'downloaded' : 'recent'));
  let page = $derived(Number(params.get('page')) || 1);
  let drawLimit = $derived(Math.max(1, Math.min(50, Math.trunc(Number(params.get('limit'))) || 5)));
  let drawDraft = $derived(drawLimit);
  let filter = $derived(query);
  let result = $state<Catalog | null>(null);
  let failure = $state('');
  let refresh = $state(0);
  let gridKey = $derived(refresh + ':' + path + '?' + params.toString());
  let previousKey = '';
  let timer: ReturnType<typeof setTimeout>;

  let taxonomyName = $derived(info.taxonomy ? decodeURIComponentSafe(info.taxonomy[2]).replaceAll('-', ' ') : '');
  let heading = $derived(info.directory ? titleCase(info.directory) : info.taxonomy ? titleCase(taxonomyName) : info.random
    ? 'Random downloads' : info.search ? 'Search results' : info.local ? 'Downloads' : 'Discover');
  let cards = $derived(result?.items.filter(item => !info.local || stateFor(item.state).downloaded) ?? []);
  let total = $derived(result?.total === null || !result ? null : Math.max(0, result.total - (result.items.length - cards.length)));
  let scoped = $derived(info.directory || info.search || info.taxonomy);
  const sortNames: Record<string, string> = {
    count: 'Gallery count', name: 'Name A–Z', relevance: 'Relevance', id: 'Gallery ID', downloaded: 'Recently downloaded',
    recent: 'Newest', popular: 'Popular today', 'popular-week': 'Popular this week', 'popular-month': 'Popular this month', 'popular-all': 'All-time popular',
  };
  let sorts = $derived(info.directory ? ['count', 'name'] : info.local
    ? (info.search ? ['relevance', 'id', 'downloaded'] : ['downloaded', 'id'])
    : ['recent', 'popular', 'popular-week', 'popular-month', 'popular-all']);

  function titleCase(value: string) { return value.charAt(0).toUpperCase() + value.slice(1); }
  function decodeURIComponentSafe(value: string) {
    try { return decodeURIComponent(value); } catch { return value; }
  }

  function pageUrl(next: number) {
    return urlWith(info.path === '/' ? '/' : info.path + '/', { q: query, sort: params.get('sort') ?? undefined, page: next, advanced: advanced ? 1 : undefined });
  }

  function sortBy(sort: string) {
    navigate(urlWith(info.path + (info.path === '/' ? '' : '/'), { q: query, sort, advanced: advanced ? 1 : undefined }));
  }

  function shuffle() {
    if (drawDraft === drawLimit) refresh++;
    else navigate(urlWith('/downloads/random/', { limit: drawDraft }));
  }

  function filterDirectory() {
    clearTimeout(timer);
    navigate(urlWith(info.path + '/', { q: filter.trim(), sort: params.get('sort') ?? undefined }), { scroll: false });
  }

  function scope(local: boolean) {
    const target = (local ? '/downloads' : '') + (info.scopePath === '/' ? '' : info.scopePath) + '/';
    return urlWith(target, { q: info.search ? query : undefined });
  }

  $effect(() => {
    const key = { path: info.path, q: query, page, sort: sorting, limit: info.random ? drawLimit : undefined, advanced: advanced ? 1 : undefined };
    if (info.local) void downloads.deletionVersion;
    const controller = new AbortController();
    if (gridKey !== previousKey) {
      result = null;
      previousKey = gridKey;
    }
    failure = '';
    api.catalog(key, controller.signal).then(data => {
      if (controller.signal.aborted) return;
      result = data;
    }).catch(error => {
      if (!controller.signal.aborted) failure = error instanceof Error ? error.message : String(error);
    });
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  });

</script>

<svelte:head><title>{heading} · NH Library</title></svelte:head>

{#if info.taxonomy}
  <a class="breadcrumb" href={withBase((info.local ? '/downloads' : '') + '/' +
    Object.keys(directories).find(key => directories[key as keyof typeof directories] === info.taxonomy?.[1]) + '/')}><ArrowLeft size={14} /> {titleCase(info.taxonomy[1])}</a>
{/if}
<div class="page-heading">
  <div>
    <h1>{heading}</h1>
    <div class="summary">
      {#if info.search && query}<span class="query">“{query}”</span>{/if}
      {#if total !== null}<span>{total.toLocaleString()} {info.directory ? (total === 1 ? 'classification' : 'classifications') : total === 1 ? 'gallery' : 'galleries'}</span>
      {:else if result && !info.directory}<span>{cards.length} on this page</span>
      {/if}
      {#if result?.stale}<Badge tone="warning">Cached results</Badge>{/if}
    </div>
  </div>
  {#if info.path === '/'}<div class="random-tools"><a class="control" href={withBase('/reading/?mode=continue')}>Continue reading</a>
    <a class="control" href={withBase('/random/')}><Shuffle size={15} /> Random gallery</a></div>{/if}
  {#if info.random}
    <div class="random-tools">
      <Range label="Random galleries" min={1} max={50} value={drawDraft} oninput={value => drawDraft = value} />
      <Button onclick={shuffle}><RotateCw size={16} /> Shuffle</Button>
    </div>
  {/if}
</div>

{#if info.local && (info.search || info.path === '/downloads')}
  <p class="advanced-link"><a href={withBase(urlWith('/downloads/search/', {q:query, advanced:advanced ? undefined : 1}))}>
    {advanced ? 'Basic search' : 'Advanced search'}
  </a></p>
{/if}
{#if advanced}<AdvancedSearch {query} sort={sorting} />{/if}

{#snippet filters(selection?: Snippet)}
  <div class="filters">
    {#if scoped || info.path === '/'}
      <nav class="scope" aria-label="Gallery scope">
        <a class:active={!info.local} aria-current={!info.local ? 'page' : undefined} href={withBase(scope(false))}><Compass size={15} /> All galleries</a>
        <a class:active={info.local} aria-current={info.local ? 'page' : undefined} href={withBase(scope(true))}><Archive size={15} /> Downloaded</a>
      </nav>
    {/if}
    {#if info.directory}
      <form role="search" aria-label="Classification search" onsubmit={event => { event.preventDefault(); filterDirectory(); }}>
        <Input type="search" maxlength={300} placeholder="Filter by name" aria-label="Find a classification" value={filter}
          oninput={event => { filter = event.currentTarget.value; clearTimeout(timer); if (!(event instanceof InputEvent && event.isComposing)) timer = setTimeout(filterDirectory, 420); }} />
      </form>
    {/if}
    <div class="sort"><SlidersHorizontal size={15} /><Select label="Sort" value={sorting} onchange={event => sortBy(event.currentTarget.value)}>
      {#each sorts as sort (sort)}<option value={sort}>{sortNames[sort]}</option>{/each}
    </Select></div>
    {#if selection}{@render selection()}{/if}
  </div>
{/snippet}

{#if !info.random && (info.directory || !result)}{@render filters()}{/if}

{#if failure}
  <ErrorState message={failure} retry={() => refresh++} />
{/if}
{#if !result}
  {#if !failure}
    <div class="loading" role="status" aria-label="Loading catalog">
      {#each Array(info.directory ? 4 : 8) as _, index (index)}<Skeleton />{/each}
    </div>
  {/if}
{:else if info.directory}
  {#if result.entries.length}
    <ul class="directory">
      {#each result.entries as entry (entry.slug)}
        <li><a href={withBase((info.local ? '/downloads' : '') + '/' + directories[info.directory] + '/' + encodeURIComponent(entry.slug) + '/')}>
          <span>{entry.name}</span>{#if entry.count !== null}<span>{entry.count.toLocaleString()}</span>{/if}
        </a></li>
      {/each}
    </ul>
  {:else}
    <EmptyState title="No classifications found" detail={query ? 'Try a different name.' : undefined} />
  {/if}
{:else}
  {#key gridKey}
    <GalleryGrid items={cards} toolbar={info.random ? undefined : filters} />
  {/key}
  {#if !cards.length}
    <EmptyState title={info.local && !query && !scoped ? 'No downloaded galleries' : 'No galleries found'}
      detail={query ? 'Try a different search.' : info.local ? 'Browse all galleries to add to your library.' : undefined} />
  {/if}
{/if}

{#if result}<Pagination page={result.page} pages={result.pages} url={pageUrl} />{/if}

<style>
  .advanced-link { margin-bottom: var(--space-3); color: var(--brand); }
  .breadcrumb { display: inline-flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-3); color: var(--brand); font-size: var(--text-sm); }
  .page-heading { display: flex; flex-wrap: wrap; align-items: end; justify-content: space-between; gap: var(--space-3); margin-bottom: var(--space-5); }
  .page-heading div { min-width: 0; }
  .summary { display: flex; flex-wrap: wrap; gap: var(--space-2); align-items: baseline; min-height: 1.3em; margin-top: 6px; color: var(--muted); font-size: var(--text-sm); }
  .query { color: var(--ink); overflow-wrap: anywhere; }
  .filters { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); border-bottom: 1px solid var(--line); padding-bottom: var(--space-3); margin-bottom: var(--space-3); }
  .scope { display: flex; flex-wrap: wrap; gap: 3px; padding: 3px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); }
  .scope a { display: flex; gap: 6px; align-items: center; padding: 5px 9px; color: var(--muted); border-radius: 4px; font-weight: 640; font-size: var(--text-sm); white-space: nowrap; }
  .scope a:hover { color: var(--ink); }
  .scope .active { background: var(--brand-surface); color: var(--brand); }
  .random-tools { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
  .sort { margin-left: auto; display: flex; align-items: center; gap: var(--space-2); color: var(--quiet); }
  form { flex: 1 1 175px; max-width: 330px; }
  form :global(input) { width: 100%; }
  .loading { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 145px), 1fr)); gap: 14px; margin-top: 48px; }
  .directory { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 242px), 1fr)); gap: var(--space-2) var(--space-3); padding: 0; margin: var(--space-4) 0; list-style: none; }
  .directory a { display: flex; min-height: 44px; align-items: center; justify-content: space-between; gap: var(--space-3); background: var(--rail); border: 1px solid var(--line); border-radius: var(--radius); padding: 8px 12px; overflow-wrap: anywhere; }
  .directory a:hover { border-color: var(--brand); }
  .directory a span + span { color: var(--muted); font-size: var(--text-xs); }
  @media (max-width: 520px) {
    .page-heading { margin-bottom: var(--space-4); }
    .filters { gap: var(--space-2); }
    .sort { margin-left: 0; }
    .scope :global(svg), .sort :global(svg) { display: none; }
    .sort :global(select) { max-width: 138px; }
    .loading { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  }
</style>
