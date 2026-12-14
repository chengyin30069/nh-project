<script lang="ts">
  import { LoaderCircle } from 'lucide-svelte';
  let { size = 16 }: { size?: number } = $props();
</script>

<span class="spin" aria-hidden="true"><LoaderCircle {size} /></span>

<style>
  .spin { display: inline-grid; place-items: center; animation: turn 1s linear infinite; }
  @keyframes turn { to { transform: rotate(360deg); } }
</style>
