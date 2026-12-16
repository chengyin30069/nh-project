<script lang="ts">
  import CollectionPicker from './CollectionPicker.svelte';
  import type { Snippet } from 'svelte';
  import { Download, MousePointer2, Trash2, X } from 'lucide-svelte';
  import type { Gallery } from '../api/types';
  import { applyBatch, downloads, refreshStatuses, stateFor } from '../features/downloads.svelte';
  import { marquee } from '../features/marquee';
  import { preferences, setGalleryColumns } from '../features/preferences.svelte';
  import { eligible } from '../features/selection';
  import type { Box } from '../features/selection';
  import Button from './ui/Button.svelte';
  import Range from './ui/Range.svelte';
  import GalleryCard from './GalleryCard.svelte';
  import Dialog from './ui/Dialog.svelte';

  let { items, toolbar }: { items: Gallery[]; toolbar?: Snippet<[Snippet]> } = $props();
  let selected = $state(new Set<string>());
  let box = $state<Box | null>(null);
  let dragBase: Set<string> | null = null;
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

  function finishDrag() {
    dragBase = null;
    box = null;
  }

  function clearSelection() {
    selected = new Set();
    finishDrag();
  }

  function exitSelection(restore = false) {
    clearSelection();
    selecting = false;
    if (restore) selectionButton?.focus();
  }

  function toggle(id: string) {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    selected = next;
  }

  function toggleMode() {
    if (selecting) exitSelection();
    else selecting = true;
  }

  function confirm(ids: string[], title?: string) {
    confirmation = { ids, title };
  }

  function batchDownload() {
    void applyBatch('download', toDownload);
    clearSelection();
    selectionButton?.focus({ preventScroll: true });
  }

  function batchDelete() {
    if (!confirmation) return;
    const { ids } = confirmation;
    confirmation = null;
    clearSelection();
    void applyBatch('delete', ids);
  }

  function key(event: KeyboardEvent) {
    if (confirmation || document.querySelector('dialog[open]')) return;
    if (event.key === 'Escape' && selecting) {
      exitSelection(true);
    } else if (event.key.toLowerCase() === 's' && !event.repeat && !event.isComposing &&
        !event.ctrlKey && !event.metaKey && !event.altKey &&
        !(event.target instanceof Element && event.target.closest('input,textarea,select,[contenteditable],[role="textbox"]'))) {
      event.preventDefault();
      toggleMode();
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
    <Button bind:element={selectionButton} onclick={toggleMode} aria-pressed={selecting}
      aria-keyshortcuts="S" tone={selecting ? 'primary' : 'default'}>
      <MousePointer2 size={15} />
      {selecting ? 'Exit selection' : 'Select galleries'} <kbd aria-hidden="true">S</kbd>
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

{#if selecting}
  <section class="batch-bar" aria-label="Batch actions">
    <span role="status"><strong>{selected.size} selected</strong></span>
    <div class="batch-buttons">
      <CollectionPicker ids={[...selected]} />
      <Button tone="primary" disabled={!toDownload.length || downloads.busy} onclick={batchDownload}>
        <Download size={16} /> Download items ({toDownload.length})
      </Button>
      <Button tone="danger" disabled={!toDelete.length || downloads.busy} onclick={() => confirm(toDelete)}>
        <Trash2 size={16} /> Delete downloaded ({toDelete.length})
      </Button>
      <Button tone="ghost" disabled={!selected.size} onclick={clearSelection}>
        <X size={16} /> Clear selection
      </Button>
    </div>
  </section>
{/if}

<div class="gallery-list" class:selecting bind:clientWidth={gridWidth} style:--columns={columns} use:marquee={{
  enabled: selecting,
  update(ids, area) {
    dragBase ??= selected;
    const next = new Set(dragBase);
    for (const id of ids) {
      if (!next.delete(id)) next.add(id);
    }
    selected = next;
    box = area;
  },
  complete: finishDrag,
  cancel() {
    if (dragBase) selected = dragBase;
    finishDrag();
  },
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

<Dialog count={confirmation?.ids.length ?? 0} title={confirmation?.title} onconfirm={batchDelete}
  oncancel={() => confirmation = null} fallbackFocus={() => selectionButton} />

<style>
  .selection-toolbar { display: flex; justify-content: end; margin: 0 0 var(--space-3); }
  .grid-actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
  .gallery-list { min-width: 0; }
  .selecting { user-select: none; cursor: crosshair; }
  .gallery-list:global([data-marquee-active]) :global(:is(a, [data-marquee-cover])) { cursor: crosshair; }
  .gallery-list section + section { margin-top: var(--space-6); }
  h2 { margin-bottom: var(--space-3); }
  .grid { display: grid; grid-template-columns: repeat(var(--columns), minmax(0, 1fr)); gap: var(--space-3); }
  .marquee { position: fixed; z-index: var(--z-selection); pointer-events: none; border: 1px solid var(--brand); background: #66e4ce28; }
  .marquee span { position: absolute; top: 5px; left: 5px; background: var(--brand); color: var(--brand-ink); font-size: var(--text-xs); padding: 2px 5px; border-radius: 4px; font-weight: 700; white-space: nowrap; }
  kbd { font: inherit; font-size: var(--text-xs); border: 1px solid currentColor; border-radius: 4px; min-width: 17px; text-align: center; opacity: .8; }
  .batch-bar { position: sticky; top: var(--header-height); z-index: 15; display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2) var(--space-4); padding: var(--space-2) var(--space-3); margin-bottom: var(--space-3); background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-lg); box-shadow: var(--shadow); }
  .batch-bar strong { color: var(--brand); font-size: var(--text-sm); }
  .batch-buttons { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
</style>
