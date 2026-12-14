<script lang="ts">
  import { withBase } from '../app/paths';
  import { preferences, setReaderMode } from '../features/preferences.svelte';
  import Dropdown from '../components/ui/Dropdown.svelte';
  import Select from '../components/ui/Select.svelte';
</script>

<svelte:head><title>Settings · NH Library</title></svelte:head>
<h1>Settings</h1>
<section>
  <h2>Reader</h2>
  <div>
    <label for="reader-mode">Default page size</label>
    <Select id="reader-mode" label="Default page size" value={preferences.readerMode}
      onchange={event => setReaderMode(event.currentTarget.value === 'original' ? 'original' : 'fit')}>
      <option value="fit">Fit page</option><option value="original">Original size</option>
    </Select>
  </div>
</section>
<section>
  <h2>About</h2>
  <div>
    <span>NH Library</span>
    <Dropdown label="Upstream links">
      <a class="control ghost" href={withBase('/info/')}>Information</a>
      <a class="control ghost" href={withBase('/community/')}>Community</a>
    </Dropdown>
  </div>
</section>

<style>
  h1 { margin-bottom: var(--space-5); }
  section { max-width: 740px; border-top: 1px solid var(--line); padding: var(--space-4) 0; }
  section div { display: flex; align-items: center; flex-wrap: wrap; justify-content: space-between; gap: var(--space-3); padding: var(--space-3) 0 0; }
</style>
