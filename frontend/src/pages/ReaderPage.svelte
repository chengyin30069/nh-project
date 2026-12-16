<script lang="ts">
  import { onMount } from 'svelte';
  import { ArrowLeft, ChevronLeft, ChevronRight } from 'lucide-svelte';
  import { api } from '../api/client';
  import type { Reader } from '../api/types';
  import { galleryUrl, withBase } from '../app/paths';
  import { navigate } from '../app/router.svelte';
  import { preferences, setReaderMode } from '../features/preferences.svelte';
  import ReaderFrame from '../components/ReaderFrame.svelte';
  import Badge from '../components/ui/Badge.svelte';
  import Button from '../components/ui/Button.svelte';
  import ErrorState from '../components/ui/ErrorState.svelte';
  import Input from '../components/ui/Input.svelte';
  import Select from '../components/ui/Select.svelte';
  import Spinner from '../components/ui/Spinner.svelte';

  let { id, page, entry }: { id: string; page: string; entry?: string } = $props();
  let result = $state<Reader | null>(null);
  let error = $state('');
  let loading = $state(true);
  let attempt = $state(0);
  let jump = $derived(Number(page));
  let stage = $state<HTMLElement>();
  let layout = $state<'single' | 'double' | 'continuous'>('single');
  let index = $derived(result?.entry ?? -1);
  function pageUrl(position: number) {
    const number = result?.pages[position];
    const suffix = result?.duplicateImages[position] ? '?entry=' + position : '';
    return galleryUrl(id,number) + suffix;
  }
  let before = $derived(pageUrl(index > 0 ? Math.max(0,index - (layout === 'double' ? 2 : 1)) : -1));
  let after = $derived(pageUrl(index >= 0 ? index + (layout === 'double' ? 2 : 1) : -1));
  let bookmarks = $state<string[]>([]);
  let activePage = $state('');
  let readingError = $state('');
  let thumbnails = $state(false);
  let heading: HTMLElement;
  let progressTimer: ReturnType<typeof setTimeout> | undefined;
  let pending: {id: string; page: string; version: string; title: string} | undefined;
  let versionOffset = 0;

  function displayed(number: string) {
    if (!result || loading || (layout === 'continuous' && activePage === number)) return;
    activePage = number;
    pending = {id:result.id, page:number, title:result.title, version:String(BigInt(result.version) + BigInt(versionOffset++))};
    clearTimeout(progressTimer);
    progressTimer = setTimeout(() => void flush(), 500);
  }

  async function flush(keepalive = false) {
    clearTimeout(progressTimer);
    const update = pending;
    if (!update) return;
    pending = undefined;
    try {
      await api.updateReading(update.id, {page:update.page,title:update.title,version:update.version}, keepalive);
      readingError = '';
    } catch {
      pending ??= update;
      readingError = 'Could not save reading progress.';
    }
  }

  onMount(() => {
    const unload = () => void flush(true);
    const visibility = () => { if (document.hidden) unload(); };
    window.addEventListener('pagehide', unload);
    document.addEventListener('visibilitychange', visibility);
    window.addEventListener('online', unload);
    return () => {
      unload();
      window.removeEventListener('pagehide', unload);
      document.removeEventListener('visibilitychange', visibility);
      window.removeEventListener('online', unload);
    };
  });

  $effect(() => {
    const gallery = id;
    let stale = false;
    api.reading(gallery).then(data => { if (!stale) bookmarks = data.bookmarks; }).catch(() => {});
    return () => { stale = true; };
  });

  async function bookmark() {
    const number = activePage || page;
    try {
      const data = await api.updateReading(id, {action:bookmarks.includes(number) ? 'unbookmark' : 'bookmark',page:number});
      bookmarks = data.bookmarks;
      readingError = '';
    } catch (error) { readingError = error instanceof Error ? error.message : 'Could not save bookmark.'; }
  }

  async function fullScreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await heading.requestFullscreen();
    } catch { readingError = 'Fullscreen is unavailable.'; }
  }

  function setLayout(value: 'single' | 'double' | 'continuous') {
    layout = value;
    if (value === 'continuous') {
      requestAnimationFrame(() => stage?.querySelector('[data-reader-page="' + page + '"]')?.scrollIntoView());
    }
  }

  let highest = $derived(Number(result?.pages.at(-1) ?? 0));

  $effect(() => {
    const gallery = id;
    const number = page;
    const ordinal = entry;
    const retry = attempt;
    void retry;
    const controller = new AbortController();
    loading = true;
    error = '';
    api.reader(gallery, number, controller.signal, ordinal).then(data => {
      if (controller.signal.aborted) return;
      void flush();
      result = data;
      versionOffset = 0;
      activePage = '';
      loading = false;
      if (layout === 'continuous') {
        requestAnimationFrame(() => stage?.querySelector('[data-reader-page="' + number + '"]')?.scrollIntoView());
      } else stage?.scrollTo(0, 0);
      for (const source of data.preloadImages ?? []) new Image().src = withBase(source);
    }).catch(err => {
      if (!controller.signal.aborted) {
        loading = false;
        error = err instanceof Error ? err.message : String(err);
      }
    });
    return () => controller.abort();
  });

  function key(event: KeyboardEvent) {
    const keys = preferences.readerKeys === 'ad' ? ['a','d'] : preferences.readerKeys === 'hl' ? ['h','l'] : ['ArrowLeft','ArrowRight'];
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    if (!keys.includes(key) || event.altKey || event.shiftKey || event.ctrlKey ||
      event.metaKey || (event.target instanceof Element && event.target.closest('input, button, select, textarea, a, [contenteditable]'))) return;
    event.preventDefault();
    navigate(key === keys[0] ? before : after);
  }

  function turn(event: MouseEvent) {
    if (event.shiftKey || event.ctrlKey || event.metaKey || event.altKey || !(event.target instanceof HTMLImageElement)) return;
    const bounds = event.target.getBoundingClientRect();
    event.preventDefault();
    navigate(event.clientX < bounds.left + bounds.width / 2 ? before : after);
  }

  function go(event: SubmitEvent) {
    event.preventDefault();
    const number = result?.pages.find(item => Number(item) === jump);
    if (number) navigate(galleryUrl(id, number));
    else if (result?.pages.length) error = `Page ${jump} is unavailable.`;
  }
