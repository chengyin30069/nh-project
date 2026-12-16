<script lang="ts">
  import { KeyRound } from 'lucide-svelte';
  import { api } from '../api/client';
  import { preferences, setReaderMode, setReaderKeys } from '../features/preferences.svelte';
  import StoragePanel from '../components/StoragePanel.svelte';
  import Button from '../components/ui/Button.svelte';
  import Select from '../components/ui/Select.svelte';

  let cookie = $state('');
  let userAgent = $state('');
  let saving = $state(false);
  let feedback = $state('');
  let failed = $state(false);

  async function save(event: SubmitEvent) {
    event.preventDefault();
    if (saving) return;
    saving = true;
    feedback = '';
    try {
      await api.updateUpstream(cookie, userAgent);
      cookie = '';
      userAgent = '';
      failed = false;
      feedback = 'Updated. New requests will use these headers.';
    } catch (error) {
      failed = true;
      feedback = error instanceof Error ? error.message : 'Could not update the upstream headers.';
    } finally {
      saving = false;
    }
  }
</script>

<svelte:head><title>Settings · NH Library</title></svelte:head>
<h1>Settings</h1>
<section class="upstream" aria-labelledby="upstream-heading">
  <h2 id="upstream-heading"><KeyRound size={18} /> Upstream connection</h2>
  <p class="muted" id="upstream-note">Enter the headers you want to replace. Blank fields keep their current value. Changes take effect immediately and last until the server stops.</p>
  <form onsubmit={save} autocomplete="off" aria-describedby="upstream-note">
    <label for="upstream-cookie">Cookie</label>
    <input class="field" id="upstream-cookie" type="password" bind:value={cookie} disabled={saving}
      autocomplete="new-password" spellcheck="false" autocapitalize="off" />
    <label for="upstream-user-agent">User-Agent</label>
    <input class="field" id="upstream-user-agent" type="text" bind:value={userAgent} disabled={saving}
      spellcheck="false" autocapitalize="off" />
    <div class="form-actions">
      <Button type="submit" tone="primary" disabled={saving || (!cookie.trim() && !userAgent.trim())}>{saving ? 'Saving…' : 'Save headers'}</Button>
      {#if feedback}<span class:error={failed} role={failed ? 'alert' : 'status'}>{feedback}</span>{/if}
    </div>
  </form>
</section>
<section class="reader">
  <h2>Reader</h2>
  <div>
    <label for="reader-mode">Default page size</label>
    <Select id="reader-mode" label="Default page size" value={preferences.readerMode}
      onchange={event => setReaderMode(event.currentTarget.value === 'original' ? 'original' : 'fit')}>
      <option value="fit">Fit page</option><option value="original">Original size</option>
    </Select>
  </div>
  <div>
    <label for="reader-keys">Page-turn shortcuts</label>
    <Select id="reader-keys" label="Page-turn shortcuts" value={preferences.readerKeys}
      onchange={event => setReaderKeys(event.currentTarget.value)}>
      <option value="arrows">← / →</option><option value="ad">A / D</option><option value="hl">H / L</option>
    </Select>
  </div>
</section>
<StoragePanel />
<style>
  h1 { margin-bottom: var(--space-5); }
  section { max-width: 740px; border: 1px solid var(--line); border-radius: var(--radius-lg); background: var(--rail); padding: clamp(16px, 3vw, 28px); margin-bottom: var(--space-4); }
  h2 { display: flex; align-items: center; gap: var(--space-2); }
  h2 :global(svg) { color: var(--brand); }
  p { margin-top: var(--space-2); }
  form { display: grid; gap: 7px; margin-top: var(--space-5); }
  form label { font-size: var(--text-sm); font-weight: 650; }
  input + label, .form-actions { margin-top: var(--space-2); }
  .form-actions, .reader div { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-3); }
  .reader div { justify-content: space-between; padding-top: var(--space-3); }
  .form-actions span { color: var(--brand); }
  .form-actions .error { color: var(--danger); }
</style>
