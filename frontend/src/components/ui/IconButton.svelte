<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { HTMLButtonAttributes } from 'svelte/elements';
  import Button from './Button.svelte';
  let { label, children, ...props }: HTMLButtonAttributes & { label: string; children: Snippet } = $props();
</script>

<Button {...props} class="icon" aria-label={label} title={label}>{@render children()}</Button>
