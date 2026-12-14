<script lang="ts">
  import { Search, X } from 'lucide-svelte';
  import { navigate } from '../app/router.svelte';
  import { urlWith } from '../app/paths';
  let { query, local }: { query: string; local: boolean } = $props();
  let value = $derived(query);
  let timer: ReturnType<typeof setTimeout>;
  let composing = false;

  function search(replace = false) {
    clearTimeout(timer);
    navigate(urlWith(local ? '/downloads/search/' : '/search/', { q: value.trim() }), { replace });
  }

  function debounce() {
    clearTimeout(timer);
    if (composing) return;
    timer = setTimeout(() => {
      if (value.trim() !== query) search();
    }, 420);
  }

  $effect(() => {
    const current = query;
    void current;
    return () => clearTimeout(timer);
  });
</script>

<form role="search" aria-label="Gallery search" onsubmit={event => { event.preventDefault(); search(); }}>
  <button type="submit" aria-label="Search galleries"><Search size={18} /></button>
  <input type="search" aria-label="Search galleries" placeholder={local ? 'Search downloaded galleries' : 'Search title, artist, or tag'}
    maxlength={300} bind:value oninput={debounce} oncompositionstart={() => composing = true}
    oncompositionend={() => { composing = false; debounce(); }} />
  {#if value}
    <button type="button" aria-label="Clear search" onclick={() => { value = ''; search(); }}><X size={16} /></button>
  {/if}
</form>

<style>
  form { display: flex; align-items: center; gap: 2px; min-width: 0; width: min(100%, 500px); background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); }
  form:focus-within { border-color: var(--brand); }
  button { border: 0; background: transparent; display: grid; place-items: center; color: var(--muted); min-width: 36px; min-height: 38px; border-radius: var(--radius); }
  button:hover { color: var(--brand); }
  input { min-width: 0; width: 100%; background: transparent; color: var(--ink); border: 0; height: 38px; padding: 0 4px; font-size: var(--text-sm); }
  input:focus { outline: none; }
  input::placeholder { color: var(--quiet); }
  input::-webkit-search-cancel-button { display: none; }
</style>
