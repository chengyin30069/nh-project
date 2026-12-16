<script lang="ts">
  import { HardDrive } from 'lucide-svelte';
  import { downloads } from '../features/downloads.svelte';
  import { api } from '../api/client';
  import type { MaintenanceTask, PageResult, StorageStatus } from '../api/types';
  import Button from './ui/Button.svelte';
  import Dialog from './ui/Dialog.svelte';

  let storage = $state<StorageStatus>();
  let tasks = $state<MaintenanceTask[]>([]);
  let report = $state<PageResult<{id: string; reason: string}>>();
  let pending = $state<PageResult<{id: string; title: string; error: string | null; retry_at: number | null}>>();
  let metadataPage = $state<number>();
  let selected = $state<string[]>([]);
  let reportId = $state(0);
  let confirmation = $state<keyof StorageStatus['pools']>();
  let percent = $state(50);
  let parallel = $state(100);
  let preload = $state(1);
  let sizes = $state({ html: 512, preview: 2048, extract: 5120 });
  let error = $state('');
  let notice = $state('');
  let busy = $state(false);
  const MiB = 1024 ** 2;
  const byteUnits = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
  const byteNumber = new Intl.NumberFormat(undefined, {maximumFractionDigits:1});
  const pools = { html: 'HTML and API', preview: 'Previews', extract: 'Legacy extracts' } as const;
  const poolKeys = Object.keys(pools) as (keyof typeof pools)[];
  const labels = { quick: 'Quick integrity check', crc: 'Full CRC check', duplicates: 'Find exact duplicates',
    metadata: 'Metadata repair', backup: 'Back up library database' } as const;

  function format(bytes: number) {
    let unit = 0;
    while (bytes >= 1024 && unit < byteUnits.length - 1) {
      bytes /= 1024;
      unit++;
    }
    return `${byteNumber.format(bytes)} ${byteUnits[unit]}`;
  }

  async function refresh(updateForm = false) {
    try {
      const [current, work] = await Promise.all([api.storage(), api.maintenance()]);
      storage = current;
      tasks = work.items;
      if (updateForm) {
        percent = current.target_percent;
        parallel = current.parallel;
        preload = current.preload;
        sizes = {html: current.pools.html.high / MiB, preview: current.pools.preview.high / MiB,
          extract: current.pools.extract.high / MiB};
      }
    } catch (err) { error = err instanceof Error ? err.message : 'Could not load storage status.'; }
  }

  $effect(() => {
    void refresh(true);
  });

  $effect(() => {
    if (downloads.streaming && downloads.maintenance) tasks = downloads.maintenance;
  });

  $effect(() => {
    const active = (!downloads.streaming && tasks.some(task => task.status === 'running')) ||
      (storage && poolKeys.some(pool => storage?.pools[pool].running));
    if (!active) return;
    const timer = setInterval(() => void refresh(), 2500);
    return () => clearInterval(timer);
  });

  async function run(operation: () => Promise<unknown>, feedback: string, updateForm = false) {
    error = notice = '';
    busy = true;
    try {
      await operation();
      notice = feedback;
      await refresh(updateForm);
    } catch (err) {
      error = err instanceof Error ? err.message : 'Library operation failed.';
    } finally { busy = false; }
  }

  async function loadReport(id: number, page = 1) {
    try { report = await api.maintenanceResults(id, page); reportId = id; }
    catch (err) { error = err instanceof Error ? err.message : 'Could not load results.'; }
  }

  $effect(() => {
    const page = metadataPage;
    if (page === undefined) return;
    void downloads.libraryVersion;
    void tasks.find(task => task.kind === 'metadata')?.status;
    let stale = false;
    api.pendingMetadata(page).then(data => {
      if (stale) return;
      pending = data;
      selected = selected.filter(id => data.items.some(item => item.id === id));
    }).catch(err => {
      if (!stale) error = err instanceof Error ? err.message : 'Could not load metadata failures.';
    });
    return () => { stale = true; };
  });
</script>

