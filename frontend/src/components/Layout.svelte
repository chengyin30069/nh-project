<script lang="ts">
  import type { Snippet } from 'svelte';
  import { BookOpen, ChevronDown, Compass, Download, Folder, FolderHeart, Settings2, Shuffle, Tags } from 'lucide-svelte';
  import { classify, directories, withBase } from '../app/paths';
  import { downloads } from '../features/downloads.svelte';
  import SearchBar from './SearchBar.svelte';

  let { path, query, children }: { path: string; query: string; children: Snippet } = $props();
  let current = $derived(classify(path));
  let localNav = $derived(current.local ? '/downloads' : '');
  let count = $derived((downloads.queue?.counts.queued ?? 0) + (downloads.queue?.counts.running ?? 0));
  let headerHeight = $state(0);
  let taxonomyMenu: HTMLDetailsElement;
  const sources = [
    { name: 'Discover', path: '/', icon: Compass },
    { name: 'Downloads', path: '/downloads/', icon: Folder },
    { name: 'Random downloads', path: '/downloads/random/', icon: Shuffle },
    { name: 'Reading', path: '/reading/', icon: BookOpen },
    { name: 'Collections', path: '/collections/', icon: FolderHeart },
  ];

  function closeTaxonomy(event: KeyboardEvent) {
    if (event.key !== 'Escape' || !taxonomyMenu.open) return;
    taxonomyMenu.open = false;
    taxonomyMenu.querySelector('summary')?.focus();
  }
</script>

<svelte:window onkeydown={closeTaxonomy} />
<div class="workspace" style:--header-height={headerHeight ? headerHeight + 'px' : undefined}>
  <a class="skip" href="#main-content">Skip to content</a>
  <header class="topbar" bind:offsetHeight={headerHeight}>
    <div class="masthead shell">
      <a class="brand" href={withBase('/')}>
        <img src={withBase('/logo.png')} alt="" width="32" height="32" />
        <span>NH Library</span>
      </a>
      <div class="top-search"><SearchBar {query} local={current.local} /></div>
      <div class="utilities">
        <a class="control" href={withBase('/queue/')} aria-label={`Download queue${count ? ', ' + count + ' active' : ''}`}>
          <Download size={16} /><span>Queue</span>{#if count}<b>{count}</b>{/if}
        </a>
        <a class="control icon" href={withBase('/settings/')} aria-label="Settings"
          title="Settings" aria-current={current.path === '/settings' ? 'page' : undefined}><Settings2 size={18} /></a>
      </div>
    </div>

    <nav class="routes shell" aria-label="Main navigation">
      {#each sources as source (source.path)}
        {@const active = current.path === (source.path.replace(/\/$/, '') || '/') ||
          (current.search && source.path === (current.local ? '/downloads/' : '/'))}
        <a class:active aria-current={active ? 'page' : undefined} aria-label={source.name} href={withBase(source.path)}>
          <source.icon size={16} /> {source.name === 'Random downloads' ? 'Random' : source.name}
        </a>
      {/each}
      <details bind:this={taxonomyMenu} class="taxonomy" onfocusout={event => {
        if (event.relatedTarget instanceof Node && !taxonomyMenu.contains(event.relatedTarget)) taxonomyMenu.open = false;
      }}>
        <summary class:active={!!current.directory || !!current.taxonomy}><Tags size={16} /> Classifications <ChevronDown size={14} /></summary>
        <div class="taxonomy-menu">
          {#each Object.entries(directories) as [key, kind] (key)}
            {@const active = current.directory === key || current.taxonomy?.[1] === kind}
            <a class:active aria-current={active ? 'page' : undefined} href={withBase(localNav + '/' + key + '/')}
              onclick={() => taxonomyMenu.open = false}>{key[0].toUpperCase() + key.slice(1)}</a>
          {/each}
        </div>
      </details>
    </nav>
  </header>
  <main class="shell" id="main-content" tabindex="-1">{@render children()}</main>
</div>

<style>
  .workspace { isolation: isolate; position: relative; min-height: 100dvh; }
  .workspace::before { content: ''; position: absolute; z-index: -1; inset: 0 0 auto; height: min(650px, 90vh); pointer-events: none;
    background: radial-gradient(ellipse at 28% 18%, #286e621f, transparent 65%),
      radial-gradient(ellipse at 84% 3%, #6c59ad30, transparent 62%),
      radial-gradient(circle, #a7b9fa26 1px, transparent 1.5px);
    background-size: auto, auto, 24px 24px; mask-image: linear-gradient(#000 16%, transparent 100%);
    animation: drift 22s ease-in-out infinite alternate; }
  @keyframes drift { to { transform: translateY(14px); opacity: .65; } }
  @media (prefers-reduced-motion: reduce) { .workspace::before { animation: none; } }
  .shell { width: 100%; max-width: 1720px; margin-inline: auto; padding-inline: clamp(14px, 3vw, 52px); }
  .skip { position: fixed; z-index: var(--z-toast); top: 8px; left: 8px; padding: 8px 12px; background: var(--brand); color: var(--brand-ink); border-radius: var(--radius); }
  .skip:not(:focus) { clip-path: inset(50%); }
  .topbar { position: sticky; top: 0; z-index: var(--z-header); border-bottom: 1px solid var(--line); background: var(--rail); box-shadow: 0 6px 24px #05050e54; }
  .masthead { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: var(--space-5); padding-block: 12px; min-height: 62px; }
  .brand { display: inline-flex; gap: 10px; align-items: center; font-weight: 750; letter-spacing: -.03em; font-size: 1.1rem; white-space: nowrap; }
  .brand img { width: auto; max-width: 64px; height: 30px; object-fit: contain; }
  .top-search { min-width: 0; justify-self: center; width: min(100%, 640px); }
  .top-search :global(form) { width: 100%; }
  .utilities { display: flex; gap: var(--space-2); align-items: center; }
  .utilities :global(svg), .utilities b { color: var(--brand); }
  .utilities a[aria-current] { border-color: var(--brand); }
  .routes { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); padding-block: 0 8px; }
  .routes a, .routes summary { display: flex; align-items: center; gap: 7px; min-height: 34px; padding: 5px 10px; border-radius: var(--radius); white-space: nowrap; color: var(--muted); font-size: var(--text-sm); font-weight: 630; transition: background var(--fast), color var(--fast); }
  .routes a:hover, .routes summary:hover { color: var(--ink); background: var(--surface); }
  .routes .active { color: var(--brand); background: var(--brand-surface); }
  .taxonomy { position: relative; }
  .taxonomy summary { list-style: none; }
  .taxonomy summary::-webkit-details-marker { display: none; }
  .taxonomy-menu { position: absolute; top: calc(100% + 8px); left: 0; display: grid; min-width: 157px; padding: 5px; border: 1px solid var(--line); border-radius: var(--radius-lg); background: var(--surface); box-shadow: var(--shadow); }
  main { min-width: 0; padding-block: var(--space-6) 48px; }
  main:focus { outline-offset: -4px; }
  @media (max-width: 680px) {
    .masthead { grid-template-columns: minmax(0, 1fr) auto; gap: var(--space-2); }
    .top-search { grid-row: 2; grid-column: 1 / -1; }
    .routes { gap: 4px; }
    .routes a, .routes summary { padding-inline: 7px; }
    .routes > a > :global(svg), .taxonomy summary :global(.lucide-tags) { display: none; }
    .taxonomy-menu { left: auto; right: 0; }
    main { padding-top: var(--space-5); }
  }
</style>
