<script lang="ts">
  import type { ComponentProps } from 'svelte';
  import Button from './Button.svelte';
  let { label, children, ...props }: Omit<ComponentProps<typeof Button>, 'class' | 'element'> & { label: string } = $props();
</script>

<Button {...props} class="icon" aria-label={label} title={label}>{@render children()}</Button>
