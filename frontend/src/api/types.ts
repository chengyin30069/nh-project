export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed';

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
  page: string;
  pages: string[];
  preview: boolean;
  image: string;
  nextImage: string;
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
