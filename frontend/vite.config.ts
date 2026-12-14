import { svelte } from '@sveltejs/vite-plugin-svelte';
import { defineConfig, loadEnv } from 'vite';

export default defineConfig(({ command, mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const prefix = (env.NH_DEV_BASE_PATH || '').replace(/\/$/, '');
  const escapedPrefix = prefix.replace(/[.*+?^\${}()|[\]\\]/g, '\\$&');
  const target = env.NH_DEV_BACKEND || 'http://127.0.0.1:8766';
  return {
    base: command === 'build' ? './' : prefix + '/',
    plugins: [svelte(), {
      name: 'deployment-base',
      transformIndexHtml: html => command === 'serve' ? html.replaceAll('__NH_BASE_PATH__', prefix) : html,
    }],
    server: {
      proxy: {
        [`^${escapedPrefix}/(?:_nh-local/api|api/|media/|preview-(?:media|thumbnail)/|catalog-thumbnail/|logo\\.|favicon\\.|(?:download[s]/g|info|community|taxonomy|users|random)(?:/|$))`]: target,
      },
    },
  };
});