<section aria-labelledby="storage-heading" id="storage">
  <h2 id="storage-heading"><HardDrive size={18} /> Storage &amp; performance</h2>
  {#if error}<p role="alert" class="error">{error}</p>{/if}
  {#if notice}<p role="status" class="muted">{notice}</p>{/if}
  {#if storage}
    <dl class="statistics">
      <div><dt>Available</dt><dd>{format(storage.available_bytes)}</dd></div>
      <div><dt>Indexed library</dt><dd>{storage.books.toLocaleString()} galleries · {format(storage.library_bytes)}</dd></div>
      <div><dt>Library database</dt><dd>{format(storage.database_bytes)}</dd></div>
      <div><dt>Peak RSS</dt><dd>{format(storage.peak_rss_kib * 1024)}</dd></div>
      <div><dt>Process CPU</dt><dd>{storage.cpu_seconds.toFixed(1)} s</dd></div>
    </dl>
    <ul class="pool-list">
      {#each poolKeys as pool}
        {@const status = storage.pools[pool]}
        <li>
          <strong>{pools[pool]}</strong>
          <p>{format(status.bytes)} · {status.entries} entries · {status.hits} hits / {status.misses} misses</p>
          <p class="muted">Low {format(status.low)} · High {format(status.high)} ·
            {status.blocked ? 'Waiting for entries' : status.running ? 'Cleaning' : 'Idle'}</p>
          <p class="muted">Freed {format(status.freed_bytes)} · {status.failures} failures
            {#if status.last_cleanup} · {new Date(status.last_cleanup * 1000).toLocaleString()}{/if}</p>
          <div class="actions">
            <Button disabled={busy || status.running} onclick={() => void run(
              () => api.updateStorage({action:'clean',pool}), 'Cleanup queued.')}>Clean to low</Button>
            <Button disabled={busy || !status.entries} onclick={() => confirmation = pool}>Clear cache</Button>
          </div>
        </li>
      {/each}
    </ul>
    <h3>Runtime limits</h3>
    <p class="muted">Changes last until the service restarts.</p>
    <form onsubmit={event => {
      event.preventDefault();
      void run(() => api.updateStorage({action:'configure',target_percent:percent, parallel, preload,
        html_max_bytes:Math.round(sizes.html*MiB), preview_max_bytes:Math.round(sizes.preview*MiB),
        extract_max_bytes:Math.round(sizes.extract*MiB)}), 'Runtime limits saved.', true);
    }}>
      <div class="limits">
        {#each poolKeys as pool}<label>{pools[pool]} High (MiB)
          <input class="field" type="number" min="1" required step="any" bind:value={sizes[pool]} /></label>{/each}
        <label>Low (% of High)<input class="field" type="number" min="1" max="99" required bind:value={percent} /></label>
        <label>Download connections<input class="field" type="number" min="1" max="1000" required bind:value={parallel} /></label>
        <label>Reader preload<input class="field" type="number" min="0" max="4" required bind:value={preload} /></label>
      </div>
      <div class="actions">
        <Button tone="primary" type="submit" disabled={busy}>Apply limits</Button>
        <Button disabled={busy} onclick={() => void run(() => api.updateStorage(
          {action:'configure',low_resource:true}), 'Low Resource Mode applied.', true)}>Low Resource Mode</Button>
      </div>
    </form>
  {:else if !error}<p role="status" class="muted">Loading storage status…</p>{/if}
</section>

<section aria-labelledby="maintenance-heading">
  <h2 id="maintenance-heading">Library maintenance</h2>
  <div class="actions">
    {#each ['quick', 'crc', 'duplicates', 'backup'] as kind}
      <Button disabled={busy || tasks.some(task => task.status === 'running')} onclick={() => void run(
        () => api.maintain({action:kind}), 'Maintenance task started.')}>{labels[kind as keyof typeof labels]}</Button>
    {/each}
    <Button onclick={() => metadataPage = 1}>Pending metadata</Button>
  </div>
  {#if pending}
    <h3>Pending metadata</h3>
    {#if pending.items.length}
      <ul class="task-list">
        {#each pending.items as entry (entry.id)}
          <li><label><input type="checkbox" value={entry.id} bind:group={selected} /> #{entry.id} {entry.title}</label>
            {#if entry.error}<p class="muted">{entry.error}</p>{/if}</li>
        {/each}
      </ul>
      <div class="actions">
        <Button disabled={busy || !selected.length || tasks.some(task => task.status === 'running')} onclick={() => void run(
          () => api.maintain({action:'metadata',ids:selected}), 'Metadata repair started.')}>Retry selected</Button>
        <Button disabled={pending.page <= 1} onclick={() => pending && (metadataPage = pending.page - 1)}>Previous</Button>
        <Button disabled={pending.page >= pending.pages} onclick={() => pending && (metadataPage = pending.page + 1)}>Next</Button>
      </div>
    {:else}<p class="muted">No pending metadata.</p>{/if}
  {/if}
  {#if tasks.length}
    <ul class="task-list">
      {#each tasks as task (task.id)}
        <li>
          <strong>{labels[task.kind]}</strong>
          <p class="muted">{task.status} · {task.checked} checked · {task.issue_count} issues · {new Date(task.created_at * 1000).toLocaleString()}</p>
          <div class="actions">
            {#if task.status === 'running'}
              <Button disabled={busy} onclick={() => void run(() => api.maintain(
                {action:'cancel',run:task.id}), 'Cancellation requested.')}>Cancel task</Button>
            {:else if ['cancelled', 'interrupted', 'failed'].includes(task.status) && (task.kind === 'quick' || task.kind === 'crc')}
              <Button disabled={busy || tasks.some(item => item.status === 'running')} onclick={() => void run(
                () => api.maintain({action:'resume',run:task.id}), 'Integrity check resumed.')}>Resume check</Button>
            {/if}
            {#if task.issue_count}<Button onclick={() => void loadReport(task.id)}>View issues</Button>{/if}
          </div>
        </li>
      {/each}
    </ul>
  {/if}
  {#if report}
    <h3>Issues in task #{reportId}</h3>
    <ul class="task-list">{#each report.items as item (item.id)}<li>#{item.id} · {item.reason}</li>{/each}</ul>
    <div class="actions">
      <Button disabled={report.page <= 1} onclick={() => report && void loadReport(reportId, report.page - 1)}>Previous issues</Button>
      <Button disabled={report.page >= report.pages} onclick={() => report && void loadReport(reportId, report.page + 1)}>Next issues</Button>
    </div>
  {/if}
</section>

<Dialog count={confirmation ? 1 : 0} headingText={confirmation ? 'Clear ' + pools[confirmation] + '?' : 'Clear cache?'}
  detail="This will queue background removal of all entries in this cache pool." confirmLabel="Clear cache"
  oncancel={() => confirmation = undefined} onconfirm={() => {
    const pool = confirmation;
    if (pool) void run(async () => {
      await api.updateStorage({action:'clean',pool,clear:true,confirm:true}); confirmation = undefined;
    }, 'Cache clearance queued.');
  }} />

<style>
  section { max-width: 740px; border: 1px solid var(--line); border-radius: var(--radius-lg); background: var(--rail); padding: clamp(16px, 3vw, 28px); margin-bottom: var(--space-4); }
  h2 { display: flex; align-items: center; gap: var(--space-2); }
  h2 :global(svg) { color: var(--brand); }
  h3 { margin: var(--space-4) 0 var(--space-1); }
  .statistics, .limits { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(100%, 160px),1fr)); gap: var(--space-3); margin-block: var(--space-3); }
  .statistics dd { margin: 0; font-variant-numeric: tabular-nums; }
  dt { color: var(--muted); font-size: var(--text-sm); }
  .limits label { display: grid; gap: var(--space-1); }
  .limits input { width: 100%; }
  .actions { display: flex; flex-wrap: wrap; gap: var(--space-2); margin-top: var(--space-2); }
  .pool-list, .task-list { padding: 0; list-style: none; }
  li { border-top: 1px solid var(--line); padding: var(--space-3) 0; overflow-wrap: anywhere; }
  .error { color: var(--danger); }
</style>
