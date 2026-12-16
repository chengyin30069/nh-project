<script lang="ts">
  import { withBase } from '../app/paths';
  let { page, image, stage, displayed }: {
    page: string; image: string; stage: HTMLElement | undefined; displayed: (page: string) => void;
  } = $props();
  let frame: HTMLElement;
  let nearby = $state(false);
  let visible = $state(false);
  let loaded = $state(false);
  let failed = $state(false);
  let ratio = $state('2 / 3');

  $effect(() => {
    if (!stage) return;
    const loader = new IntersectionObserver(([entry]) => {
      nearby = entry.isIntersecting;
      if (!nearby) loaded = false;
    }, {root:stage,rootMargin:'100% 0px'});
    const reader = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
    }, {root:stage, threshold: .15});
    loader.observe(frame);
    reader.observe(frame);
    return () => { loader.disconnect(); reader.disconnect(); };
  });

  $effect(() => {
    if (visible && loaded && !failed) displayed(page);
  });
</script>

<figure bind:this={frame} data-reader-page={page} style:aspect-ratio={ratio} aria-label={'Page ' + page}>
  {#if nearby && !failed}
    <img src={withBase(image)} alt={'Page ' + page} draggable="false"
      onload={event => {
        const {naturalWidth, naturalHeight} = event.currentTarget as HTMLImageElement;
        if (naturalWidth && naturalHeight) ratio = naturalWidth + ' / ' + naturalHeight;
        loaded = true;
      }} onerror={() => failed = true} />
  {:else if failed}<button class="control" onclick={() => failed = false}>Retry page {page}</button>{/if}
</figure>

<style>
  figure { display: grid; place-items: center; width: min(100%, 920px); margin: 0 auto var(--space-2); background: var(--rail); }
  img { display: block; width: 100%; height: auto; }
</style>
