"""Persistent, independently bounded cache pools with background reclamation."""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
import uuid
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Callable

try:
    from server.archive import revision
except ModuleNotFoundError:
    from archive import revision


@dataclass(frozen=True)
class CacheSettings:
    html_ttl_seconds: int = 15 * 60
    api_ttl_seconds: int = 60
    html_max_age_seconds: int = 7 * 24 * 60 * 60
    html_max_bytes: int = 512 * 1024 * 1024
    extract_max_bytes: int = 5 * 1024 * 1024 * 1024
    preview_max_age_seconds: int = 24 * 60 * 60
    preview_max_bytes: int = 2 * 1024 * 1024 * 1024
    sweep_interval_seconds: int = 60 * 60
    eviction_target_percent: int = 50
    access_flush_interval_seconds: int = 30
    eviction_batch_entries: int = 128
    min_free_bytes: int = 64 * 1024 * 1024

    def __post_init__(self):
        if not 1 <= self.eviction_target_percent <= 99:
            raise ValueError("cache eviction target must be from 1 through 99 percent")
        for name, value in vars(self).items():
            if type(value) is not int or value <= 0:
                raise ValueError(f"cache {name} must be a positive integer")

    @classmethod
    def from_env(cls, env: dict[str, str]) -> "CacheSettings":
        names = {
            "html_ttl_seconds": "NH_HTML_CACHE_TTL_SECONDS",
            "api_ttl_seconds": "NH_API_CACHE_TTL_SECONDS",
            "html_max_age_seconds": "NH_HTML_CACHE_MAX_AGE_SECONDS",
            "html_max_bytes": "NH_HTML_CACHE_MAX_BYTES",
            "extract_max_bytes": "NH_EXTRACT_CACHE_MAX_BYTES",
            "preview_max_age_seconds": "NH_PREVIEW_CACHE_MAX_AGE_SECONDS",
            "preview_max_bytes": "NH_PREVIEW_CACHE_MAX_BYTES",
            "sweep_interval_seconds": "NH_CACHE_SWEEP_INTERVAL_SECONDS",
            "eviction_target_percent": "NH_CACHE_EVICTION_TARGET_PERCENT",
            "access_flush_interval_seconds": "NH_CACHE_ACCESS_FLUSH_INTERVAL_SECONDS",
            "eviction_batch_entries": "NH_CACHE_EVICTION_BATCH_ENTRIES",
            "min_free_bytes": "NH_CACHE_MIN_FREE_BYTES",
        }
        values: dict[str, int] = {}
        defaults = cls()
        for field_name, env_name in names.items():
            raw = env.get(env_name)
            value = int(raw) if raw is not None else getattr(defaults, field_name)
            if value <= 0:
                raise ValueError(f"{env_name} must be greater than zero")
            values[field_name] = value
        return cls(**values)



ROOTS = {"html": "html", "metadata": "html", "proxy": "html", "preview": "preview", "extract": "extract"}
POOLS = tuple(dict.fromkeys(ROOTS.values()))
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
TEMP = re.compile(r"^\..+\.[0-9a-f]{32}\.tmp$")
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class CachedImage:
    cache: LocalCache
    path: Path
    fetch: Callable[[], bytes] = field(compare=False, repr=False)

    @property
    def name(self):
        return self.path.name

    @contextmanager
    def open(self):
        with ExitStack() as stack:
            asset = stack.enter_context(self.cache.open(self.path))
            if asset is None:
                # Use the existing bounded gallery lock table for the same cache key.
                with self.cache.manager.gallery_lock(f"cache:{self.path}"):
                    asset = stack.enter_context(self.cache.open(self.path, count=False))
                    if asset is None:
                        data = self.fetch()
                        asset = self.cache.write_bytes(self.path, data, lease=stack)
                        # Serve the bounded upstream response when persistence is unavailable.
                        if not asset:
                            source = stack.enter_context(BytesIO(data))
                            digest = hashlib.sha256(data).hexdigest()
                            asset = source, len(data), None, (digest,)
            yield asset

    def read_bytes(self):
        with self.open() as (source, *_):
            return source.read()


