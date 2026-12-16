<script lang="ts">
  import { api } from '../api/client';
  import { ArrowUpRight, Download } from 'lucide-svelte';
  import { galleryUrl, withBase } from '../app/paths';
  import { downloads, refreshQueue } from '../features/downloads.svelte';
  import Badge from '../components/ui/Badge.svelte';
  import Button from '../components/ui/Button.svelte';
  import EmptyState from '../components/ui/EmptyState.svelte';
  import ErrorState from '../components/ui/ErrorState.svelte';
  import Spinner from '../components/ui/Spinner.svelte';
  import type { Job } from '../api/types';

  let queue = $derived(downloads.queue);
  let jobs = $derived(queue ? [...queue.running, ...queue.queued, ...queue.recent] : []);
  let logs = $state<Record<string, string[]>>({});
  let logErrors = $state<Record<string, string>>({});
  async function loadLog(id: string) {
    try { logs[id] = (await api.job(id)).logs; logErrors[id] = ''; }
    catch (error) { logErrors[id] = error instanceof Error ? error.message : 'Could not load the job log.'; }
  }

  let actionError = $state('');
  let busy = $state(false);
  async function control(job: string, action: 'cancel' | 'retry') {
    busy = true;
    actionError = '';
    try { await api.controlJob(job, action); await refreshQueue(); }
    catch (error) { actionError = error instanceof Error ? error.message : 'Queue update failed.'; }
    finally { busy = false; }
  }

  let visible = $state<'all' | 'active' | 'recent'>('all');
  let filtered = $derived(jobs.filter(job => visible === 'all' ||
    (visible === 'active') === (job.status === 'queued' || job.status === 'running')));

  function time(job: Job) {
    return new Date((job.finished_at ?? job.started_at ?? job.created_at) * 1000).toLocaleString();
  }
</script>

<svelte:head><title>Download queue · NH Library</title></svelte:head>

<h1>Download queue</h1>
{#if queue}
  <div class="queue-controls">
    <div class="filters" aria-label="Filter download jobs">
      <Button aria-pressed={visible === 'all'} onclick={() => visible = 'all'}>All ({jobs.length})</Button>
      <Button aria-pressed={visible === 'active'} onclick={() => visible = 'active'}>Active ({queue.counts.running + queue.counts.queued})</Button>
      <Button aria-pressed={visible === 'recent'} onclick={() => visible = 'recent'}>Recent ({queue.counts.recent})</Button>
    </div>
    <span class="muted">{queue.counts.running} running · {queue.counts.queued} queued</span>
  </div>
{/if}
{#if actionError}<p role="alert">{actionError}</p>{/if}
{#if downloads.queueError}<ErrorState message={downloads.queueError} retry={() => void refreshQueue()} />{/if}

{#if filtered.length}
  <div class="entries">
    {#each filtered as job (job.job_id)}
      <article>
        <div class="job">
          <Download size={17} />
          <a href={withBase(galleryUrl(job.id))}>Gallery #{job.id}<ArrowUpRight size={14} /></a>
          <Badge tone={job.status === 'failed' ? 'danger' : job.status === 'succeeded' ? 'success' : 'warning'}>{job.status}</Badge>
          {#if job.status === 'queued' || job.status === 'running'}
            <Button disabled={busy} onclick={() => void control(job.job_id, 'cancel')}>Stop</Button>
          {:else if job.status === 'failed' || job.status === 'cancelled'}
            <Button disabled={busy} onclick={() => void control(job.job_id, 'retry')}>Retry</Button>
          {/if}
          <time datetime={new Date(job.created_at * 1000).toISOString()}>{time(job)}</time>
        </div>
        {#if job.error}<p class="muted">{job.error}</p>{/if}
        <details ontoggle={event => { if (event.currentTarget.open) void loadLog(job.job_id); }}>
          <summary>Job log</summary>
          {#if logErrors[job.job_id]}<p role="alert">{logErrors[job.job_id]}</p>
          {:else if logs[job.job_id]?.length}<pre>{logs[job.job_id].join('\n')}</pre>
          {:else}<p class="muted">No log entries.</p>{/if}
          {#if job.status === 'running'}<Button onclick={() => void loadLog(job.job_id)}>Refresh log</Button>{/if}
        </details>
      </article>
    {/each}
  </div>
{:else if queue}
  <EmptyState title={visible === 'all' ? 'No download jobs' : `No ${visible} jobs`} detail="Downloads and their results appear here." />
{:else if !downloads.queueError}
  <div class="loading" role="status"><Spinner /> Loading queue</div>
{/if}

<style>
  h1 { margin-bottom: var(--space-5); }
  .queue-controls, .filters { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); }
  .queue-controls { justify-content: space-between; margin-bottom: var(--space-4); }
  .filters :global([aria-pressed="true"]) { color: var(--brand); background: var(--brand-surface); border-color: var(--brand); }
  .entries { border-top: 1px solid var(--line); }
  article { padding: var(--space-3) 0; border-bottom: 1px solid var(--line); }
  .job { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-3); }
  .job > :global(svg) { color: var(--quiet); }
  .job a { display: inline-flex; align-items: center; gap: 4px; color: var(--brand); font-weight: 650; }
  time { margin-left: auto; color: var(--muted); font-size: var(--text-sm); }
  summary { color: var(--muted); font-size: var(--text-sm); padding: 5px 0; }
  pre { padding: var(--space-3); max-height: 260px; overflow: auto; color: var(--muted); background: var(--rail); border-radius: var(--radius); white-space: pre-wrap; overflow-wrap: anywhere; }
  .loading { color: var(--muted); }
</style>
