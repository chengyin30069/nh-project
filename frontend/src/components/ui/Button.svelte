<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { HTMLButtonAttributes } from 'svelte/elements';

  let { children, tone = 'default', class: className = '', element = $bindable(), type = 'button', ...props }:
    HTMLButtonAttributes & { children: Snippet; element?: HTMLButtonElement; tone?: 'default' | 'primary' | 'danger' | 'ghost' } = $props();
</script>

<button bind:this={element} {...props} {type} class={`control ${tone} ${className}`}>{@render children()}</button>
