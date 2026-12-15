<script lang="ts">
  import { AlertCircle, Check, Clock3, Download, Trash2 } from 'lucide-svelte';
  import { galleryUrl, withBase } from '../app/paths';
  import type { Gallery } from '../api/types';
  import { applyBatch, downloads, stateFor } from '../features/downloads.svelte';
  import Cover from './Cover.svelte';
  import Badge from './ui/Badge.svelte';
  import IconButton from './ui/IconButton.svelte';
  import Spinner from './ui/Spinner.svelte';

  let { item, selected, selecting, toggle, remove }: {
    item: Gallery; selected: boolean; selecting: boolean; toggle: () => void; remove: () => void;
  } = $props();
  const flags: Record<string, [string, string]> = { chinese: ['🇹🇼', 'Chinese'], japanese: ['🇯🇵', 'Japanese'], english: ['🇬🇧', 'English'] };
  const uncensored = /decensored|uncensored|[無无][碼码修]|モザイク(?:なし|無し)/i;
  let status = $derived(stateFor(item.state));
  let busy = $derived(status.status === 'queued' || status.status === 'running');
  let unavailable = $derived(!status.downloaded && status.status === 'failed');
  let href = $derived(withBase(galleryUrl(item.id)));
</script>

<article class:selected data-gallery-id={item.id} data-selected={selected}>
  {#snippet artwork()}
    <div class="artwork">
      <Cover src={item.thumbnail} fallback={status.downloaded ? '/catalog-thumbnail/' + item.id : ''} />
      <div class="labels">
        {#if uncensored.test(item.title + ' ' + (item.secondaryTitle ?? ''))}<Badge tone="violet">Decensored</Badge>{/if}
      </div>
      {#if selecting}
        <button class="cover-select" type="button" data-marquee-cover aria-label={'Select ' + item.title}
          aria-pressed={selected} onclick={toggle}>
          <span class="check" aria-hidden="true">{#if selected}<Check size={16} />{/if}</span>
        </button>
      {/if}
    </div>
  {/snippet}

  {#if selecting}
    {@render artwork()}
    <a class="gallery-link name" {href} target="_blank" rel="noopener" draggable="false">{item.title}</a>
  {:else}
    <a class="gallery-link" {href} draggable="false" title={item.title}>
      {@render artwork()}
      <span class="name">{item.title}</span>
    </a>
  {/if}

  <div class="card-meta">
    <span class="meta" title={status.error ?? undefined}>
      {#if status.downloaded}<Check size={14} class="success" /> <span>Downloaded</span>
      {:else if status.status === 'running'}<Spinner size={13} /> <span>Downloading</span>
      {:else if status.status === 'queued'}<Clock3 size={13} /> <span>Queued</span>
      {:else if unavailable}<AlertCircle size={13} class="error" /> <span>Failed</span>
      {:else}<span>#{item.id}</span>{/if}
      {#each [...new Set(item.languages)] as language (language)}
        {@const flag = flags[language]}
        {#if flag}<span class="flag" title={flag[1]} aria-label={flag[1]} role="img">{flag[0]}</span>{/if}
      {/each}
    </span>
    {#if status.downloaded}
      <IconButton label={`Delete ${item.title}`} tone="danger" disabled={busy || downloads.busy} onclick={remove}><Trash2 size={15} /></IconButton>
    {:else}
      <IconButton label={`${unavailable ? 'Retry download' : 'Download'} ${item.title}`} tone="primary" disabled={busy || downloads.busy}
        onclick={() => void applyBatch('download', [item.id])}><Download size={15} /></IconButton>
    {/if}
  </div>
</article>

<style>
  article { position: relative; min-width: 0; display: flex; flex-direction: column; background: var(--rail); border: 1px solid var(--line); border-radius: var(--radius-lg); transition: border-color var(--fast); }
  article:hover, article:focus-within { border-color: var(--quiet); }
  article.selected { border-color: var(--brand); outline: 2px solid var(--brand); outline-offset: 1px; }
  .gallery-link { display: block; flex: 1; border-radius: inherit; touch-action: pan-y pinch-zoom; }
  .artwork { position: relative; aspect-ratio: 5 / 7; overflow: hidden; border-radius: calc(var(--radius-lg) - 1px) calc(var(--radius-lg) - 1px) 0 0; }
  .artwork :global(img) { transition: transform 240ms ease-out; }
  article:hover .artwork :global(img) { transform: scale(1.025); }
  .name { display: block; overflow-wrap: anywhere; margin: 9px 10px 0; min-height: 2.7em; color: var(--ink); font-weight: 650; line-height: 1.35; font-size: var(--text-sm); }
  .labels { position: absolute; bottom: 7px; left: 7px; max-width: calc(100% - 14px); }
  .card-meta { display: flex; min-width: 0; align-items: center; justify-content: space-between; gap: var(--space-1); padding: 2px 7px 5px 10px; }
  .meta { display: flex; flex-wrap: wrap; min-width: 0; align-items: center; gap: var(--space-1); color: var(--muted); font-size: var(--text-xs); }
  .meta :global(svg) { flex-shrink: 0; }
  .meta :global(.success) { color: var(--success); }
  .meta :global(.error) { color: var(--danger); }
  .flag { line-height: 1; }
  .card-meta :global(.control) { width: 33px; min-height: 33px; }
  .cover-select { position: absolute; inset: 0; width: 100%; border: 0; padding: 0; background: transparent; touch-action: pan-y pinch-zoom; }
  .cover-select:focus-visible { outline-offset: -3px; }
  .check { position: absolute; top: 8px; left: 8px; background: var(--surface); color: var(--ink); width: 28px; height: 28px; border: 1px solid var(--muted); border-radius: 5px; display: grid; place-items: center; padding: 0; }
  .cover-select[aria-pressed="true"] .check { background: var(--brand); border-color: var(--brand); color: var(--brand-ink); }
  @media (pointer: coarse) { .card-meta :global(.control) { width: 44px; min-height: 44px; } }
</style>
