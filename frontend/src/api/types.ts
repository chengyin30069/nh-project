export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';

export interface GalleryStatus {
  id: string;
  downloaded: boolean;
  job_id: string | null;
  status: JobStatus | null;
  error: string | null;
}

export interface Gallery {
  id: string;
  title: string;
  secondaryTitle?: string | null;
  thumbnail: string;
  languages: string[];
  section?: string;
  state: GalleryStatus;
}

export interface Classification {
  slug: string;
  name: string;
  count: number | null;
}

export interface Taxonomy extends Classification {
  type: string;
  localCount: number;
}

export interface Catalog {
  items: Gallery[];
  entries: Classification[];
  page: number;
  pages: number;
  total: number | null;
  stale?: boolean;
}

export interface GalleryPage {
  number: string;
  entry?: number;
  image: string;
  thumbnail: string;
}

export interface GalleryDetail {
  id: string;
  title: string;
  secondaryTitle?: string | null;
  thumbnail: string;
  tags: Taxonomy[];
  pages: GalleryPage[];
  pending?: boolean;
  state: GalleryStatus;
}

export interface Reader {
  id: string;
  entry: number;
  duplicateImages: Record<number, string>;
  page: string;
  pages: string[];
  preview: boolean;
  image: string;
  nextImage: string;
  preloadImages: string[];
  title: string;
  version: string;
}

export interface Job {
  job_id: string;
  id: string;
  status: JobStatus;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
  return_code: number | null;
  error: string | null;
  logs: string[];
}

export interface Queue {
  catalogVersion?: string;
  running: Job[];
  queued: Job[];
  recent: Job[];
  counts: Record<'running' | 'queued' | 'recent', number>;
}

export type BatchAction = 'download' | 'delete';
export type Outcome = 'succeeded' | 'skipped' | 'failed';

export interface BatchResult {
  results: { id: string; outcome: Outcome; error: string | null; state: GalleryStatus }[];
  counts: Record<Outcome, number>;
}

export interface PageResult<T> {
  items: T[];
  total: number;
  page: number;
  pages: number;
}

export interface ReadingProgress {
  id: string;
  title: string;
  last_page: string;
  page_count: number;
  last_read_at: number;
  completed: boolean;
  available: boolean;
}

export interface ReadingState {
  progress: ReadingProgress | null;
  bookmarks: string[];
}

export interface Collection {
  id: number;
  name: string;
  count: number;
}

export interface CollectionItem {
  id: string;
  title: string;
  available: boolean;
}

export interface CachePool {
  bytes: number;
  high: number;
  low: number;
  entries: number;
  hits: number;
  misses: number;
  running: boolean;
  blocked: boolean;
  last_cleanup: number;
  freed_bytes: number;
  failures: number;
}

export interface StorageStatus {
  pools: Record<'html' | 'preview' | 'extract', CachePool>;
  available_bytes: number;
  library_bytes: number;
  database_bytes: number;
  books: number;
  cpu_seconds: number;
  peak_rss_kib: number;
  target_percent: number;
  preload: number;
  parallel: number;
}

export interface MaintenanceTask {
  id: number;
  kind: 'quick' | 'crc' | 'duplicates' | 'metadata' | 'backup';
  status: string;
  checked: number;
  issue_count: number;
  created_at: number;
}