</script>

<svelte:head><title>Gallery #{id} · Page {page} · NH Library</title></svelte:head>
<svelte:window onkeydown={key} />

<div class="reader" bind:this={heading}>
  <header>
    <a class="control gallery" href={withBase(galleryUrl(id))}><ArrowLeft size={17} /> Gallery</a>
    <nav aria-label="Reader pagination">
      <a class="control icon" aria-label="Previous image" href={withBase(before)}><ChevronLeft size={20} /></a>
      <span class="current" aria-live="polite">{index < 0 ? page : index + 1} / {result?.pages.length ?? '…'}</span>
      <form onsubmit={go}>
        <Input aria-label="Reader page number" type="number" name="page" min={1} max={highest} value={jump}
          oninput={event => jump = event.currentTarget.valueAsNumber} required disabled={!highest} />
        <Button type="submit" disabled={!highest}>Go</Button>
      </form>
      <a class="control icon" aria-label="Next image" href={withBase(after)}><ChevronRight size={20} /></a>
    </nav>
    <div class="settings">
      {#if result?.preview}<Badge>Temporary preview</Badge>{/if}
      <Select label="Reader size" value={preferences.readerMode} onchange={event => setReaderMode(event.currentTarget.value === 'original' ? 'original' : 'fit')}>
        <option value="fit">Fit page</option><option value="original">Original size</option>
      </Select>
      <Select label="Reader layout" value={layout} onchange={event => setLayout(event.currentTarget.value as typeof layout)}>
        <option value="single">Single page</option><option value="double">Double page</option><option value="continuous">Vertical scroll</option>
      </Select>
      <Button onclick={() => void fullScreen()}>Fullscreen</Button>
      <Button aria-expanded={thumbnails} onclick={() => thumbnails = !thumbnails}>Thumbnails</Button>
      <Button aria-pressed={bookmarks.includes(activePage || page)} disabled={!result?.image} onclick={() => void bookmark()}>
        {bookmarks.includes(activePage || page) ? 'Remove bookmark' : 'Bookmark'}
      </Button>
      {#if bookmarks.length}
        <Select label="Go to bookmark" value="" onchange={event => { if (event.currentTarget.value) navigate(galleryUrl(id,event.currentTarget.value)); }}>
          <option value="">Bookmarks</option>{#each bookmarks as number}<option value={number}>Page {number}</option>{/each}
        </Select>
      {/if}
    </div>
  </header>
  {#if readingError}<p class="progress-error" role="alert">{readingError} <Button onclick={() => void flush()}>Retry save</Button></p>{/if}
  <main bind:this={stage} class:original={preferences.readerMode === 'original'} class="stage" aria-busy={loading}>
    {#if thumbnails && result}
      <nav class="thumbnail-nav" aria-label="Page thumbnails">
        {#each result.pages.slice(Math.max(0,index-4), Math.max(0,index-4)+9) as number, offset}
          {@const position = Math.max(0,index-4) + offset}
          <a href={withBase(pageUrl(position))} aria-label={'Go to page ' + number} aria-current={position === index ? 'page' : undefined}>
            <img loading="lazy" src={withBase(result.duplicateImages[position] ?? (result.preview ? '/preview-thumbnail/' + id + '/' + number : '/preview-media/' + id + '/' + number))} alt="" />
            <span>{number}</span>
          </a>
        {/each}
      </nav>
    {/if}
    {#if error}
      <div class="reader-state"><ErrorState message={error} retry={() => attempt++} /></div>
    {:else if result?.image && layout === 'continuous'}
      {#each result.pages as number, position}
        <ReaderFrame page={number} image={result.duplicateImages[position] ?? ('/preview-media/' + id + '/' + number)} {stage} {displayed} />
      {/each}
    {:else if result?.image}
      <div class="canvas" class:spread={layout === 'double' && !!result.nextImage}>
        <a href={withBase(after)} class="image-link" aria-label="Next image" onclick={turn}>
          <img src={withBase(result.image)} alt={'Page ' + result.page} draggable="false"
            onload={() => displayed(result?.page ?? page)} onerror={() => error = 'The page image could not be loaded.'} />
        </a>
        {#if layout === 'double' && result.nextImage}
          <a href={withBase(after)} class="image-link" aria-label="Next spread" onclick={turn}>
            <img src={withBase(result.nextImage)} alt={'Page ' + result.pages[index+1]} draggable="false"
              onload={() => displayed(result?.pages[index+1] ?? page)} />
          </a>
        {/if}
      </div>
    {:else}
      <div class="reader-state">
        {#if loading}<span role="status"><Spinner size={24} /> Loading page</span>
        {:else}<ErrorState message="This page is unavailable." />{/if}
      </div>
    {/if}
  </main>
</div>

<style>
  .reader { height: 100dvh; display: flex; flex-direction: column; background: #080f19; }
  header { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: var(--space-3); padding: 10px var(--space-4); background: var(--rail); border-bottom: 1px solid var(--line); }
  nav, form, .settings { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: var(--space-2); }
  .gallery { justify-self: start; }
  .settings { justify-self: end; }
  .current { color: var(--muted); font-size: var(--text-sm); white-space: nowrap; }
  form :global(input) { width: 66px; }
  .stage { flex: 1; min-height: 0; min-width: 0; container-type: size; overflow: auto; }
  .canvas { min-width: 100%; min-height: 100%; width: max-content; display: grid; place-items: center; padding: var(--space-4); }
  .image-link { display: block; line-height: 0; }
  img { display: block; max-width: calc(100cqw - 32px); max-height: calc(100cqh - 32px); width: auto; height: auto; }
  .canvas.spread { grid-template-columns: auto auto; justify-content: center; gap: var(--space-2); }
  .spread img { max-width: calc(50cqw - 24px); }
  .thumbnail-nav { justify-content: flex-start; padding: var(--space-2); }
  .thumbnail-nav a { display: grid; justify-items: center; padding: var(--space-1); }
  .thumbnail-nav img { width: 56px; height: 72px; object-fit: contain; }
  .thumbnail-nav [aria-current] { outline: 1px solid var(--brand); }
  .progress-error { color: var(--danger); padding: var(--space-1) var(--space-3); }
  .original .canvas img { max-width: none; max-height: none; }
  .reader-state { padding: var(--space-5); max-width: 740px; margin: 0 auto; }
  .reader-state span { display: flex; gap: var(--space-2); align-items: center; color: var(--muted); }
  @media (max-width: 690px) {
    header { grid-template-columns: 1fr auto; padding: var(--space-2) var(--space-3); gap: var(--space-2); }
    nav { grid-column: 1 / -1; grid-row: 2; justify-self: center; }
    .settings { grid-column: 2; grid-row: 1; }
  }
</style>
