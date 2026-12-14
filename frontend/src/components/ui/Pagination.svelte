<script lang="ts">
  import { ChevronLeft, ChevronRight } from 'lucide-svelte';
  import { withBase } from '../../app/paths';
  import { navigate } from '../../app/router.svelte';
  import Input from './Input.svelte';
  import Button from './Button.svelte';
  let { page, pages, url }: { page: number; pages: number; url: (page: number) => string } = $props();
  let jump = $derived(page);

  function onsubmit(event: SubmitEvent) {
    event.preventDefault();
    if (Number.isInteger(jump) && jump >= 1 && jump <= pages) navigate(url(jump));
  }
</script>

{#if pages > 1}
  <nav aria-label="Pagination">
    {#if page > 1}<a class="control icon" aria-label="Previous page" href={withBase(url(page - 1))}><ChevronLeft size={18} /></a>
    {:else}<Button class="icon" aria-label="Previous page" disabled><ChevronLeft size={18} /></Button>{/if}
    <span>Page {page.toLocaleString()} of {pages.toLocaleString()}</span>
    {#if page < pages}<a class="control icon" aria-label="Next page" href={withBase(url(page + 1))}><ChevronRight size={18} /></a>
    {:else}<Button class="icon" aria-label="Next page" disabled><ChevronRight size={18} /></Button>{/if}
    <form {onsubmit}>
      <Input aria-label="Page number" type="number" min={1} max={pages} value={jump} required oninput={event => jump = event.currentTarget.valueAsNumber} />
      <Button type="submit">Go</Button>
    </form>
  </nav>
{/if}

<style>
  nav, form { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: var(--space-2); }
  nav { border-top: 1px solid var(--line); padding-top: var(--space-4); margin-top: var(--space-5); color: var(--muted); font-size: var(--text-sm); }
  form { margin-inline-start: var(--space-2); }
  form :global(input) { width: 74px; }
</style>
