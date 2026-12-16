import { basePath } from '../app/paths';

type ReaderMode = 'fit' | 'original';
const readerKey = 'nh-reader-mode:' + (basePath || '/');
const keysKey = 'nh-reader-keys:' + (basePath || '/');
const columnsKey = 'nh-gallery-columns:' + (basePath || '/');

function loadMode(): ReaderMode {
  try {
    return localStorage.getItem(readerKey) === 'original' ? 'original' : 'fit';
  } catch {
    return 'fit';
  }
}

function loadColumns() {
  try {
    const value = Number(localStorage.getItem(columnsKey));
    if (Number.isInteger(value) && value >= 1 && value <= 8) return value;
  } catch { /* The default applies when storage is unavailable. */ }
  return 5;
}

function loadKeys() {
  try { return localStorage.getItem(keysKey) || 'arrows'; }
  catch { return 'arrows'; }
}

export function setReaderKeys(keys: string) {
  preferences.readerKeys = keys;
  try { localStorage.setItem(keysKey, keys); } catch { /* The current tab retains shortcuts. */ }
}

export const preferences = $state({ readerMode: loadMode(), galleryColumns: loadColumns(), readerKeys: loadKeys() });

export function setGalleryColumns(columns: number) {
  preferences.galleryColumns = columns;
  try {
    localStorage.setItem(columnsKey, String(columns));
  } catch { /* The current tab retains its preference. */ }
}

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
    if (event.key === keysKey || event.key === null) preferences.readerKeys = loadKeys();
    if (event.key === columnsKey || event.key === null) preferences.galleryColumns = loadColumns();
  }
  window.addEventListener('storage', sync);
  return () => window.removeEventListener('storage', sync);
}
