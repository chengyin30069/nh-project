<script lang="ts">
  import { ArrowLeft, ChevronLeft, ChevronRight } from 'lucide-svelte';
  import { api } from '../api/client';
  import type { Reader } from '../api/types';
  import { galleryUrl, withBase } from '../app/paths';
  import { navigate } from '../app/router.svelte';
  import { preferences, setReaderMode } from '../features/preferences.svelte';
  import Badge from '../components/ui/Badge.svelte';
  import Button from '../components/ui/Button.svelte';
  import ErrorState from '../components/ui/ErrorState.svelte';
  import Input from '../components/ui/Input.svelte';
  import Select from '../components/ui/Select.svelte';
  import Spinner from '../components/ui/Spinner.svelte';

  let { id, page }: { id: string; page: string } = $props();
  let result = $state<Reader | null>(null);
  let error = $state('');
  let loading = $state(true);
  let attempt = $state(0);
  let jump = $derived(Number(page));
  let stage: HTMLElement;
  let index = $derived(result?.pages.indexOf(page) ?? -1);
  let before = $derived(galleryUrl(id, index > 0 ? result?.pages[index - 1] : undefined));
  let after = $derived(galleryUrl(id, index !== -1 ? result?.pages[index + 1] : undefined));
  let highest = $derived(Number(result?.pages.at(-1) ?? 0));

  $effect(() => {
    const gallery = id;
    const number = page;
    const retry = attempt;
    void retry;
    const controller = new AbortController();
    loading = true;
    error = '';
    api.reader(gallery, number, controller.signal).then(data => {
      if (controller.signal.aborted) return;
      result = data;
      loading = false;
      stage.scrollTo(0, 0);
      if (data.nextImage) new Image().src = withBase(data.nextImage);
    }).catch(err => {
      if (!controller.signal.aborted) {
        loading = false;
        error = err instanceof Error ? err.message : String(err);
      }
    });
    return () => controller.abort();
  });

  function key(event: KeyboardEvent) {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key) || event.altKey || event.shiftKey || event.ctrlKey ||
      event.metaKey || (event.target instanceof Element && event.target.closest('input, button, select, textarea, a, [contenteditable]'))) return;
    event.preventDefault();
    navigate(event.key === 'ArrowLeft' ? before : after);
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

<div class="reader">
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
    </div>
  </header>
  <main bind:this={stage} class:original={preferences.readerMode === 'original'} class="stage" aria-busy={loading}>
    {#if error}
      <div class="reader-state"><ErrorState message={error} retry={() => attempt++} /></div>
    {:else if result?.image}
      <div class="canvas">
        <a href={withBase(after)} class="image-link" aria-label="Next image" onclick={turn}>
          <img src={withBase(result.image)} alt={'Page ' + result.page} draggable="false"
            onerror={() => error = 'The page image could not be loaded.'} />
        </a>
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
  .reader { height: 100dvh; display: grid; grid-template-rows: auto minmax(0, 1fr); background: #080f19; }
  header { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: var(--space-3); padding: 10px var(--space-4); background: var(--rail); border-bottom: 1px solid var(--line); }
  nav, form, .settings { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: var(--space-2); }
  .gallery { justify-self: start; }
  .settings { justify-self: end; }
  .current { color: var(--muted); font-size: var(--text-sm); white-space: nowrap; }
  form :global(input) { width: 66px; }
  .stage { min-height: 0; min-width: 0; container-type: size; overflow: auto; }
  .canvas { min-width: 100%; min-height: 100%; width: max-content; display: grid; place-items: center; padding: var(--space-4); }
  .image-link { display: block; line-height: 0; }
  img { display: block; max-width: calc(100cqw - 32px); max-height: calc(100cqh - 32px); width: auto; height: auto; }
  .original img { max-width: none; max-height: none; }
  .reader-state { padding: var(--space-5); max-width: 740px; margin: 0 auto; }
  .reader-state span { display: flex; gap: var(--space-2); align-items: center; color: var(--muted); }
  @media (max-width: 690px) {
    header { grid-template-columns: 1fr auto; padding: var(--space-2) var(--space-3); gap: var(--space-2); }
    nav { grid-column: 1 / -1; grid-row: 2; justify-self: center; }
    .settings { grid-column: 2; grid-row: 1; }
  }
</style>
