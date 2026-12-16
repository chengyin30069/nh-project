<script lang="ts">
  import { untrack } from 'svelte';
  import { ArrowLeft, BookOpen, Download, Files, Trash2 } from 'lucide-svelte';
  import { api } from '../api/client';
  import type { Gallery, GalleryDetail, Taxonomy } from '../api/types';
  import { basePath, galleryUrl, withBase } from '../app/paths';
  import { applyBatch, downloads, refreshStatuses, stateFor } from '../features/downloads.svelte';
  import Badge from '../components/ui/Badge.svelte';
  import Button from '../components/ui/Button.svelte';
  import Dialog from '../components/ui/Dialog.svelte';
  import Select from '../components/ui/Select.svelte';
  import EmptyState from '../components/ui/EmptyState.svelte';
  import ErrorState from '../components/ui/ErrorState.svelte';
  import Skeleton from '../components/ui/Skeleton.svelte';
  import GalleryGrid from '../components/GalleryGrid.svelte';
  import Spinner from '../components/ui/Spinner.svelte';
  import CollectionPicker from '../components/CollectionPicker.svelte';
  import type { ReadingState } from '../api/types';
  import Cover from '../components/Cover.svelte';

  let { id }: { id: string } = $props();
  let result = $state<GalleryDetail | null>(null);
  let error = $state('');
  let retry = $state(0);
  let confirming = $state(false);
  let reading = $state<ReadingState>();
  let readingError = $state('');
  let resumePage = $derived(reading?.progress?.available ? reading.progress.last_page : result?.pages[0]?.number);

  $effect(() => {
    const gallery = id;
    let stale = false;
    api.reading(gallery).then(data => { if (!stale) reading = data; }).catch(() => {});
    return () => { stale = true; };
  });

  async function readingAction(action: string) {
    readingError = '';
    try { reading = await api.updateReading(id, {action, title:result?.title ?? ''}); }
    catch (error) { readingError = error instanceof Error ? error.message : 'Could not update progress.'; }
  }
  let showingRelated = $state(false);
  let related = $state<Gallery[] | null>(null);
  let relatedError = $state('');
  let relatedRetry = $state(0);
  let overrides = $state<Record<string, 'local' | 'remote'>>({});
  let status = $derived(result ? stateFor(result.state) : null);
  let downloaded = $derived(status?.downloaded);
  let local = $derived(downloaded ?? false);
  let modeKey = $derived(`nh-taxonomy-mode:${basePath}:${local ? 'downloaded' : 'remote'}`);
  let scope = $derived(overrides[modeKey] ?? initialScope(modeKey, local));
  let active = $derived(status?.status === 'queued' || status?.status === 'running');
  let taxonomies = $derived.by(() => {
    const groups = new Map<string, Taxonomy[]>();
    for (const tag of result?.tags ?? []) {
      const row = groups.get(tag.type) ?? [];
      row.push(tag);
      groups.set(tag.type, row);
    }
    return [...groups];
  });

  function initialScope(key: string, downloaded: boolean) {
    try {
      const value = sessionStorage.getItem(key);
      if (value === 'local' || value === 'remote') return value;
    } catch { /* Session storage is optional. */ }
    return downloaded ? 'local' : 'remote';
  }

  function setScope(value: 'local' | 'remote') {
    overrides[modeKey] = value;
    try { sessionStorage.setItem(modeKey, value); } catch { /* Session storage is optional. */ }
  }

  $effect(() => {
    const gallery = id;
    const attempt = retry;
    const latestLocal = downloaded;
    const previous = untrack(() => result);
    const controller = new AbortController();
    // A status transition refreshes details in place while the existing view stays readable.
    if (previous?.id === gallery && previous.state.downloaded === latestLocal && !attempt) return;
    error = '';
    api.detail(gallery, controller.signal).then(data => {
      if (!controller.signal.aborted) {
        result = data;
        retry = 0;
      }
    }).catch(err => {
      if (!controller.signal.aborted) error = err instanceof Error ? err.message : String(err);
    });
    return () => controller.abort();
  });

  $effect(() => {
    if (!showingRelated) return;
    const gallery = id;
    const retry = relatedRetry;
    void retry;
    const controller = new AbortController();
    relatedError = '';
    api.related(gallery, controller.signal).then(data => {
      if (!controller.signal.aborted) related = data.items;
    }).catch(error => {
      if (!controller.signal.aborted) relatedError = error instanceof Error ? error.message : String(error);
    });
    return () => controller.abort();
  });

  $effect(() => {
    const controller = new AbortController();
    const ids = [id];
    const interval = setInterval(() => {
      if (!document.hidden) refreshStatuses(ids, controller.signal).catch(() => {});
    }, 3000);
    return () => { clearInterval(interval); controller.abort(); };
  });
