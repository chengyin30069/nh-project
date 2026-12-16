<script lang="ts">
  import { onMount } from 'svelte';
  import { classify, withoutBase } from './paths';
  import { installRouter, route } from './router.svelte';
  import { downloads, refreshQueue } from '../features/downloads.svelte';
  import { syncPreferences } from '../features/preferences.svelte';
  import Layout from '../components/Layout.svelte';
  import CatalogPage from '../pages/CatalogPage.svelte';
  import ErrorState from '../components/ui/ErrorState.svelte';
  import Spinner from '../components/ui/Spinner.svelte';
  import Toast from '../components/ui/Toast.svelte';

  let path = $derived(withoutBase(route.url.pathname) ?? '/');
  let current = $derived(classify(path));
  let params = $derived(route.url.searchParams);
  const reader = () => import('../pages/ReaderPage.svelte');
  const detail = () => import('../pages/DetailPage.svelte');
  const queue = () => import('../pages/QueuePage.svelte');
  const library = () => import('../pages/LibraryPage.svelte');
  const settings = () => import('../pages/SettingsPage.svelte');

  onMount(() => {
    const removeRouter = installRouter();
    const removePreferences = syncPreferences();
    const controller = new AbortController();
    function poll() { if (!document.hidden) void refreshQueue(controller.signal); }
    poll();
    const interval = setInterval(poll, 3000);
    document.addEventListener('visibilitychange', poll);
    return () => {
      removeRouter();
      removePreferences();
      controller.abort();
      clearInterval(interval);
      document.removeEventListener('visibilitychange', poll);
    };
  });
</script>

{#snippet loading()}
  <div class="page-loading" role="status"><Spinner /> Loading page</div>
{/snippet}

{#if current.gallery?.[2]}
  {@const id = current.gallery[1]}
  {@const page = current.gallery[2]}
  {#await reader()}{@render loading()}
  {:then module}<module.default {id} {page} />
  {:catch}<ErrorState message="The reader could not be loaded." retry={() => location.reload()} />{/await}
{:else}
  <Layout {path} query={current.search ? params.get('q') ?? '' : ''}>
    {#if current.catalog}
      <CatalogPage {path} {params} />
    {:else if current.gallery}
      {@const id = current.gallery[1]}
      {#key id}
        {#await detail()}{@render loading()}
        {:then module}<module.default {id} />
        {:catch}<ErrorState message="Gallery details could not be loaded." retry={() => location.reload()} />{/await}
      {/key}
    {:else if current.path === '/queue'}
      {#await queue()}{@render loading()}
      {:then module}<module.default />
      {:catch}<ErrorState message="The queue could not be loaded." retry={() => location.reload()} />{/await}
    {:else if current.path === '/reading' || current.path === '/collections'}
      {#await library()}{@render loading()}
      {:then module}<module.default reading={current.path === '/reading'} {params} />
      {:catch}<ErrorState message="The library tools could not be loaded." retry={() => location.reload()} />{/await}
    {:else if current.path === '/settings'}
      {#await settings()}{@render loading()}
      {:then module}<module.default />
      {:catch}<ErrorState message="Settings could not be loaded." retry={() => location.reload()} />{/await}
    {/if}
  </Layout>
{/if}

{#if downloads.toast}
  <Toast message={downloads.toast.text} error={downloads.toast.error} close={() => downloads.toast = null} />
{/if}

<style>
  .page-loading { display: flex; align-items: center; gap: var(--space-2); color: var(--muted); padding: var(--space-4); }
</style>
