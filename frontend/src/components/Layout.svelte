<script lang="ts">
  import type { Snippet } from 'svelte';
  import { BookOpen, Compass, Download, Folder, Globe, LayoutGrid, ListOrdered, Menu, Settings2, Shuffle, Tags, Users, X } from 'lucide-svelte';
  import { classify, directories, withBase } from '../app/paths';
  import { downloads } from '../features/downloads.svelte';
  import SearchBar from './SearchBar.svelte';
  import IconButton from './ui/IconButton.svelte';
  import Tooltip from './ui/Tooltip.svelte';

  let { path, query, children }: { path: string; query: string; children: Snippet } = $props();
  let open = $state(false);
  let current = $derived(classify(path));
  let localNav = $derived(current.local ? '/downloads' : '');
  let count = $derived((downloads.queue?.counts.queued ?? 0) + (downloads.queue?.counts.running ?? 0));
  const sources = [
    { name: 'Discover', path: '/', icon: Compass },
    { name: 'Downloads', path: '/downloads/', icon: Folder },
    { name: 'Random 5', path: '/downloads/random/', icon: Shuffle },
    { name: 'Download queue', path: '/queue/', icon: ListOrdered },
  ];
  const taxonomy = [
    { key: 'tags', name: 'Tags', icon: Tags },
    { key: 'artists', name: 'Artists', icon: Users },
    { key: 'characters', name: 'Characters', icon: Users },
    { key: 'parodies', name: 'Parodies', icon: BookOpen },
    { key: 'groups', name: 'Groups', icon: Users },
    { key: 'languages', name: 'Languages', icon: Globe },
    { key: 'categories', name: 'Categories', icon: LayoutGrid },
  ];
</script>

