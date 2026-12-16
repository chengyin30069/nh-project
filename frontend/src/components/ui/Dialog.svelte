<script lang="ts">
  import { Trash2 } from 'lucide-svelte';
  import Button from './Button.svelte';
  let { count, title, headingText, detail, confirmLabel, onconfirm, oncancel, fallbackFocus }: {
    count: number; title?: string; headingText?: string; detail?: string; confirmLabel?: string; onconfirm: () => void; oncancel: () => void;
    fallbackFocus?: () => HTMLElement | undefined;
  } = $props();
  const heading = $props.id();
  let dialog: HTMLDialogElement;
  let previousFocus: HTMLElement | null = null;

  function restoreFocus() {
    if (previousFocus?.isConnected && previousFocus !== document.body) previousFocus.focus();
    else fallbackFocus?.()?.focus();
  }

  $effect(() => {
    if (count && !dialog.open) {
      previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      dialog.showModal();
    }
    if (!count && dialog.open) dialog.close();
  });
</script>

<dialog bind:this={dialog} aria-labelledby={heading} onclose={restoreFocus} oncancel={event => { event.preventDefault(); oncancel(); }} onclick={event => { if (event.target === dialog) oncancel(); }}>
  <div class="body">
    <span class="icon"><Trash2 size={22} /></span>
    <h2 id={heading}>{headingText ?? ('Delete ' + count + (count === 1 ? ' gallery?' : ' galleries?'))}</h2>
    {#if title}<p class="muted">{title}</p>{/if}
    <p class="muted">{detail ?? ('The downloaded CBZ ' + (count === 1 ? 'archive' : 'archives') + ' and local cache will be removed.')}</p>
    <div class="actions">
      <Button onclick={oncancel} autofocus>Cancel</Button>
      <Button onclick={onconfirm} tone="danger">{confirmLabel ?? ('Delete ' + (count === 1 ? 'gallery' : count + ' galleries'))}</Button>
    </div>
  </div>
</dialog>

<style>
  dialog { color: var(--ink); background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-lg); width: min(430px, calc(100% - 32px)); padding: 0; box-shadow: var(--shadow); }
  dialog::backdrop { background: #050b14b8; }
  .body { display: grid; gap: var(--space-3); padding: var(--space-5); overflow-wrap: anywhere; }
  .icon { color: var(--danger); }
  .actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: var(--space-2); margin-top: var(--space-2); }
</style>
