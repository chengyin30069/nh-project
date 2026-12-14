import { basePath } from '../app/paths';

type ReaderMode = 'fit' | 'original';
const readerKey = 'nh-reader-mode:' + (basePath || '/');

function loadMode(): ReaderMode {
  try {
    return localStorage.getItem(readerKey) === 'original' ? 'original' : 'fit';
  } catch {
    return 'fit';
  }
}

export const preferences = $state({ readerMode: loadMode() });

export function setReaderMode(mode: ReaderMode) {
  preferences.readerMode = mode;
  try {
    localStorage.setItem(readerKey, mode);
  } catch {
    // The current tab can still use the setting.
  }
}

export function syncPreferences() {
  function sync(event: StorageEvent) {
    if (event.key === readerKey || event.key === null) preferences.readerMode = loadMode();
  }
  window.addEventListener('storage', sync);
  return () => window.removeEventListener('storage', sync);
}