</script>

<svelte:head><title>{result?.title ?? 'Gallery #' + id} · NH Library</title></svelte:head>

<a class="back" href={withBase(local ? '/downloads/' : '/')}><ArrowLeft size={16} /> {local ? 'Downloads' : 'Discover'}</a>

{#if error}<ErrorState message={error} retry={() => retry++} />{/if}
{#if result}
  <section class="detail">
    <div class="hero-cover">
      {#if result.pages[0]}
        <a href={withBase(galleryUrl(id, resumePage))} aria-label="Open reader">
          <Cover src={result.thumbnail} fallback={result.pages[0].image} alt={result.title} eager />
        </a>
      {:else}<Cover src={result.thumbnail} alt={result.title} eager />{/if}
    </div>
    <div class="description">
      <h1>{result.title}</h1>
      {#if result.secondaryTitle && result.secondaryTitle !== result.title}<p class="subtitle">{result.secondaryTitle}</p>{/if}
      <div class="facts">
        <span>#{id}</span>
        {#if result.pages.length}<span><Files size={15} /> {result.pages.length} pages</span>{/if}
        {#if local}<Badge tone="success">Downloaded</Badge>
        {:else if active}<Badge tone="warning">{status?.status === 'running' ? 'Downloading' : 'Queued'}</Badge>
        {:else if status?.status === 'failed'}<Badge tone="danger">Download failed</Badge>{/if}
      </div>
      <div class="actions">
        {#if result.pages[0]}
          <a class="control primary" href={withBase(galleryUrl(id, result.pages[0].number))}><BookOpen size={18} /> {local ? 'Read locally' : 'Read preview'}</a>
          {#if reading?.progress?.available}
            <a class="control" href={withBase(galleryUrl(id,resumePage))}>Continue reading</a>
          {/if}
        {/if}
        {#if local}
          <Button tone="danger" onclick={() => confirming = true} disabled={downloads.busy || active}><Trash2 size={16} /> Delete</Button>
        {:else}
          <Button onclick={() => void applyBatch('download', [id])} disabled={downloads.busy || active}><Download size={16} /> {status?.status === 'failed' ? 'Retry download' : 'Download'}</Button>
        {/if}
      </div>
      <div class="actions">
        <CollectionPicker ids={[id]} />
        {#if result.pages.length}
          <Button onclick={() => void readingAction(reading?.progress?.completed ? 'unread' : 'complete')}>
            {reading?.progress?.completed ? 'Mark unread' : 'Mark read'}
          </Button>
          {#if reading?.progress}<Button onclick={() => void readingAction('reset')}>Reset progress</Button>{/if}
        {/if}
      </div>
      {#if readingError}<p class="muted" role="alert">{readingError}</p>{/if}
      {#if status?.error}<p class="muted">{status.error}</p>{/if}
      {#if result.pending && local}<p class="muted">Metadata indexing is pending.</p>{/if}
      {#if result.tags.length}
        <div class="classification">
          <h2>Classifications</h2>
          <Select label="Classification scope" value={scope} onchange={event => setScope(event.currentTarget.value === 'local' ? 'local' : 'remote')}>
            <option value="local">Local counts</option><option value="remote">Upstream counts</option>
          </Select>
        </div>
        <dl>
          {#each taxonomies as [type, tags] (type)}
            <div>
              <dt>{type}</dt>
              <dd>
                {#each tags as tag (tag.slug)}
                  {@const count = scope === 'local' ? tag.localCount : tag.count}
                  <a href={withBase((scope === 'local' ? '/downloads' : '') + '/' + type + '/' + encodeURIComponent(tag.slug) + '/')}>
                    {tag.name}
                    {#if count !== null && count >= 0}<span>{count.toLocaleString()}</span>{/if}
                  </a>
                {/each}
              </dd>
            </div>
          {/each}
        </dl>
      {/if}
    </div>
  </section>

  <section class="pages">
    <h2>Page previews</h2>
    {#if result.pages.length}
      <div class="preview-grid">
        {#each result.pages as page (page.number)}
          <a href={withBase(galleryUrl(id, page.number))} aria-label={'Read page ' + page.number}>
            <div class="mini"><Cover src={page.thumbnail || page.image} fallback={page.thumbnail ? page.image : ''} alt="" /></div>
            <span>{page.number}</span>
          </a>
        {/each}
      </div>
    {:else}<EmptyState title="No readable pages" />{/if}
  </section>
  <section class="related">
    <Button aria-expanded={showingRelated} aria-controls="related-galleries" onclick={() => showingRelated = !showingRelated}>
      {showingRelated ? 'Hide related galleries' : 'Show related galleries'}
    </Button>
    {#if showingRelated}
      <div id="related-galleries">
        {#if relatedError}<ErrorState message={relatedError} retry={() => relatedRetry++} />
        {:else if related?.length}<GalleryGrid items={related} />
        {:else if related}<EmptyState title="No related galleries found" />
        {:else}<span class="waiting" role="status"><Spinner /> Loading related galleries</span>{/if}
      </div>
    {/if}
  </section>
{:else if !error}
  <div class="detail" role="status" aria-label="Loading gallery"><Skeleton /></div>
{/if}

<Dialog count={confirming ? 1 : 0} title={result?.title} oncancel={() => confirming = false}
  onconfirm={() => { confirming = false; void applyBatch('delete', [id]); }} />

<style>
  .back { display: inline-flex; gap: var(--space-2); align-items: center; color: var(--brand); font-size: var(--text-sm); margin-bottom: var(--space-4); }
  .detail { display: grid; grid-template-columns: minmax(165px, 250px) minmax(0, 1fr); gap: clamp(20px, 3vw, 42px); margin: var(--space-3) 0 var(--space-6); }
  .hero-cover { aspect-ratio: 5 / 7; border-radius: var(--radius-lg); overflow: hidden; align-self: start; border: 1px solid var(--line); }
  .hero-cover a { display: block; height: 100%; }
  .description { display: grid; align-content: start; justify-items: start; gap: var(--space-3); }
  .subtitle { color: var(--muted); overflow-wrap: anywhere; }
  .facts, .actions { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-3); }
  .facts > span { display: inline-flex; gap: 5px; align-items: center; color: var(--muted); font-size: var(--text-sm); }
  .actions { margin: 2px 0 var(--space-2); }
  .classification { width: 100%; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2); border-top: 1px solid var(--line); padding-top: var(--space-3); }
  dl { width: 100%; display: grid; gap: var(--space-2); }
  dl div { display: grid; grid-template-columns: 78px minmax(0, 1fr); gap: var(--space-2); align-items: start; }
  dt { color: var(--muted); text-transform: capitalize; padding: 4px 0; font-size: var(--text-sm); }
  dd { display: flex; flex-wrap: wrap; gap: 5px; margin: 0; }
  dd a { border: 1px solid var(--line); border-radius: 5px; padding: 3px 7px; max-width: 100%; background: var(--rail); overflow-wrap: anywhere; font-size: var(--text-sm); }
  dd a:hover { border-color: var(--brand); }
  dd span { color: var(--quiet); margin-inline-start: 5px; }
  .pages { border-top: 1px solid var(--line); padding-top: var(--space-5); }
  .preview-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, max(132px, (100% - 48px) / 5)), 1fr)); gap: var(--space-3); margin-top: var(--space-3); }
  .preview-grid a { border-radius: var(--radius); overflow: hidden; border: 1px solid var(--line); background: var(--rail); text-align: center; font-size: var(--text-sm); color: var(--muted); }
  .preview-grid a:hover { border-color: var(--brand); }
  .preview-grid span { display: block; padding: 3px; }
  .mini { aspect-ratio: 5 / 7; }
  .related { margin-top: var(--space-5); }
  .related div { margin-top: var(--space-3); }
  .waiting { display: inline-flex; gap: var(--space-2); align-items: center; color: var(--muted); }
  @media (max-width: 590px) { .detail { grid-template-columns: minmax(0, 1fr); } .hero-cover { width: min(48vw, 200px); } }
</style>
