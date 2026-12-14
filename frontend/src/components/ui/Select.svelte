<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { HTMLSelectAttributes } from 'svelte/elements';
  let { label, children, ...props }: HTMLSelectAttributes & { label: string; children: Snippet } = $props();
</script>

<select {...props} class="field" aria-label={label}>
  {@render children()}
</select>