class LocalCache:
    def __init__(self, manager, settings: CacheSettings, *, autostart: bool = True) -> None:
        self.manager = manager
        self.settings = settings
        self.root = manager.local_cache_root()
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink():
            raise ValueError("cache root must not be a symlink")
        self.lock = threading.RLock()
        self.run_lock = threading.Lock()
        self.wake = threading.Event()
        self.stop_event = threading.Event()
        self.dirty: dict[str, float] = {}
        self.active: dict[str, int] = {}
        self.writing: set[str] = set()
        self.purge: set[str] = set()
        self.reserved = 0
        self.targets: dict[str, int] = {}
        self.retry: dict[str, float] = {}
        self.stats = {pool: dict.fromkeys(("hits", "misses", "runs", "freed_bytes", "failures",
                                         "duration_seconds", "last_cleanup"), 0) for pool in POOLS}
        self.reconciliation = dict.fromkeys(("runs", "entries", "stats", "errors", "last_run"), 0)
        self.db = self._index()
        self.worker = None
        if autostart:
            self.worker = threading.Thread(target=self._run, name="nh-cache-sweeper", daemon=True)
            self.worker.start()

    def _index(self):
        path = self.root / "cache.sqlite3"
        # The index is expendable. Never recover by removing anything outside these names.
        for suffix in ("", "-wal", "-shm", "-journal"):
            if path.with_name(path.name + suffix).is_symlink():
                raise ValueError("cache index must not be a symlink")
        for attempt in range(2):
            db = sqlite3.connect(path, check_same_thread=False)
            try:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=NORMAL")
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS entries(
                      key TEXT PRIMARY KEY, pool TEXT NOT NULL REFERENCES totals(pool),
                      size INTEGER NOT NULL, accessed REAL NOT NULL, modified REAL NOT NULL,
                      state TEXT NOT NULL DEFAULT 'ready'
                    );
                    CREATE INDEX IF NOT EXISTS entries_lru ON entries(pool, accessed, key);
                    CREATE TABLE IF NOT EXISTS totals(pool TEXT PRIMARY KEY, bytes INTEGER NOT NULL, entries INTEGER NOT NULL);
                    INSERT OR IGNORE INTO totals VALUES ('html',0,0),('preview',0,0),('extract',0,0);
                    CREATE TRIGGER IF NOT EXISTS add_entry AFTER INSERT ON entries BEGIN
                      UPDATE totals SET bytes=bytes+NEW.size,entries=entries+1 WHERE pool=NEW.pool;
                    END;
                    CREATE TRIGGER IF NOT EXISTS resize_entry AFTER UPDATE OF size ON entries BEGIN
                      UPDATE totals SET bytes=bytes+NEW.size-OLD.size WHERE pool=NEW.pool;
                    END;
                    CREATE TRIGGER IF NOT EXISTS remove_entry AFTER DELETE ON entries BEGIN
                      UPDATE totals SET bytes=bytes-OLD.size,entries=entries-1 WHERE pool=OLD.pool;
                    END;
                """)
                if db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok":
                    return db
                raise sqlite3.DatabaseError("cache index failed integrity check")
            except sqlite3.DatabaseError as exc:
                db.close()
                code = getattr(exc, "sqlite_errorcode", sqlite3.SQLITE_CORRUPT) & 0xff
                if attempt or code not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                    raise
                for suffix in ("", "-wal", "-shm", "-journal"):
                    path.with_name(path.name + suffix).unlink(missing_ok=True)
        raise AssertionError("unreachable")

    def proxy_path(self, path_with_query: str) -> Path:
        digest = hashlib.sha256(path_with_query.encode("utf-8")).hexdigest()
        return self.root / "proxy" / f"{digest}.html"

    def api_path(self, path_with_query: str) -> Path:
        digest = hashlib.sha256(path_with_query.encode("utf-8")).hexdigest()
        return self.root / "proxy" / f"api-{digest}.json"

    @staticmethod
    def _parts(key: str) -> tuple[str, ...]:
        parts = tuple(key.split("/"))
        if len(parts) < 2 or parts[0] not in ROOTS or any(
            part in {"", ".", ".."} or part.startswith(".") for part in parts
        ) or (parts[0] == "extract" and len(parts) != 2):
            raise ValueError("path is outside the cache pools")
        return parts

    def _key(self, path: Path) -> str:
        key = path.relative_to(self.root).as_posix()
        self._parts(key)
        return key

    @contextmanager
    def _directory(self, parts, *, create=False):
        fd = os.open(self.root, DIRECTORY)
        try:
            for part in parts:
                if create:
                    try:
                        os.mkdir(part, dir_fd=fd)
                    except FileExistsError:
                        pass
                child = os.open(part, DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def _record(self, key, pool, size, accessed, modified):
        self.db.execute("""
            INSERT INTO entries(key,pool,size,accessed,modified) VALUES (?,?,?,?,?)
            ON CONFLICT(key) DO UPDATE SET size=excluded.size,modified=excluded.modified,
              accessed=max(entries.accessed,excluded.accessed)
            WHERE entries.size != excluded.size OR entries.modified != excluded.modified
        """, (key, pool, size, accessed, modified))

    def _totals(self, pool):
        return self.db.execute("SELECT bytes,entries FROM totals WHERE pool=?", (pool,)).fetchone()

    def _high(self, pool):
        return getattr(self.settings, f"{pool}_max_bytes")

    def _low(self, pool):
        return self._high(pool) * self.settings.eviction_target_percent // 100

    def _touch(self, key, now):
        self.dirty[key] = now
        if len(self.dirty) >= 4096:
            self.wake.set()
            # Foreground keeps a fixed bound even when the sweeper is busy.
            self._flush(128)

    def _flush(self, limit=None):
        if not self.dirty:
            return
        keys = list(self.dirty) if limit is None else list(self.dirty)[:limit]
        with self.db:
            self.db.executemany("UPDATE entries SET accessed=max(accessed,?) WHERE key=?",
                                ((self.dirty[key], key) for key in keys))
        for key in keys:
            del self.dirty[key]

    @contextmanager
    def open(self, path: Path, *, count=True):
        key = self._key(path)
        parts = self._parts(key)
        pool = ROOTS[parts[0]]
        asset = None
        with ExitStack() as resources:
            with self.lock:
                try:
                    with self._directory(parts[:-1]) as directory:
                        fd = os.open(parts[-1], FILE, dir_fd=directory)
                    source = resources.enter_context(os.fdopen(fd, "rb"))
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise FileNotFoundError(path)
                except (FileNotFoundError, NotADirectoryError, PermissionError):
                    pass
                except OSError as exc:
                    if exc.errno != errno.ELOOP:
                        raise
                else:
                    self.active[key] = self.active.get(key, 0) + 1
                    self._touch(key, time.time())
                    asset = source, info.st_size, info.st_mtime, revision(info)
                if count:
                    self.stats[pool]["hits" if asset else "misses"] += 1
            try:
                yield asset
            finally:
                if asset is not None:
                    with self.lock:
                        self.active[key] -= 1
                        if not self.active[key]:
                            del self.active[key]
                            if key in self.purge:
                                self.wake.set()

    def read_bytes(self, path: Path, ttl_seconds: int, *, count: bool = True) -> tuple[bytes, bool] | None:
        with self.open(path, count=count) as asset:
            if asset is None:
                return None
            source, size, modified, _revision = asset
            if size > self._high(ROOTS[self._parts(self._key(path))[0]]):
                return None
            return source.read(size), time.time() - modified <= ttl_seconds

    def read_html(self, path: Path, *, count: bool = True) -> tuple[str, bool] | None:
        cached = self.read_bytes(path, self.settings.html_ttl_seconds, count=count)
        return (cached[0].decode("utf-8", "replace"), cached[1]) if cached else None

    def write_html(self, path: Path, source: str) -> None:
        self.write_bytes(path, source.encode("utf-8"))

    def write_bytes(self, path: Path, data: bytes, *, lease: ExitStack | None = None):
        key = self._key(path)
        parts = self._parts(key)
        pool = ROOTS[parts[0]]
        size = len(data)
        if parts[0] == "extract":
            raise ValueError("new extract entries are disabled")
        if size > self._high(pool):
            return False
        temp = f".{parts[-1]}.{uuid.uuid4().hex}.tmp"
        try:
            with self._directory(parts[:-1], create=True) as directory:
                with self.lock:
                    usage = os.fstatvfs(directory)
                    if key in self.writing:
                        return False
                    if usage.f_bavail * usage.f_frsize - self.reserved - size < self.settings.min_free_bytes:
                        self._schedule(pool)
                        return False
                    self.reserved += size
                    self.writing.add(key)
                try:
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    with os.fdopen(os.open(temp, flags, 0o600, dir_fd=directory), "wb") as target:
                        target.write(data)
                        target.flush()
                        modified = os.fstat(target.fileno()).st_mtime
                    asset = True
                    with self.lock, self.db:
                        os.replace(temp, parts[-1], src_dir_fd=directory, dst_dir_fd=directory)
                        self._record(key, pool, size, time.time(), modified)
                        if lease is not None:
                            asset = lease.enter_context(self.open(path, count=False))
                        if self._totals(pool)[0] > self._high(pool):
                            self._schedule(pool)
                finally:
                    with self.lock:
                        self.writing.remove(key)
                        self.reserved -= size
                    try:
                        os.unlink(temp, dir_fd=directory)
                    except FileNotFoundError:
                        pass
        except (OSError, sqlite3.Error) as exc:
            if isinstance(exc, sqlite3.Error):
                code = getattr(exc, "sqlite_errorcode", 0) & 0xff
                if code != sqlite3.SQLITE_FULL:
                    raise
            elif exc.errno not in {errno.ENOSPC, errno.EDQUOT, errno.ELOOP, errno.ENOTDIR, errno.EACCES}:
                raise
            with self.lock:
                self.stats[pool]["failures"] += 1
                self._schedule(pool)
            return False
        return asset

    def _schedule(self, pool, *, target=None):
        target = self._low(pool) if target is None else target
        self.targets[pool] = min(target, self.targets.get(pool, target))
        self.wake.set()

    def request_cleanup(self, pool, *, clear=False):
        if pool not in POOLS:
            raise ValueError("unknown cache pool")
        with self.lock:
            self._schedule(pool, target=0 if clear else None)

    def snapshot(self):
        with self.lock:
            pools = {}
            for pool, stats in self.stats.items():
                size, entries = self._totals(pool)
                pools[pool] = {**stats, "bytes": size, "entries": entries, "high": self._high(pool),
                               "low": self._low(pool), "running": pool in self.targets,
                               "blocked": self.retry.get(pool, 0) > time.monotonic()}
            return {"pools": pools, "reconciliation": dict(self.reconciliation)}

    def _delete(self, key, pool, size, *, explicit=False):
        if key in self.active or key in self.writing:
            if explicit:
                self.purge.add(key)
            return False
        parts = self._parts(key)
        try:
            with self._directory(parts[:-1]) as directory:
                info = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
                if pool == "extract" and stat.S_ISDIR(info.st_mode):
                    shutil.rmtree(parts[-1], dir_fd=directory)
                elif stat.S_ISREG(info.st_mode):
                    os.unlink(parts[-1], dir_fd=directory)
                else:
                    # A replaced symlink/directory is no longer a valid entry.
                    size = 0
        except (FileNotFoundError, NotADirectoryError):
            size = 0
        except OSError:
            self.db.execute("UPDATE entries SET state='blocked' WHERE key=?", (key,))
            self.stats[pool]["failures"] += 1
            return False
        self.db.execute("DELETE FROM entries WHERE key=?", (key,))
        self.stats[pool]["freed_bytes"] += size
        self.dirty.pop(key, None)
        self.purge.discard(key)
        return True

    def _evict(self, pool, target=None, expires=None):
        start = time.monotonic()
        cursor = (-1e300, "")
        blocked = False
        while not self.stop_event.is_set():
            with self.lock, self.db:
                self._flush()
                if target is not None and self._totals(pool)[0] <= target and (
                    target > 0 or self._totals(pool)[1] == 0
                ):
                    break
                rows = self.db.execute("""
                    SELECT accessed,key,size FROM entries
                    WHERE pool=? AND (accessed,key)>(?,?) AND accessed<?
                    ORDER BY accessed,key LIMIT ?
                """, (pool, *cursor, expires or 1e300, self.settings.eviction_batch_entries)).fetchall()
                if not rows:
                    break
                for accessed, key, size in rows:
                    cursor = accessed, key
                    if not self._delete(key, pool, size):
                        blocked = True
                    if target is not None and self._totals(pool)[0] <= target and (
                        target > 0 or self._totals(pool)[1] == 0
                    ):
                        break
            self.stop_event.wait(.005)
        with self.lock:
            self.stats[pool]["runs"] += 1
            self.stats[pool]["last_cleanup"] = time.time()
            self.stats[pool]["duration_seconds"] += time.monotonic() - start
            if target is not None:
                size, count = self._totals(pool)
                unfinished = size > target or (target == 0 and count > 0)
                if unfinished:
                    self.retry[pool] = time.monotonic() + (5 if blocked else 1)
                elif self.targets.get(pool) == target:
                    self.targets.pop(pool, None)
                    self.retry.pop(pool, None)

    def _walk(self, parts, *, tree=False):
        """Yield no-follow file/directory names under an explicitly opened cache subtree."""
        try:
            with self._directory(parts) as directory, os.scandir(directory) as listing:
                for entry in listing:
                    child = (*parts, entry.name)
                    if entry.is_symlink():
                        continue
                    if entry.name.startswith("."):
                        if TEMP.fullmatch(entry.name):
                            self._orphan(directory, entry)
                        elif tree and entry.is_file(follow_symlinks=False):
                            yield child, entry.stat(follow_symlinks=False)
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if parts == ("extract",):
                            yield child, entry.stat(follow_symlinks=False)
                        else:
                            yield from self._walk(child, tree=tree)
                    elif entry.is_file(follow_symlinks=False) and parts != ("extract",):
                        yield child, entry.stat(follow_symlinks=False)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            return
        except OSError as exc:
            with self.lock:
                self.reconciliation["errors"] += 1
            if exc.errno != errno.ELOOP:
                LOG.debug("cache reconciliation skipped a directory", exc_info=True)

    def _orphan(self, directory, entry):
        # A current publisher owns a fresh temp name. Cross-version leftovers age out.
        if time.time() - entry.stat(follow_symlinks=False).st_mtime <= 86400:
            return
        with self.lock:
            if self.writing:
                return
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.name, dir_fd=directory)
            else:
                os.unlink(entry.name, dir_fd=directory)

    def _refresh(self, parts, root_info):
        key = "/".join(parts)
        pool = ROOTS[parts[0]]
        size = root_info.st_size
        accessed = max(root_info.st_atime, root_info.st_mtime)
        if pool == "extract":
            size = sum(info.st_size for _parts, info in self._walk(parts, tree=True))
            try:
                with self._directory(parts) as directory:
                    marker = os.stat(".complete", dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISREG(marker.st_mode):
                        accessed = marker.st_mtime
            except OSError:
                pass
        with self.lock, self.db:
            if key in self.writing or self.stop_event.is_set():
                return
            try:
                with self._directory(parts[:-1]) as directory:
                    current = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
                if revision(current) != revision(root_info):
                    return
            except OSError:
                return
            self._record(key, pool, size, accessed, root_info.st_mtime)

    def _reconcile(self):
        visited = stat_calls = 0
        for root in ROOTS:
            for parts, info in self._walk((root,)):
                if self.stop_event.is_set():
                    return
                self._refresh(parts, info)
                visited += 1
                if visited % self.settings.eviction_batch_entries == 0:
                    self.stop_event.wait(.005)
        cursor = ""
        while not self.stop_event.is_set():
            with self.lock, self.db:
                rows = self.db.execute("SELECT key FROM entries WHERE key>? ORDER BY key LIMIT ?",
                                       (cursor, self.settings.eviction_batch_entries)).fetchall()
                if not rows:
                    break
                for (key,) in rows:
                    cursor = key
                    if key in self.writing:
                        continue
                    try:
                        parts = self._parts(key)
                        with self._directory(parts[:-1]) as directory:
                            stat_calls += 1
                            info = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
                        mode = stat.S_ISDIR if parts[0] == "extract" else stat.S_ISREG
                        if mode(info.st_mode):
                            continue
                    except OSError as exc:
                        if exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                            continue
                    except ValueError:
                        pass
                    self.db.execute("DELETE FROM entries WHERE key=?", (key,))
                    self.dirty.pop(key, None)
            self.stop_event.wait(.005)
        with self.lock:
            self.reconciliation["runs"] += 1
            self.reconciliation["entries"] += visited
            self.reconciliation["stats"] += 2 * visited + stat_calls
            self.reconciliation["last_run"] = time.time()
            for pool in POOLS:
                if self._totals(pool)[0] > self._high(pool):
                    self._schedule(pool)

    def remove_gallery(self, gallery_id):
        removed = []
        for parts in (("html", gallery_id), ("metadata", f"{gallery_id}.json"),
                      ("extract", gallery_id), ("preview", gallery_id)):
            pool = ROOTS[parts[0]]
            candidates = ([(parts, None)] if parts[0] in {"metadata", "extract"} else self._walk(parts))
            for entry, info in candidates:
                key = "/".join(entry)
                with self.lock, self.db:
                    row = self.db.execute("SELECT size FROM entries WHERE key=?", (key,)).fetchone()
                    path = self.root.joinpath(*entry)
                    if (info or path.exists()) and self._delete(key, pool, row[0] if row else 0, explicit=True):
                        removed.append(str(path))
        return removed

    def cleanup(self):
        """Run a full maintenance pass explicitly. Normal writes only signal the worker."""
        with self.run_lock:
            self._maintenance()

    def _maintenance(self):
        self._reconcile()
        for pool, max_age in (("html", self.settings.html_max_age_seconds),
                              ("preview", self.settings.preview_max_age_seconds)):
            self._evict(pool, expires=time.time() - max_age)
        self._pending()

    def _pending(self):
        with self.lock, self.db:
            for key in tuple(self.purge):
                row = self.db.execute("SELECT size FROM entries WHERE key=?", (key,)).fetchone()
                self._delete(key, ROOTS[self._parts(key)[0]], row[0] if row else 0, explicit=True)
            targets = tuple(self.targets.items())
        for pool, target in targets:
            if self.retry.get(pool, 0) <= time.monotonic():
                self._evict(pool, target=target)

    def _run(self):
        next_sweep = 0
        next_flush = time.monotonic() + self.settings.access_flush_interval_seconds
        while not self.stop_event.is_set():
            self.wake.clear()
            try:
                with self.run_lock:
                    now = time.monotonic()
                    if now >= next_sweep:
                        self._maintenance()
                        next_sweep = time.monotonic() + self.settings.sweep_interval_seconds
                    else:
                        self._pending()
                    with self.lock:
                        if now >= next_flush:
                            self._flush()
                            next_flush = time.monotonic() + self.settings.access_flush_interval_seconds
                        timeout = min(next_sweep, next_flush, *self.retry.values()) - time.monotonic()
            except (OSError, sqlite3.Error):
                LOG.exception("cache maintenance failed")
                timeout = 5
                next_sweep = time.monotonic() + timeout
            self.wake.wait(max(.01, timeout))

    def close(self):
        self.stop_event.set()
        self.wake.set()
        if self.worker:
            self.worker.join()
        with self.lock:
            self._flush()
            self.db.close()
