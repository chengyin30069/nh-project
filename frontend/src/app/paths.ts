export const directories = {
  tags: 'tag', artists: 'artist', characters: 'character', parodies: 'parody',
  groups: 'group', languages: 'language', categories: 'category',
} as const;

const taxonomyPattern = Object.values(directories).join('|');
const context = typeof document === 'undefined' ? '' : document.querySelector<HTMLMetaElement>('[name="nh-base-path"]')?.content;
export const basePath = context ?? '';

export function withBase(path: string, base = basePath): string {
  return path.startsWith('/') && !path.startsWith('//') ? base + path : path;
}

export function withoutBase(path: string, base = basePath): string | null {
  if (!base) return path;
  if (path === base) return '/';
  return path.startsWith(base + '/') ? path.slice(base.length) : null;
}

export function galleryUrl(id: string, page?: string): string {
  return `/g/${id}/${page ? page + '/' : ''}`;
}

export function classify(pathname: string) {
  const path = pathname.replace(/\/$/, '') || '/';
  const local = path === '/downloads' || path.startsWith('/downloads/');
  const scopePath = local ? path.slice('/downloads'.length) || '/' : path;
  const directory = Object.keys(directories).find((key) => scopePath === '/' + key) as keyof typeof directories | undefined;
  const taxonomy = new RegExp(`^/(${taxonomyPattern})/([^/]+)$`).exec(scopePath);
  const gallery = /^\/g\/(\d+)(?:\/(\d+))?$/.exec(path);
  const search = scopePath === '/search';
  const random = local && scopePath === '/random';
  return { path, local, scopePath, directory, taxonomy, gallery, search, random,
    catalog: scopePath === '/' || search || random || !!directory || !!taxonomy };
}

export function isAppPath(path: string) {
  const route = classify(path);
  return route.catalog || !!route.gallery || ['/queue', '/settings', '/reading', '/collections'].includes(route.path);
}

export function urlWith(path: string, params: Record<string, string | number | undefined>) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') query.set(key, String(value));
  }
  return path + (query.size ? '?' + query.toString() : '');
}
