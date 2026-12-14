<script lang="ts">
  import type { HTMLInputAttributes } from 'svelte/elements';
  let { class: className = '', ...props }: HTMLInputAttributes = $props();
</script>

<input {...props} class={`field ${className}`} />
