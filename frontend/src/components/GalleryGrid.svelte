<script lang="ts">
  import type { Snippet } from 'svelte';
  import { Download, MousePointer2, Trash2, X } from 'lucide-svelte';
  import type { Gallery } from '../api/types';
  import { applyBatch, downloads, refreshStatuses, stateFor } from '../features/downloads.svelte';
  import { marquee } from '../features/marquee';
  import { preferences, setGalleryColumns } from '../features/preferences.svelte';
  import { eligible } from '../features/selection';
  import type { Box, Point } from '../features/selection';
  import Button from './ui/Button.svelte';
  import Range from './ui/Range.svelte';
  import GalleryCard from './GalleryCard.svelte';
  import ContextMenu from './ui/ContextMenu.svelte';
  import Dialog from './ui/Dialog.svelte';

  let { items, toolbar }: { items: Gallery[]; toolbar?: Snippet<[Snippet]> } = $props();
  let selected = $state(new Set<string>());
  let box = $state<Box | null>(null);
  let anchor = $state<Point | null>(null);
  let selecting = $state(false);
  let confirmation = $state<{ ids: string[]; title?: string } | null>(null);
  let selectionButton = $state<HTMLButtonElement>();

  let gridWidth = $state(0);
  let availableColumns = $derived(gridWidth ? Math.max(2, Math.min(8, Math.floor((gridWidth + 12) / 142))) : 5);
  let columns = $derived(Math.min(availableColumns, preferences.galleryColumns));

  let chosen = $derived([...new Map(items.filter(item => selected.has(item.id)).map(item => [item.id, stateFor(item.state)])).values()]);
  let downloaded = $derived(chosen.filter(state => state.downloaded).length);
  let toDownload = $derived(eligible(chosen, 'download'));
  let toDelete = $derived(eligible(chosen, 'delete'));
  let popular = $derived(items.filter(item => item.section === 'popular'));
  let regular = $derived(items.filter(item => item.section !== 'popular'));

  function clear(restore = false) {
    selected = new Set();
    box = null;
    anchor = null;
    selecting = false;
    if (restore) selectionButton?.focus();
  }

  function toggle(id: string) {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    selected = next;
  }

  function open(event: MouseEvent) {
    const target = event.currentTarget as HTMLElement;
    if (!selected.size) {
      selecting = !selecting;
      return;
    }
    const bounds = target.getBoundingClientRect();
    anchor = { x: bounds.left, y: bounds.bottom };
  }

  function confirm(ids: string[], title?: string) {
    confirmation = { ids, title };
    anchor = null;
  }

  function batchDownload() {
    void applyBatch('download', toDownload);
    clear(true);
  }

  function batchDelete() {
    if (!confirmation) return;
    const { ids } = confirmation;
    confirmation = null;
    clear();
    void applyBatch('delete', ids);
  }

  function key(event: KeyboardEvent) {
    if (event.key === 'Escape' && !confirmation && !anchor && (selected.size || selecting)) {
      clear(true);
    }
  }

  $effect(() => {
    const ids = [...new Set(items.map(item => item.id))];
    if (!ids.length) return;
    const controller = new AbortController();
    let pending = false;
    async function sync() {
      if (document.hidden || pending) return;
      pending = true;
      try {
        for (let index = 0; index < ids.length && !controller.signal.aborted; index += 100) {
          await refreshStatuses(ids.slice(index, index + 100), controller.signal);
        }
      } catch (error) {
        if (!controller.signal.aborted) console.warn('Gallery status refresh failed', error);
      } finally {
        pending = false;
      }
    }
    const interval = setInterval(sync, 3000);
    return () => { controller.abort(); clearInterval(interval); };
  });
</script>

<svelte:window onkeydown={key} />

