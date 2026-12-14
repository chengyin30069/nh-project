<script lang="ts">
  let { label, min, max, value, oninput }: {
    label: string; min: number; max: number; value: number; oninput: (value: number) => void;
  } = $props();
</script>

<label class="range">
  <span>{label}</span>
  <input type="range" aria-label={label} {min} {max} {value}
    oninput={event => oninput(event.currentTarget.valueAsNumber)} />
  <output aria-hidden="true">{value}</output>
</label>

<style>
  .range { display: inline-flex; align-items: center; gap: var(--space-2); min-height: 36px; padding: 0 8px; font-size: var(--text-sm); color: var(--muted); }
  span { white-space: nowrap; }
  input { margin: 0; width: clamp(64px, 8vw, 116px); height: 32px; cursor: pointer; }
  output { min-width: 2ch; color: var(--ink); font-weight: 650; text-align: right; }
</style>
