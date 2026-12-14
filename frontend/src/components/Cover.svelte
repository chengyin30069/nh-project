<script lang="ts">
  import { ImageOff } from 'lucide-svelte';
  import { withBase } from '../app/paths';
  let { src, fallback = '', alt = '', eager = false }:
    { src: string; fallback?: string; alt?: string; eager?: boolean } = $props();
  let failed = $state('');
  let secondFailed = $state('');
  let active = $derived(src && src !== failed ? src : fallback !== src && fallback !== secondFailed ? fallback : '');
</script>

<div class="cover">
  {#if active}
    {#key active}<img src={withBase(active)} {alt} loading={eager ? 'eager' : 'lazy'} decoding="async" draggable="false"
      onerror={() => { if (active === src) failed = src; else secondFailed = fallback; }} />{/key}
  {:else}
    <span class="placeholder" aria-label={alt || 'Cover unavailable'} role="img"><ImageOff size={25} /></span>
  {/if}
</div>

<style>
  .cover { display: grid; place-items: center; width: 100%; height: 100%; min-height: 0; background: var(--raised); overflow: hidden; }
  img { display: block; width: 100%; height: 100%; object-fit: contain; }
  .placeholder { color: var(--quiet); }
</style>