{#snippet selectionControl()}
  <div class="grid-actions">
    <Range label="Covers per row" min={1} max={availableColumns} value={columns} oninput={setGalleryColumns} />
    <Button bind:element={selectionButton} onclick={open} aria-expanded={!!anchor} aria-pressed={selecting && !selected.size}>
      <MousePointer2 size={15} />
      {selected.size ? `${selected.size} selected · Actions` : selecting ? 'Finish selecting' : 'Select galleries'}
    </Button>
  </div>
{/snippet}

{#if toolbar}{@render toolbar(selectionControl)}
{:else}<div class="selection-toolbar">{@render selectionControl()}</div>{/if}

{#snippet tiles(rows: Gallery[])}
  <div class="grid">
    {#each rows as item (item.id)}
      <GalleryCard {item} {selecting} selected={selected.has(item.id)} toggle={() => toggle(item.id)}
        remove={() => confirm([item.id], item.title)} />
    {/each}
  </div>
{/snippet}

<div class="gallery-list" bind:clientWidth={gridWidth} style:--columns={columns} use:marquee={{
  update(ids, area) { selected = ids; box = area; },
  complete(point) { box = null; if (selected.size) anchor = point; },
  cancel: clear,
}}>
  {#if popular.length}
    <section aria-label="Popular galleries">
      <h2>Popular now</h2>
      {@render tiles(popular)}
    </section>
  {/if}
  {#if regular.length}
    <section aria-label="Gallery results">
      {#if popular.length}<h2>Latest galleries</h2>{/if}
      {@render tiles(regular)}
    </section>
  {/if}
</div>

{#if box}
  <div class="marquee" style:left={box.left + 'px'} style:top={box.top + 'px'}
    style:width={box.right - box.left + 'px'} style:height={box.bottom - box.top + 'px'}>
    <span role="status">{selected.size} selected</span>
  </div>
{/if}

{#if anchor}
  <ContextMenu {anchor} close={() => clear(true)}>
    <div class="menu-summary">
      <strong>{selected.size} selected</strong>
      <span>{downloaded} downloaded · {selected.size - downloaded} not downloaded</span>
    </div>
    <Button tone="ghost" disabled={!toDownload.length || downloads.busy} onclick={batchDownload}>
      <Download size={16} /> Download items ({toDownload.length})
    </Button>
    <Button tone="ghost" disabled={!toDelete.length || downloads.busy} onclick={() => confirm(toDelete)}>
      <Trash2 size={16} /> Delete downloaded ({toDelete.length})
    </Button>
    <div class="menu-clear"><Button tone="ghost" onclick={() => clear(true)}><X size={16} /> Clear selection</Button></div>
  </ContextMenu>
{/if}

<Dialog count={confirmation?.ids.length ?? 0} title={confirmation?.title} onconfirm={batchDelete}
  oncancel={() => { confirmation = null; clear(); }} fallbackFocus={() => selectionButton} />

<style>
  .selection-toolbar { display: flex; justify-content: end; margin: 0 0 var(--space-3); }
  .grid-actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
  .gallery-list { min-width: 0; }
  .gallery-list:global([data-marquee-active]) { user-select: none; cursor: crosshair; }
  .gallery-list:global([data-marquee-active]) :global(a) { cursor: crosshair; }
  section + section { margin-top: var(--space-6); }
  h2 { margin-bottom: var(--space-3); }
  .grid { display: grid; grid-template-columns: repeat(var(--columns), minmax(0, 1fr)); gap: var(--space-3); }
  .marquee { position: fixed; z-index: var(--z-selection); pointer-events: none; border: 1px solid var(--brand); background: #59c9f528; }
  .marquee span { position: absolute; top: 5px; left: 5px; background: var(--brand); color: var(--brand-ink); font-size: var(--text-xs); padding: 2px 5px; border-radius: 4px; font-weight: 700; white-space: nowrap; }
  .menu-summary { display: grid; padding: 7px 8px 9px; border-bottom: 1px solid var(--line); margin-bottom: 4px; }
  .menu-summary span { color: var(--muted); font-size: var(--text-xs); }
  .menu-clear { border-top: 1px solid var(--line); margin-top: 4px; padding-top: 4px; }
  :global([aria-label="Batch actions"] .control) { width: 100%; justify-content: start; }
  :global([aria-label="Batch actions"] .control:has(.lucide-trash-2)) { color: var(--danger); }
</style>
