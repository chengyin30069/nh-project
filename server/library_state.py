"""Persistent reading, collections, and maintenance for the trusted library."""

from __future__ import annotations

import hashlib
import os
import re
import resource
import shutil
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path
from stat import S_ISREG

try:
    from server.archive import IMAGE_SUFFIXES, MAX_IMAGE_BYTES, ZIP_ERRORS, open_archive, revision, safe_member, supported
except ModuleNotFoundError:
    from archive import IMAGE_SUFFIXES, MAX_IMAGE_BYTES, ZIP_ERRORS, open_archive, revision, safe_member, supported


PAGE_SIZE = 25
MAX_ID = 10**18 - 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS reading_progress (
    gallery_id INTEGER PRIMARY KEY, last_page TEXT NOT NULL,
    page_count INTEGER NOT NULL, last_read_at REAL NOT NULL,
    completed INTEGER NOT NULL, archive_revision TEXT NOT NULL,
    version INTEGER NOT NULL, title TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reading_recent ON reading_progress(last_read_at DESC, gallery_id DESC);
CREATE INDEX IF NOT EXISTS reading_completed ON reading_progress(completed, last_read_at DESC, gallery_id DESC);
CREATE TABLE IF NOT EXISTS reading_bookmarks (
    gallery_id INTEGER NOT NULL, page TEXT NOT NULL, created_at REAL NOT NULL,
    PRIMARY KEY (gallery_id, page)
);
CREATE TABLE IF NOT EXISTS library_settings (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS collections (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS collection_items (
    collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    gallery_id INTEGER NOT NULL, added_at REAL NOT NULL,
    PRIMARY KEY(collection_id,gallery_id)
);
CREATE INDEX IF NOT EXISTS collection_date ON collection_items(collection_id,added_at DESC,gallery_id DESC);
CREATE TABLE IF NOT EXISTS indexed_storage (id INTEGER PRIMARY KEY CHECK(id=1), bytes INTEGER, items INTEGER);
INSERT OR IGNORE INTO indexed_storage SELECT 1, coalesce(sum(archive_size),0), count(*) FROM galleries;
CREATE TRIGGER IF NOT EXISTS storage_add AFTER INSERT ON galleries BEGIN
  UPDATE indexed_storage SET bytes=bytes+NEW.archive_size,items=items+1 WHERE id=1;
END;
CREATE TRIGGER IF NOT EXISTS storage_remove AFTER DELETE ON galleries BEGIN
  UPDATE indexed_storage SET bytes=bytes-OLD.archive_size,items=items-1 WHERE id=1;
END;
CREATE TRIGGER IF NOT EXISTS storage_resize AFTER UPDATE OF archive_size ON galleries BEGIN
  UPDATE indexed_storage SET bytes=bytes+NEW.archive_size-OLD.archive_size WHERE id=1;
END;
CREATE TABLE IF NOT EXISTS maintenance_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, status TEXT NOT NULL,
    created_at REAL NOT NULL, finished_at REAL, cursor INTEGER NOT NULL DEFAULT 0,
    checked INTEGER NOT NULL DEFAULT 0, issue_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS maintenance_results (
    run_id INTEGER NOT NULL REFERENCES maintenance_runs(id) ON DELETE CASCADE,
    gallery_id INTEGER NOT NULL, reason TEXT NOT NULL, PRIMARY KEY(run_id,gallery_id)
);
CREATE TABLE IF NOT EXISTS metadata_repair (
    gallery_id INTEGER PRIMARY KEY, attempts INTEGER NOT NULL, retry_at REAL NOT NULL, error TEXT NOT NULL
);
"""


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,18}", value):
        raise ValueError("gallery ID must contain 1 to 18 digits")
    return int(value)


def integer(value, minimum=1, maximum=MAX_ID):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"expected integer from {minimum} through {maximum}")
    return value


def version_token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,19}", value):
        raise ValueError("invalid reading version")
    return integer(int(value), maximum=time.time_ns())


def pagination(params):
    try:
        return integer(int(params.get("page", "1")), maximum=100000)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid page number") from exc


def page_result(rows, total, page):
    return {"items": rows, "total": total, "page": page, "pages": max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)}


def initialize(db):
    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version=2; COMMIT;")


class LibraryState:
    def __init__(self, library):
        self.library = library
        self.connect = library.database._connect
        with self.connect() as db:
            initialize(db)
        self.backup_dir = library.manager.local_cache_root() / "backups"
        self.maintenance = Maintenance(self)
        self.lock = threading.RLock()
        self.preload = 1

    def _reading_row(self, row):
        if row is None or row["page_count"] == 0:
            return None
        reading = dict(row)
        gallery = str(reading["gallery_id"])
        archive = self.library.manager.archive_path(gallery)
        try:
            info = archive.lstat()
            current = repr(revision(info)) if S_ISREG(info.st_mode) else None
        except FileNotFoundError:
            current = None
        reading["id"] = gallery
        reading["title"] = reading.pop("current_title", None) or reading["title"]
        reading["available"] = current is not None or reading["archive_revision"] == "preview"
        reading["completed"] = bool(reading["completed"])
        if current is not None and current != reading["archive_revision"]:
            try:
                manifest = self.library.archives.manifest(gallery)
            except (OSError, *ZIP_ERRORS):
                reading["available"] = False
            else:
                if manifest.pages:
                    reading["page_count"] = len(manifest.pages)
                    if reading["last_page"] not in manifest.by_page:
                        target = int(reading["last_page"])
                        reading["last_page"] = min(manifest.pages, key=lambda value: abs(int(value) - target))
                else:
                    reading["available"] = False
        return reading

    def reading(self, gallery_id):
        key = identifier(gallery_id)
        with self.connect() as db:
            reading = db.execute("SELECT * FROM reading_progress WHERE gallery_id=?", (key,)).fetchone()
            bookmarks = db.execute("SELECT page FROM reading_bookmarks WHERE gallery_id=? ORDER BY created_at", (key,))
            return {"progress": self._reading_row(reading), "bookmarks": [row[0] for row in bookmarks]}

    def history(self, params):
        mode = params.get("mode", "recent")
        filters = {"recent": "", "continue": " AND completed=0", "completed": " AND completed=1"}
        if mode not in filters:
            raise ValueError("unknown history filter")
        page = pagination(params)
        condition = "page_count>0" + filters[mode]
        with self.connect() as db:
            total = db.execute(f"SELECT count(*) FROM reading_progress WHERE {condition}").fetchone()[0]
            rows = db.execute(f"""SELECT r.*, coalesce(nullif(g.title_english,''),nullif(g.title_pretty,''),
                                nullif(g.title_japanese,''),r.title) AS current_title
                                FROM reading_progress r LEFT JOIN galleries g ON g.id=r.gallery_id WHERE {condition}
                                ORDER BY last_read_at DESC,gallery_id DESC LIMIT ? OFFSET ?""",
                              (PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
        return page_result([self._reading_row(row) for row in rows], total, page)

    def clear_history(self, payload):
        if payload.get("confirm") is not True:
            raise ValueError("history clearance requires confirmation")
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO library_settings VALUES('history_epoch',?)", (time.time_ns(),))
            db.execute("DELETE FROM reading_progress")
        return {"ok": True}

    def _reading_pages(self, gallery_id):
        if self.library.manager.archive_path(gallery_id).is_file():
            manifest = self.library.archives.manifest(gallery_id)
            return manifest.pages, repr(manifest.images[0].version) if manifest.images else "empty"
        metadata = self.library._preview_metadata(gallery_id)
        return tuple(str(index) for index in range(1, len(metadata["pages"]) + 1)), "preview"

    def update_reading(self, gallery_id, payload):
        key = identifier(gallery_id)
        action = payload.get("action", "progress")
        if action == "reset":
            with self.connect() as db:
                db.execute("""INSERT OR REPLACE INTO reading_progress VALUES (?,'1',0,0,0,'',?,'')""",
                           (key, time.time_ns()))
            return self.reading(gallery_id)
        if action not in ("progress", "complete", "unread", "bookmark", "unbookmark"):
            raise ValueError("unknown reading action")
        version = version_token(payload.get("version")) if action == "progress" else time.time_ns()
        with self.connect() as db:
            previous = db.execute("SELECT * FROM reading_progress WHERE gallery_id=?", (key,)).fetchone()
        saved_only = action in ("complete", "unread") and previous and previous["page_count"] and (
            previous["archive_revision"] != "preview" and not self.library.manager.archive_path(gallery_id).is_file()
        )
        if saved_only:
            with self.connect() as db:
                db.execute("""UPDATE reading_progress SET completed=?,version=? WHERE gallery_id=? AND version<?""",
                           (int(action == "complete"), version, key, version))
            return self.reading(gallery_id)
        pages, revision = self._reading_pages(gallery_id)
        page = payload.get("page", previous["last_page"] if previous else (pages[0] if pages else ""))
        if not isinstance(page, str) or page not in pages:
            if action in ("complete", "unread") and pages:
                page = pages[0]
            else:
                raise ValueError("page is unavailable")
        if action in ("bookmark", "unbookmark"):
            with self.connect() as db:
                if action == "bookmark":
                    db.execute("""INSERT OR IGNORE INTO reading_bookmarks
                        SELECT ?,?,? WHERE (SELECT count(*) FROM reading_bookmarks WHERE gallery_id=?)<250""",
                               (key, page, time.time(), key))
                else:
                    db.execute("DELETE FROM reading_bookmarks WHERE gallery_id=? AND page=?", (key, page))
            return self.reading(gallery_id)
        title = payload.get("title", "")
        if not isinstance(title, str) or len(title) > 1000:
            raise ValueError("invalid reading title")
        completed = int(action == "complete" or (action == "progress" and page == pages[-1]))
        with self.connect() as db:
            db.execute("""INSERT INTO reading_progress
                SELECT ?,?,?,?,?,?,?,? WHERE ?>coalesce((SELECT value FROM library_settings WHERE name='history_epoch'),0)
                ON CONFLICT(gallery_id) DO UPDATE SET last_page=excluded.last_page,page_count=excluded.page_count,
                  last_read_at=excluded.last_read_at,completed=CASE WHEN ?='progress'
                    THEN max(reading_progress.completed,excluded.completed) ELSE excluded.completed END,
                  archive_revision=excluded.archive_revision,version=excluded.version,
                  title=coalesce(nullif(excluded.title,''),reading_progress.title)
                WHERE excluded.version>reading_progress.version""",
                       (key, page, len(pages), time.time(), completed, revision, version, title, version, action))
        return {"ok": True} if action == "progress" else self.reading(gallery_id)

    def collections(self, params, collection_id=None):
        page = pagination(params)
        offset = (page - 1) * PAGE_SIZE
        query = params.get("q", "")[:200]
        like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self.connect() as db:
            if collection_id is None:
                order = "count DESC,c.name_key,c.id" if params.get("sort") == "count" else "c.name_key,c.id"
                total = db.execute("SELECT count(*) FROM collections WHERE name_key LIKE ? ESCAPE '\\'",
                                   (like.casefold(),)).fetchone()[0]
                rows = db.execute(f"""SELECT c.id,c.name,count(i.gallery_id) AS count FROM collections c
                    LEFT JOIN collection_items i ON i.collection_id=c.id WHERE c.name_key LIKE ? ESCAPE '\\'
                    GROUP BY c.id ORDER BY {order} LIMIT ? OFFSET ?""", (like.casefold(), PAGE_SIZE, offset))
                return page_result([dict(row) for row in rows], total, page)
            collection = db.execute("SELECT id,name FROM collections WHERE id=?", (collection_id,)).fetchone()
            if collection is None:
                raise FileNotFoundError("collection not found")
            order = {"title": "title COLLATE NOCASE,i.gallery_id", "id": "i.gallery_id",
                     "recent": "i.added_at DESC,i.gallery_id DESC"}.get(params.get("sort", "recent"), "i.added_at DESC,i.gallery_id DESC")
            where = """FROM collection_items i LEFT JOIN galleries g ON g.id=i.gallery_id
                 LEFT JOIN reading_progress r ON r.gallery_id=i.gallery_id
                 WHERE i.collection_id=? AND (coalesce(g.title_english||' '||g.title_japanese||' '||g.title_pretty,r.title,'')
                 LIKE ? ESCAPE '\\' OR CAST(i.gallery_id AS TEXT) LIKE ? ESCAPE '\\')"""
            total = db.execute("SELECT count(*) " + where, (collection_id, like, like)).fetchone()[0]
            rows = db.execute("""SELECT CAST(i.gallery_id AS TEXT) AS id,i.added_at,
                  coalesce(nullif(g.title_english,''),nullif(g.title_pretty,''),nullif(r.title,''),'Gallery #'||i.gallery_id) AS title,
                  g.cover_url """ + where + f" ORDER BY {order} LIMIT ? OFFSET ?",
                              (collection_id, like, like, PAGE_SIZE, offset))
            items = [dict(row) for row in rows]
        for row in items:
            row["available"] = self.library.manager.archive_path(row["id"]).is_file()
        return {**page_result(items, total, page), "collection": dict(collection)}

    def update_collection(self, payload):
        action = payload.get("action")
        with self.connect() as db:
            if action == "create" or action == "rename":
                name = payload.get("name")
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or any(ord(c) < 32 for c in name):
                    raise ValueError("collection name must contain 1 to 80 characters")
                name = name.strip()
                try:
                    if action == "create":
                        db.execute("BEGIN IMMEDIATE")
                        if db.execute("SELECT count(*) FROM collections").fetchone()[0] >= 250:
                            raise ValueError("collection limit reached")
                        result = db.execute("INSERT INTO collections(name,name_key) VALUES(?,?)", (name, name.casefold()))
                        return {"id": result.lastrowid}
                    collection = integer(payload.get("collection"))
                    if not db.execute("UPDATE collections SET name=?,name_key=? WHERE id=?",
                                      (name, name.casefold(), collection)).rowcount:
                        raise FileNotFoundError("collection not found")
                except sqlite3.IntegrityError as exc:
                    raise ValueError("collection name is already in use") from exc
            elif action in ("add", "remove", "delete"):
                collection = integer(payload.get("collection"))
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM collections WHERE id=?", (collection,)).fetchone() is None:
                    raise FileNotFoundError("collection not found")
                if action == "delete":
                    if payload.get("confirm") is not True:
                        raise ValueError("collection deletion requires confirmation")
                    db.execute("DELETE FROM collections WHERE id=?", (collection,))
                else:
                    ids = payload.get("ids")
                    if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
                        raise ValueError("expected 1 to 100 gallery IDs")
                    ids = dict.fromkeys(map(identifier, ids))
                    if action == "add":
                        db.executemany("INSERT OR IGNORE INTO collection_items VALUES(?,?,?)",
                                       ((collection, gallery, time.time()) for gallery in ids))
                    else:
                        db.executemany("DELETE FROM collection_items WHERE collection_id=? AND gallery_id=?",
                                       ((collection, gallery) for gallery in ids))
            else:
                raise ValueError("unknown collection action")
        return {"ok": True}

    def saved_searches(self, _params):
        with self.connect() as db:
            return {"items": [dict(row) for row in db.execute(
                "SELECT id,name,query,sort FROM saved_searches ORDER BY name_key,id LIMIT 100"
            )]}

    def update_searches(self, payload):
        try:
            from server.search_index import compile_filter, parse_advanced
        except ModuleNotFoundError:
            from search_index import compile_filter, parse_advanced
        action = payload.get("action")
        with self.connect() as db:
            if action == "delete":
                db.execute("DELETE FROM saved_searches WHERE id=?", (integer(payload.get("id")),))
                return {"ok": True}
            name, query, sort = (payload.get(field) for field in ("name", "query", "sort"))
            if (action != "save" or not isinstance(name, str) or not 1 <= len(name.strip()) <= 80
                    or not isinstance(query, str) or not query.strip() or sort not in ("relevance", "downloaded", "id")):
                raise ValueError("invalid saved search")
            nodes = [parse_advanced(query)]
            while nodes:
                kind, *args = nodes.pop()
                if kind == "filter":
                    compile_filter(*args)
                elif kind in ("AND", "OR", "NOT"):
                    nodes.extend(args)
            name = name.strip()
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute("""INSERT INTO saved_searches(name,name_key,query,sort) SELECT ?,?,?,?
                       WHERE (SELECT count(*) FROM saved_searches)<100
                       OR EXISTS(SELECT 1 FROM saved_searches WHERE name_key=?)
                       ON CONFLICT(name_key) DO UPDATE SET name=excluded.name,query=excluded.query,sort=excluded.sort""",
                       (name, name.casefold(), query.strip(), sort, name.casefold()))
            if not saved.rowcount:
                raise ValueError("saved search limit reached")
        return {"ok": True}

    def storage(self):
        with self.connect() as db:
            size, count = db.execute("SELECT bytes,items FROM indexed_storage WHERE id=1").fetchone()
        usage = resource.getrusage(resource.RUSAGE_SELF)
        cache = self.library.cache.snapshot()
        db_path = self.library.database.path
        db_bytes = db_path.stat().st_size
        try:
            db_bytes += db_path.with_name(db_path.name + "-wal").stat().st_size
        except FileNotFoundError:
            pass
        return {**cache, "indexer": self.library.indexer.metrics.copy(), "available_bytes": shutil.disk_usage(db_path.parent).free, "library_bytes": size,
                "books": count, "database_bytes": db_bytes,
                "cpu_seconds": usage.ru_utime + usage.ru_stime, "peak_rss_kib": usage.ru_maxrss,
                "parallel": int(self.library.manager.env["NH_PARALLEL"]), "preload": self.preload,
                "target_percent": self.library.cache.settings.eviction_target_percent}

    def configure(self, payload):
        action = payload.get("action")
        cache = self.library.cache
        if action == "clean":
            clear = payload.get("clear") is True
            if clear and payload.get("confirm") is not True:
                raise ValueError("cache clearance requires confirmation")
            cache.request_cleanup(payload.get("pool"), clear=clear)
        elif action == "configure":
            low = payload.get("low_resource") is True
            target = integer(payload.get("target_percent", cache.settings.eviction_target_percent), 1, 99)
            parallel = integer(payload.get("parallel", 8 if low else int(self.library.manager.env["NH_PARALLEL"])), 1, 1000)
            preload = integer(payload.get("preload", 1 if low else self.preload), 0, 4)
            changes = {f"{pool}_max_bytes": integer(payload[f"{pool}_max_bytes"], 1, 2**62)
                       for pool in ("html", "preview", "extract") if f"{pool}_max_bytes" in payload}
            with self.lock, cache.lock:
                settings = replace(cache.settings, eviction_target_percent=target, **changes)
                if low:
                    self.library.indexer.scan_interval = max(self.library.indexer.scan_interval, 1800)
                    self.library.indexer.request_interval = max(self.library.indexer.request_interval, 2)
                    self.library.indexer.poll_interval = max(self.library.indexer.poll_interval, 900)
                    settings = replace(settings, sweep_interval_seconds=max(settings.sweep_interval_seconds, 3600),
                                       eviction_batch_entries=min(settings.eviction_batch_entries, 64))
                cache.settings = settings
                for pool in cache.stats:
                    if cache._totals(pool)[0] > cache._high(pool):
                        cache.request_cleanup(pool)
                self.library.manager.env["NH_PARALLEL"] = str(parallel)
                self.preload = preload
        else:
            raise ValueError("unknown storage action")
        return {"ok": True}


class Maintenance:
    def __init__(self, state):
        self.state = state
        self.connect = state.connect
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.worker = None
        self.active = None
        with self.connect() as db:
            db.execute("UPDATE maintenance_runs SET status='interrupted' WHERE status='running'")

    def list(self, params):
        page = pagination(params)
        run = params.get("run")
        with self.connect() as db:
            if run is None and params.get("kind") == "metadata":
                where = """FROM galleries g LEFT JOIN metadata_repair m ON m.gallery_id=g.id
                           WHERE g.metadata_status='pending'"""
                count = db.execute("SELECT count(*) " + where).fetchone()[0]
                rows = db.execute("SELECT CAST(g.id AS TEXT) AS id,g.title_english AS title,m.error,m.retry_at "
                                  + where + " ORDER BY g.id LIMIT ? OFFSET ?", (PAGE_SIZE, (page - 1) * PAGE_SIZE))
                return page_result([dict(row) for row in rows], count, page)
            if run is None:
                return {"items": [dict(row) for row in db.execute("SELECT * FROM maintenance_runs ORDER BY id DESC LIMIT 20")]}
            run = integer(int(run))
            count = db.execute("SELECT count(*) FROM maintenance_results WHERE run_id=?", (run,)).fetchone()[0]
            rows = db.execute("""SELECT CAST(gallery_id AS TEXT) AS id,reason FROM maintenance_results
                                WHERE run_id=? ORDER BY gallery_id LIMIT ? OFFSET ?""",
                              (run, PAGE_SIZE, (page - 1) * PAGE_SIZE))
            return page_result([dict(row) for row in rows], count, page)

    def start(self, payload):
        action = payload.get("action")
        with self.lock:
            if action == "cancel":
                if self.active != integer(payload.get("run")):
                    raise ValueError("maintenance task is no longer running")
                self.stop.set()
                self.state.library.events.publish("maintenance")
                return {"ok": True}
            if self.worker and self.worker.is_alive():
                raise ValueError("a maintenance task is already running")
            ids = None
            with self.connect() as db:
                if action == "resume":
                    run = integer(payload.get("run"))
                    row = db.execute("SELECT kind,status FROM maintenance_runs WHERE id=?", (run,)).fetchone()
                    if row is None or row["status"] not in ("cancelled", "interrupted", "failed") or row["kind"] not in ("quick", "crc"):
                        raise ValueError("only interrupted integrity checks can resume")
                    kind = row["kind"]
                    db.execute("UPDATE maintenance_runs SET status='running',finished_at=NULL WHERE id=?", (run,))
                else:
                    if action not in ("quick", "crc", "duplicates", "metadata", "backup"):
                        raise ValueError("unknown maintenance action")
                    kind = action
                    if kind == "metadata":
                        values = payload.get("ids")
                        if not isinstance(values, list) or not 1 <= len(values) <= 100:
                            raise ValueError("expected 1 to 100 gallery IDs")
                        ids = list(dict.fromkeys(map(identifier, values)))
                    run = db.execute("INSERT INTO maintenance_runs(kind,status,created_at) VALUES(?,'running',?)",
                                     (kind, time.time())).lastrowid
                    db.execute("DELETE FROM maintenance_runs WHERE id NOT IN (SELECT id FROM maintenance_runs ORDER BY id DESC LIMIT 20)")
            self.stop.clear()
            self.active = run
            self.worker = threading.Thread(target=self._run, args=(run, kind, ids), name="nh-maintenance", daemon=True)
            self.worker.start()
            self.state.library.events.publish("maintenance")
        return {"id": run}

    def _integrity(self, key, full):
        library = self.state.library
        archive_path = library.manager.archive_path(str(key))
        with library.manager.gallery_lock(str(key)), open_archive(archive_path) as (archive, info):
            pages = set()
            issues = []
            total = 0
            for member in archive.infolist():
                if self.stop.is_set():
                    return None
                if not safe_member(member):
                    issues.append("unsafe member name or symlink")
                    continue
                if member.is_dir():
                    continue
                if Path(member.filename).suffix.lower() not in IMAGE_SUFFIXES:
                    if full:
                        if not supported(member, MAX_IMAGE_BYTES):
                            issues.append("unsupported, encrypted, or oversized auxiliary member")
                        else:
                            with archive.open(member) as source:
                                while not self.stop.is_set() and source.read(65536):
                                    pass
                    continue
                stem = Path(member.filename).stem
                if not stem.isdecimal():
                    issues.append("image without a numeric page")
                    continue
                number = int(stem)
                if number in pages:
                    issues.append("duplicate page number")
                pages.add(number)
                total += member.file_size
                if not supported(member, MAX_IMAGE_BYTES) or total > max(info.st_size * 20, 1024**3):
                    issues.append("unsupported, encrypted, or oversized image")
                    continue
                if full:
                    with archive.open(member) as page:
                        while not self.stop.is_set() and page.read(65536):
                            pass
            if pages and (min(pages) not in (0, 1) or max(pages) - min(pages) + 1 != len(pages)):
                issues.append("missing pages")
            if not pages:
                issues.append("no readable image pages")
            else:
                try:
                    library.manager._validate_archive(archive, str(key), verify_crc=False)
                except ValueError as exc:
                    issues.append(str(exc))
            return ", ".join(dict.fromkeys(issues))

    def _archive_ids(self, run):
        with self.connect() as db:
            cursor = db.execute("SELECT cursor FROM maintenance_runs WHERE id=?", (run,)).fetchone()[0]
        while not self.stop.is_set():
            with self.connect() as db:
                rows = db.execute("SELECT id FROM galleries WHERE id>? ORDER BY id LIMIT 100", (cursor,)).fetchall()
            if not rows:
                return
            for (cursor,) in rows:
                yield cursor

    def _repair(self, gallery):
        library = self.state.library
        path = library.manager.archive_path(str(gallery))
        try:
            metadata = library._fetch_index_metadata(str(gallery))
            if self.stop.is_set():
                return ""
            with library.manager.gallery_lock(str(gallery)):
                library.database.index_archive(path, metadata=metadata, source_name="upstream")
            with self.connect() as db:
                db.execute("DELETE FROM metadata_repair WHERE gallery_id=?", (gallery,))
            return ""
        except (OSError, *ZIP_ERRORS) as exc:
            message = library.manager._redact(f"{type(exc).__name__}: {exc}")
            with self.connect() as db:
                row = db.execute("SELECT attempts FROM metadata_repair WHERE gallery_id=?", (gallery,)).fetchone()
                attempts = min((row[0] + 1 if row else 1), 12)
                db.execute("INSERT OR REPLACE INTO metadata_repair VALUES(?,?,?,?)",
                           (gallery, attempts, time.time() + min(3600, 2**attempts * 10), message))
            return message

    def _backup(self):
        path = self.state.backup_dir
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink():
            raise ValueError("backup directory is a symlink")
        backup = path / f"library-{time.time_ns()}.sqlite3"
        temporary = backup.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)

        def cancelled(*_):
            if self.stop.is_set():
                raise InterruptedError("backup cancelled")

        try:
            target = sqlite3.connect(temporary)
            try:
                with self.connect() as source:
                    source.backup(target, pages=128, progress=cancelled, sleep=.05)
                if target.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                    raise ValueError("backup integrity check failed")
            finally:
                target.close()
            os.replace(temporary, backup)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        for old in sorted(path.glob("library-*.sqlite3"), reverse=True)[5:]:
            old.unlink()

    def _duplicates(self):
        # Use an ephemeral SQLite table for digests and stream candidates by size.
        with self.connect() as db, sqlite3.connect("") as work:
            work.execute("CREATE TABLE digests(digest BLOB PRIMARY KEY, gallery_id INTEGER)")
            rows = db.execute("""SELECT g.id FROM galleries g JOIN
                (SELECT archive_size FROM galleries WHERE archive_size>0 GROUP BY archive_size HAVING count(*)>1) d
                ON d.archive_size=g.archive_size ORDER BY g.id""")
            for (key,) in rows:
                if self.stop.is_set():
                    return
                path = self.state.library.manager.archive_path(str(key))
                try:
                    with self.state.library.manager.gallery_lock(str(key)):
                        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
                            digest = hashlib.sha256()
                            for chunk in iter(lambda: source.read(65536), b""):
                                if self.stop.is_set():
                                    return
                                digest.update(chunk)
                    token = digest.digest()
                    original = work.execute("SELECT gallery_id FROM digests WHERE digest=?", (token,)).fetchone()
                    if original:
                        yield key, f"Identical SHA-256 to gallery #{original[0]}"
                    else:
                        work.execute("INSERT INTO digests VALUES(?,?)", (token, key))
                        yield key, ""
                except OSError as exc:
                    yield key, f"Cannot read archive ({type(exc).__name__})"

    def _run(self, run, kind, ids):
        status = "succeeded"
        try:
            if kind == "backup":
                self._backup()
            elif kind == "duplicates":
                for key, reason in self._duplicates():
                    self._record(run, key, reason)
                    if self.stop.wait(.025):
                        break
            else:
                for key in (ids if ids is not None else self._archive_ids(run)):
                    if self.stop.is_set():
                        break
                    try:
                        reason = self._repair(key) if kind == "metadata" else self._integrity(key, kind == "crc")
                    except (OSError, *ZIP_ERRORS) as exc:
                        reason = f"Unreadable archive ({type(exc).__name__})"
                    if not self.stop.is_set():
                        self._record(run, key, reason or "")
                    if self.stop.wait(1 if kind == "metadata" else .025):
                        break
        except (OSError, sqlite3.Error, ValueError) as exc:
            if not self.stop.is_set():
                status = "failed"
                self._record(run, 0, f"Task failed ({type(exc).__name__})")
        finally:
            with self.connect() as db:
                db.execute("UPDATE maintenance_runs SET status=?,finished_at=? WHERE id=?",
                           ("cancelled" if self.stop.is_set() else status, time.time(), run))
            self.state.library.events.publish("maintenance")

    def _record(self, run, gallery, reason):
        with self.connect() as db:
            if reason:
                db.execute("INSERT OR REPLACE INTO maintenance_results VALUES(?,?,?)", (run, gallery, reason))
            db.execute("""UPDATE maintenance_runs SET cursor=?,checked=checked+1,issue_count=issue_count+? WHERE id=?""",
                       (gallery, int(bool(reason)), run))
        if reason or gallery % 20 == 0:
            self.state.library.events.publish("maintenance")
