import { basePath, isAppPath, withBase, withoutBase } from './paths';

export const route = $state({ url: new URL(window.location.href) });

export function navigate(path: string, options: { replace?: boolean; scroll?: boolean } = {}) {
  const target = new URL(withBase(path), window.location.origin);
  if (target.href === route.url.href) return;
  history[options.replace ? 'replaceState' : 'pushState'](null, '', target);
  route.url = target;
  if (options.scroll !== false) window.scrollTo(0, 0);
}

export function installRouter() {
  function click(event: MouseEvent) {
    if (event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>('a[href]') : null;
    if (!link || link.target || link.hasAttribute('download')) return;
    const url = new URL(link.href);
    const path = withoutBase(url.pathname, basePath);
    if (url.origin !== window.location.origin || !path || !isAppPath(path) || url.hash) return;
    event.preventDefault();
    navigate(path + url.search);
  }
  function pop() {
    route.url = new URL(window.location.href);
  }
  document.addEventListener('click', click);
  window.addEventListener('popstate', pop);
  return () => {
    document.removeEventListener('click', click);
    window.removeEventListener('popstate', pop);
  };
}