<svelte:window onkeydown={event => { if (event.key === 'Escape') open = false; }} />
<a class="skip" href="#main-content">Skip to content</a>
<header class="topbar">
  <div class="identity">
    <div class="menu-toggle">
      <IconButton label={open ? 'Close navigation' : 'Open navigation'} aria-expanded={open} aria-controls="navigation" onclick={() => open = !open}>
        {#if open}<X size={19} />{:else}<Menu size={19} />{/if}
      </IconButton>
    </div>
    <a class="brand" href={withBase('/')} onclick={() => open = false}>
      <img src={withBase('/logo.png')} alt="" width="32" height="32" />
      <span>NH Library</span>
    </a>
  </div>
  <div class="top-search"><SearchBar {query} local={current.local} /></div>
  <Tooltip text="Download queue">
    <a class="queue-link control" href={withBase('/queue/')} aria-label={`Download queue${count ? ', ' + count + ' active' : ''}`} onclick={() => open = false}>
      <Download size={17} /><span>Queue</span>{#if count}<b>{count}</b>{/if}
    </a>
  </Tooltip>
</header>

<div class="layout">
  <aside id="navigation" class:open>
    <nav aria-label="Main navigation">
      <div class="nav-group">
        {#each sources as source (source.path)}
          {@const active = current.path === source.path.replace(/\/$/, '') || (source.path === '/' && current.path === '/') ||
            (source.name === 'Discover' && current.search && !current.local) ||
            (source.name === 'Downloads' && current.local && current.search)}
          <a href={withBase(source.path)} class:active aria-current={active ? 'page' : undefined} onclick={() => open = false}>
            <source.icon size={17} /> {source.name}
          </a>
        {/each}
      </div>
      <div class="nav-group taxonomies">
        <p>Classifications</p>
        {#each taxonomy as item (item.key)}
          {@const active = current.directory === item.key || current.taxonomy?.[1] === directories[item.key as keyof typeof directories]}
          <a href={withBase(localNav + '/' + item.key + '/')} class:active aria-current={active ? 'page' : undefined} onclick={() => open = false}>
            <item.icon size={16} /> {item.name}
          </a>
        {/each}
      </div>
      <div class="nav-group secondary">
        <a href={withBase('/settings/')} class:active={current.path === '/settings'} aria-current={current.path === '/settings' ? 'page' : undefined} onclick={() => open = false}><Settings2 size={17} /> Settings</a>
        <a href={withBase('/info/')}><BookOpen size={16} /> Info</a>
        <a href={withBase('/community/')}><Users size={16} /> Community</a>
      </div>
    </nav>
  </aside>
  {#if open}<button class="scrim" aria-label="Close navigation" onclick={() => open = false}></button>{/if}
  <main id="main-content" tabindex="-1">{@render children()}</main>
</div>

<style>
  .skip { position: fixed; z-index: var(--z-toast); top: 8px; left: 8px; padding: 8px 12px; background: var(--brand); color: var(--brand-ink); border-radius: var(--radius); }
  .skip:not(:focus) { clip-path: inset(50%); }
  .topbar { position: sticky; top: 0; z-index: var(--z-header); min-height: var(--header-height); display: grid; grid-template-columns: 203px minmax(0, 1fr) auto; align-items: center; gap: var(--space-5); background: var(--rail); border-bottom: 1px solid var(--line); padding-right: var(--space-5); }
  .identity { display: flex; align-items: center; gap: var(--space-2); padding-left: var(--space-4); }
  .brand { display: inline-flex; gap: 10px; align-items: center; font-weight: 740; letter-spacing: -.02em; font-size: 1.08rem; white-space: nowrap; }
  .brand img { width: 32px; height: 32px; object-fit: contain; }
  .top-search { min-width: 0; }
  .queue-link :global(svg) { color: var(--brand); }
  .queue-link b { color: var(--brand); }
  .layout { display: grid; grid-template-columns: 203px minmax(0, 1fr); min-height: calc(100dvh - var(--header-height)); }
  aside { background: var(--rail); border-right: 1px solid var(--line); }
  nav { position: sticky; top: var(--header-height); max-height: calc(100dvh - var(--header-height)); overflow-y: auto; padding: 16px 11px; }
  .nav-group { display: grid; gap: 3px; padding-bottom: var(--space-3); }
  .nav-group + .nav-group { border-top: 1px solid var(--line); padding-top: var(--space-3); }
  .nav-group p { color: var(--quiet); font-size: var(--text-xs); font-weight: 700; padding: 2px 10px; }
  .nav-group a { display: flex; align-items: center; gap: 10px; min-height: 36px; padding: 6px 10px; border-radius: var(--radius); color: var(--muted); font-weight: 610; font-size: var(--text-sm); }
  .nav-group a:hover { background: var(--surface); color: var(--ink); }
  .nav-group a.active { background: var(--brand-surface); color: var(--brand); }
  .secondary a { font-weight: 520; }
  main { min-width: 0; width: 100%; max-width: 1820px; margin: 0 auto; padding: var(--space-6) clamp(16px, 2.25vw, 38px) 48px; }
  main:focus { outline-offset: -4px; }
  .menu-toggle, .scrim { display: none; }
  @media (max-width: 900px) {
    .topbar { grid-template-columns: auto minmax(0, 1fr) auto; gap: var(--space-3); padding-right: var(--space-3); }
    .layout { grid-template-columns: minmax(0, 1fr); }
    .menu-toggle { display: block; }
    aside { display: none; position: fixed; z-index: var(--z-selection); inset: var(--header-height) auto 0 0; width: min(260px, 80vw); }
    aside.open { display: block; }
    .scrim { display: block; position: fixed; z-index: var(--z-header); inset: var(--header-height) 0 0; border: 0; background: #050c16a8; }
  }
  @media (max-width: 580px) {
    .topbar { grid-template-columns: 1fr auto; gap: 8px; padding: 8px 12px 9px; }
    .identity { padding-left: 0; }
    .top-search { grid-row: 2; grid-column: 1 / -1; }
    .topbar { --header-height: 94px; }
    :global(:root) { --header-height: 94px; }
    main { padding-top: var(--space-5); }
  }
</style>
