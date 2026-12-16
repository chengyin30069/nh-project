#!/usr/bin/env python3
"""LAN-only HTTP API for queueing nh-project downloads."""

from __future__ import annotations

import argparse
import signal
import select
import sqlite3
import hashlib
import html
import weakref
from contextlib import ExitStack
from email.utils import formatdate, parsedate_to_datetime
import ipaddress
import json
import mimetypes
import os
import queue
import random
import re
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from collections import deque
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, quote, unquote, urlparse

from PIL import Image, ImageOps

try:
    from server.archive import ArchiveImage, ArchiveReader, IMAGE_SUFFIXES, ZIP_ERRORS, cover_html, open_archive, revision
    from server.upstream import Singleflight, UpstreamClient, Response as UpstreamResponse
    from server.events import EventFeed
    from server.job_store import JobStore
    from server.library_state import LibraryState
    from server.cache import CacheSettings, CachedImage, LocalCache
    from server.library_db import GALLERY_TYPES, LibraryDatabase, LibraryIndexer, parse_gallery_metadata
    from server.catalog_api import CatalogAPI, DIRECTORIES, TAXONOMY
    from server.config import config_environment, find_config_path, load_yaml_config
except ModuleNotFoundError:  # Direct execution: python3 server/nh_server.py
    from archive import ArchiveImage, ArchiveReader, IMAGE_SUFFIXES, ZIP_ERRORS, cover_html, open_archive, revision
    from upstream import Singleflight, UpstreamClient, Response as UpstreamResponse
    from events import EventFeed
    from job_store import JobStore
    from library_state import LibraryState
    from cache import CacheSettings, CachedImage, LocalCache
    from library_db import GALLERY_TYPES, LibraryDatabase, LibraryIndexer, parse_gallery_metadata
    from catalog_api import CatalogAPI, DIRECTORIES, TAXONOMY
    from config import config_environment, find_config_path, load_yaml_config


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
APP_ASSET_PREFIX = "/_nh-local/app/assets/"
BRAND_LOGO_PATH = PROJECT_ROOT / "logo.png"
DEFAULT_LOGO_PATH = PROJECT_ROOT / "server" / "static" / "nhentai-logo.svg"
mimetypes.add_type("image/webp", ".webp")
DEFAULT_ALLOWED_NETWORKS = (
    "192.168.50.0/24",
    "127.0.0.1/32",
    "::1/128",
    "172.17.0.0/16",
    "100.64.0.0/10",
)
TERMINAL_STATUSES = {"succeeded", "failed", "cancelled"}
GALLERY_ID_RE = re.compile(r"^[0-9]+$")
GALLERY_PAGE_RE = re.compile(r"^/g/([0-9]+)/?$")
GALLERY_READER_RE = re.compile(r"^/g/([0-9]+)/([0-9]+)/?$")
LOCAL_GALLERY_PAGE_RE = re.compile(r"^/downloads/g/([0-9]+)/?$")
LOCAL_GALLERY_READER_RE = re.compile(r"^/downloads/g/([0-9]+)/([0-9]+)/?$")
MEDIA_RE = re.compile(r"^/media/([0-9]+)/([^/]+)$")
LOCAL_THUMB_RE = re.compile(r"^/local-thumbnail/([0-9]+)/([^/]+)$")
CATALOG_THUMB_RE = re.compile(r"^/catalog-thumbnail/([0-9]+)$")
PREVIEW_MEDIA_RE = re.compile(r"^/preview-media/([0-9]+)/([0-9]+)$")
PREVIEW_THUMB_RE = re.compile(r"^/preview-thumbnail/([0-9]+)/([0-9]+)$")
LOCAL_API_PREFIX = "/_nh-local/api"
MAX_JSON_BODY_BYTES = 64 * 1024
BRAND_HEAD_HTML = (
    '<link rel="icon" href="/logo.png">'
    '<link rel="apple-touch-icon" href="/logo.png">'
    '<meta name="theme-color" content="#008edb">'
)
ROOT_URL_ATTRIBUTE_RE = re.compile(
    r'(?P<prefix>\s(?:href|src|action|poster|data-upstream-href|data-local-href|data-nh-fallback-src)\s*=\s*["\'])(?P<url>/(?!/)[^"\']*)(?P<suffix>["\'])',
    re.IGNORECASE,
)
ABS_NHENTAI_HREF_RE = re.compile(
    r'(?P<prefix>\s(?:href|action)=["\'])https://nhentai\.net(?P<url>/[^"\']*)(?P<suffix>["\'])',
    re.IGNORECASE,
)
def is_valid_gallery_id(value: object) -> bool:
    return isinstance(value, str) and bool(GALLERY_ID_RE.fullmatch(value))


def normalize_base_path(value: str | None) -> str:
    """Return a canonical URL mount path, or an empty string for root."""

    value = (value or "").strip()
    if value in {"", "/"}:
        return ""
    if not value.startswith("/") or value.startswith("//"):
        raise ValueError("base path must start with exactly one slash")
    if "?" in value or "#" in value or any(part in {".", ".."} for part in value.split("/")):
        raise ValueError("base path must not contain a query, fragment, or dot segment")
    return value.rstrip("/")


def add_base_path(value: str, base_path: str) -> str:
    if not base_path or not value.startswith("/") or value.startswith("//"):
        return value
    if value == base_path or value.startswith(f"{base_path}/"):
        return value
    return f"{base_path}{value}"


def prefix_html_paths(source: str, base_path: str) -> str:
    if not base_path:
        return source
    return ROOT_URL_ATTRIBUTE_RE.sub(
        lambda match: f"{match.group('prefix')}{add_base_path(match.group('url'), base_path)}{match.group('suffix')}",
        source,
    )


def parse_networks(values: Iterable[str]) -> tuple[ipaddress._BaseNetwork, ...]:
    return tuple(ipaddress.ip_network(value, strict=False) for value in values)


def is_ip_allowed(address: str, networks: Iterable[ipaddress._BaseNetwork]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in network for network in networks)


def resolve_client_ip(
    peer_address: str,
    forwarded_for: str | None,
    trusted_proxies: Iterable[ipaddress._BaseNetwork],
) -> str:
    """Resolve an X-Forwarded-For chain only when the socket peer is trusted."""

    if not forwarded_for or not is_ip_allowed(peer_address, trusted_proxies):
        return peer_address
    try:
        chain = [str(ipaddress.ip_address(item.strip())) for item in forwarded_for.split(",")]
        chain.append(str(ipaddress.ip_address(peer_address)))
    except ValueError:
        return peer_address
    while len(chain) > 1 and is_ip_allowed(chain[-1], trusted_proxies):
        chain.pop()
    return chain[-1]


def expand_path(value: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(value))).resolve()


def load_cookie_env(cookie_file: Path, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Load cookie.sh into an env dict without exposing secrets as argv."""

    env = dict(base_env or os.environ)
    if not cookie_file.exists():
        return env

    source_env = dict(env)
    source_env["NH_COOKIE_FILE"] = str(cookie_file)
    result = subprocess.run(
        ["bash", "-lc", 'set -a; source "$NH_COOKIE_FILE"; set +a; env -0'],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=source_env,
        check=False,
    )
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"failed to load {cookie_file}: {message}")

    loaded: dict[str, str] = {}
    for item in result.stdout.split(b"\0"):
        if not item or b"=" not in item:
            continue
        key, value = item.split(b"=", 1)
        loaded[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return loaded


@dataclass
class Job:
    job_id: str
    gallery_id: str
    status: str = "queued"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    return_code: int | None = None
    error: str | None = None
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=80))
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    last_saved: float = 0
    published: bool = False

    def to_dict(self, log_limit=None) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "id": self.gallery_id,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "return_code": self.return_code,
            "error": self.error,
            "logs": list(self.logs) if log_limit is None else list(self.logs)[-log_limit:] if log_limit else [],
        }


class DownloadManager:
    def __init__(
        self,
        *,
        project_root: Path = PROJECT_ROOT,
        script_path: Path | None = None,
        storage_dir: Path | None = None,
        env: dict[str, str] | None = None,
        downloader_command: list[str] | None = None,
        persistent: bool = False,
        autostart: bool = True,
    ) -> None:
        self.project_root = project_root
        self.script_path = script_path or project_root / "nh2_requireCfToken.sh"
        self.env = dict(env or os.environ)
        self.upstream_auth: dict[str, str] = {}
        self.env.setdefault("NH_FOLDER_PATH", str(Path.home() / "nh"))
        self.env.setdefault("NH_MAX_RETRY", "20")
        self.env.setdefault("NH_MEDIA_SERVER_LIST", "1 2 3 4 5 6 7 8 9")
        low_resource = self.env.get("NH_LOW_RESOURCE_MODE", "").lower() in {"1", "true"}
        self.env.setdefault("NH_PARALLEL", "8" if low_resource else "100")
        self.storage_dir = storage_dir or expand_path(self.env["NH_FOLDER_PATH"])
        self.downloader_command = downloader_command

        self.jobs: dict[str, Job] = {}
        self.active_by_gallery_id: dict[str, str] = {}
        self.gallery_locks = weakref.WeakValueDictionary()
        self.queued_job_ids: deque[str] = deque()
        self.recent_job_ids: deque[str] = deque(maxlen=30)
        self.lock = threading.RLock()
        self.queue: queue.Queue[Job | None] = queue.Queue(maxsize=1024)
        self.stopping = threading.Event()
        self.running: Job | None = None
        self.process: subprocess.Popen | None = None
        self.kill_timer: threading.Timer | None = None
        self.store = JobStore(self.local_cache_root()) if persistent else None
        self.worker: threading.Thread | None = None
        self.archive_ready_callback = None
        self.gallery_deleted_callback = None
        self.change_callback = None
        self.cache = None
        if self.store:
            for record in self.store.records():
                gallery_id = record.pop("id")
                logs = record.pop("logs")
                job = Job(gallery_id=gallery_id, logs=deque(logs, maxlen=80), **record)
                self.jobs[job.job_id] = job
                self.active_by_gallery_id[gallery_id] = job.job_id
                if job.status == "running":
                    archive = self.archive_path(gallery_id)
                    archive.with_name(f".{gallery_id}.cbz.{job.job_id}.tmp").unlink(missing_ok=True)
                    if archive.exists():
                        self._set_status(job, "queued")
                        self.queued_job_ids.append(job.job_id)
                        self.queue.put_nowait(job)
                    else:
                        job.logs.append("Previous process stopped. Retry to resume completed pages.")
                        self._set_status(job, "failed", error="interrupted by service restart")
                elif job.status == "queued":
                    self.queued_job_ids.append(job.job_id)
                    self.queue.put_nowait(job)
                else:
                    self._remember(job)
        if autostart:
            self.start()

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        self.worker = threading.Thread(target=self._worker_loop, name="nh-download-worker", daemon=True)
        self.worker.start()

    def _complete_archive(self, gallery_id: str) -> bool:
        try:
            with open_archive(self.archive_path(gallery_id)) as (archive, _info):
                self._validate_archive(archive, gallery_id, verify_crc=True)
            return True
        except (OSError, *ZIP_ERRORS):
            return False

    @staticmethod
    def _validate_archive(archive, gallery_id, *, verify_crc, cancelled=None):
        images = {Path(item.filename).name for item in archive.filelist
                  if not item.is_dir() and item.file_size > 0
                  and Path(item.filename).suffix.lower() in IMAGE_SUFFIXES}
        if not images:
            raise ValueError("download contains no images")
        if "cover_page.html" in archive.NameToInfo and archive.getinfo("cover_page.html").file_size <= 8 * 1024 * 1024:
            metadata = parse_gallery_metadata(archive.read("cover_page.html").decode("utf-8", "replace"), gallery_id)
            if metadata:
                pages = metadata.get("pages")
                legacy_images = metadata.get("images")
                expected = set()
                if isinstance(pages, list):
                    expected = {Path(item["path"]).name for item in pages if isinstance(item, dict) and isinstance(item.get("path"), str)}
                elif isinstance(legacy_images, dict) and isinstance(legacy_images.get("pages"), list):
                    expected = {str(index) + suffix for index, item in enumerate(legacy_images["pages"], 1)
                                if isinstance(item, dict)
                                and (suffix := {"j": ".jpg", "p": ".png", "g": ".gif", "w": ".webp"}.get(item.get("t")))}
                if expected - images:
                    raise ValueError("download is missing expected images")
        if verify_crc:
            for item in archive.filelist:
                if cancelled is not None and cancelled.is_set():
                    raise InterruptedError("download stopped")
                if not item.is_dir():
                    with archive.open(item) as source:
                        while source.read(65536):
                            if cancelled is not None and cancelled.is_set():
                                raise InterruptedError("download stopped")

    def submit(self, gallery_id: str) -> tuple[Job, bool]:
        if not is_valid_gallery_id(gallery_id) or len(gallery_id) > 18:
            raise ValueError("gallery id must contain 1 to 18 digits")

        with self.gallery_lock(gallery_id):
            with self.lock:
                existing = self.jobs.get(self.active_by_gallery_id.get(gallery_id))
                if existing and existing.status not in TERMINAL_STATUSES:
                    return existing, False
                if self.stopping.is_set() or self.queue.full():
                    raise queue.Full("download queue is full or shutting down")
            job = Job(job_id=uuid.uuid4().hex, gallery_id=gallery_id)
            archive_path = self.archive_path(gallery_id)
            if archive_path.exists():
                valid = self._complete_archive(gallery_id) if self.store else True
                job.status = "succeeded" if valid else "failed"
                job.finished_at = time.time()
                job.error = None if valid else "existing archive failed verification"
                job.logs.append(f"{archive_path.name} already exists")
                if valid:
                    try:
                        self._archive_callback(archive_path)
                    except RuntimeError as exc:
                        job.status = "failed"
                        job.error = str(exc)
            with self.lock:
                if self.stopping.is_set() or self.queue.full():
                    raise queue.Full("download queue is full or shutting down")
                self._persist(job)
                self.jobs[job.job_id] = job
                self.active_by_gallery_id[gallery_id] = job.job_id
                if job.status in TERMINAL_STATUSES:
                    self._remember(job)
                else:
                    self.queued_job_ids.append(job.job_id)
                    self.queue.put_nowait(job)
                self._notify_change(gallery_id)
            return job, True

    def control(self, job_id, action):
        with self.lock:
            job = self.jobs.get(job_id) if isinstance(job_id, str) else None
            if not job:
                raise FileNotFoundError("job not found")
            if action == "cancel":
                if job.status == "queued":
                    self.queued_job_ids.remove(job.job_id)
                    try:
                        self._set_status(job, "cancelled")
                    except sqlite3.Error:
                        self.queued_job_ids.appendleft(job.job_id)
                        raise
                elif job.status == "running" and not job.published:
                    job.cancel.set()
                    if self.running is job and self.process is not None:
                        self._interrupt(self.process)
                return job.to_dict()
            if action != "retry" or job.status not in ("failed", "cancelled"):
                raise ValueError("only failed or stopped jobs can be retried")
        return self.submit(job.gallery_id)[0].to_dict()

    def _interrupt(self, process):
        if self.kill_timer is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return

        def force():
            with self.lock:
                if self.process is process:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

        self.kill_timer = threading.Timer(2, force)
        self.kill_timer.daemon = True
        self.kill_timer.start()

    def close(self):
        self.stopping.set()
        with self.lock:
            if self.running and not self.running.published:
                self.running.cancel.set()
                if self.process:
                    self._interrupt(self.process)
        if self.worker and self.worker.is_alive():
            self.queue.put(None)
            self.worker.join()
        if self.store:
            self.store.close()
            self.store = None

    def _persist(self, job):
        if self.store:
            self.store.save(job)
            job.last_saved = time.monotonic()

    def _notify_change(self, gallery_id):
        if self.change_callback is not None:
            self.change_callback("queue", gallery_id)

    def _remember(self, job):
        if job.job_id in self.recent_job_ids:
            self.recent_job_ids.remove(job.job_id)
        if len(self.recent_job_ids) == self.recent_job_ids.maxlen:
            old = self.jobs.pop(self.recent_job_ids.pop(), None)
            if old and self.active_by_gallery_id.get(old.gallery_id) == old.job_id:
                self.active_by_gallery_id.pop(old.gallery_id, None)
        self.recent_job_ids.appendleft(job.job_id)

    def _archive_callback(self, archive):
        if self.archive_ready_callback is not None:
            try:
                self.archive_ready_callback(archive)
            except Exception as exc:
                raise RuntimeError(f"CBZ saved, but library indexing failed ({type(exc).__name__}). "
                                   "Retry to update the library.") from exc

    def get_job(self, job_id: str) -> Job | None:
        with self.lock:
            return self.jobs.get(job_id)

    def gallery_status(self, gallery_id: str) -> dict[str, object]:
        if not is_valid_gallery_id(gallery_id):
            raise ValueError("gallery id must contain digits only")

        with self.lock:
            job_id = self.active_by_gallery_id.get(gallery_id)
            job = self.jobs.get(job_id) if job_id else None
            return {
                "id": gallery_id,
                "downloaded": self.archive_path(gallery_id).exists(),
                "job_id": job.job_id if job else None,
                "status": job.status if job else None,
                "error": job.error if job else None,
            }

    def galleries_status(self, gallery_ids: Iterable[str]) -> dict[str, dict[str, object]]:
        return {gallery_id: self.gallery_status(gallery_id) for gallery_id in gallery_ids}

    def queue_snapshot(self, log_limit=None, *, active_limit=None) -> dict[str, object]:
        with self.lock:
            running = [job.to_dict(log_limit) for job in self.jobs.values() if job.status == "running"]
            queued = [
                self.jobs[job_id].to_dict(log_limit)
                for job_id in self.queued_job_ids
                if job_id in self.jobs and self.jobs[job_id].status == "queued"
            ]
            recent = [
                self.jobs[job_id].to_dict(log_limit)
                for job_id in self.recent_job_ids
                if job_id in self.jobs and self.jobs[job_id].status in TERMINAL_STATUSES
            ]
            return {
                "running": running,
                "queued": queued if active_limit is None else queued[:active_limit],
                "recent": recent,
                "counts": {
                    "running": len(running),
                    "queued": len(queued),
                    "recent": len(recent),
                },
            }

    def queue_changes(self, ids):
        with self.lock:
            ids = set(ids)
            return {
                "jobs": [job.to_dict(0) for job in self.jobs.values() if job.gallery_id in ids],
                "recent": list(self.recent_job_ids),
                "counts": {"running": int(self.running is not None and self.running.status == "running"),
                           "queued": len(self.queued_job_ids), "recent": len(self.recent_job_ids)},
            }

    def delete_gallery(self, gallery_id: str) -> dict[str, object]:
        if not is_valid_gallery_id(gallery_id):
            raise ValueError("gallery id must contain digits only")
        with self.gallery_lock(gallery_id):
            return self._delete_gallery(gallery_id)

    def _delete_gallery(self, gallery_id: str) -> dict[str, object]:
        with self.lock:
            job_id = self.active_by_gallery_id.get(gallery_id)
            job = self.jobs.get(job_id) if job_id else None
            if job and job.status not in TERMINAL_STATUSES:
                return {
                    "id": gallery_id,
                    "deleted": False,
                    "blocked": True,
                    "status": job.status,
                    "error": "gallery has an active download job",
                }

        deleted_paths: list[str] = []
        for path in (
            self.folder_path(gallery_id),
            self.archive_path(gallery_id),
        ):
            if path.is_dir():
                shutil.rmtree(path)
                deleted_paths.append(str(path))
            elif path.exists():
                path.unlink()
                deleted_paths.append(str(path))
        cache = self.cache or LocalCache(self, CacheSettings(), autostart=False)
        try:
            deleted_paths.extend(cache.remove_gallery(gallery_id))
        finally:
            if self.cache is None:
                cache.close()
        if self.gallery_deleted_callback is not None:
            self.gallery_deleted_callback(gallery_id)

        with self.lock:
            if self.active_by_gallery_id.get(gallery_id) == job_id:
                self.active_by_gallery_id.pop(gallery_id, None)
        self._notify_change(gallery_id)

        return {
            "id": gallery_id,
            "deleted": bool(deleted_paths),
            "blocked": False,
            "deleted_paths": deleted_paths,
        }

    def batch(self, action: str, gallery_ids: list[str]) -> dict[str, object]:
        results = []
        counts = dict.fromkeys(("succeeded", "skipped", "failed"), 0)
        for gallery_id in dict.fromkeys(gallery_ids):
            outcome = "skipped"
            error = None
            with self.gallery_lock(gallery_id):
                try:
                    state = self.gallery_status(gallery_id)
                    busy = state["status"] in {"queued", "running"}
                    if action == "download" and not state["downloaded"] and not busy:
                        _job, created = self.submit(gallery_id)
                        if created:
                            outcome = "succeeded"
                    elif action == "delete" and state["downloaded"] and not busy:
                        result = self.delete_gallery(gallery_id)
                        if result["deleted"]:
                            outcome = "succeeded"
                except Exception as exc:
                    outcome = "failed"
                    print(f"batch {action} for {gallery_id} failed: {exc}")
                    error = f"Could not {action} gallery {gallery_id}"
                state = self.gallery_status(gallery_id)
            counts[outcome] += 1
            results.append({"id": gallery_id, "outcome": outcome, "error": error, "state": state})
        return {"results": results, "counts": counts}

    def archive_path(self, gallery_id: str) -> Path:
        return self.storage_dir / f"{gallery_id}.cbz"

    def folder_path(self, gallery_id: str) -> Path:
        return self.storage_dir / gallery_id

    def local_cache_root(self) -> Path:
        return self.storage_dir / ".nh-local"

    def local_html_dir(self, gallery_id: str) -> Path:
        return self.local_cache_root() / "html" / gallery_id

    def local_metadata_path(self, gallery_id: str) -> Path:
        return self.local_cache_root() / "metadata" / f"{gallery_id}.json"

    def local_extract_dir(self, gallery_id: str) -> Path:
        return self.local_cache_root() / "extract" / gallery_id

    def local_preview_dir(self, gallery_id: str) -> Path:
        return self.local_cache_root() / "preview" / gallery_id

    def gallery_lock(self, gallery_id: str) -> threading.RLock:
        with self.lock:
            return self.gallery_locks.setdefault(gallery_id, threading.RLock())

    def _worker_loop(self) -> None:
        while True:
            job = self.queue.get()
            try:
                with self.lock:
                    if job is None or self.stopping.is_set():
                        return
                    if job.status != "queued":
                        continue
                    self.queued_job_ids.remove(job.job_id)
                    self.running = job
                    self._set_status(job, "running")
                self._run_job(job)
            except sqlite3.Error as exc:
                # Preserve the durable queued/running record for recovery.
                print(f"download store failed: {type(exc).__name__}", flush=True)
                self.stopping.set()
                return
            finally:
                with self.lock:
                    self.running = None
                self.queue.task_done()

    def _redact(self, message: str) -> str:
        for name in ("NH_COOKIE", "NH_USER_AGENT"):
            secret = self.upstream_auth.get(name) or self.env.get(name)
            if secret:
                message = message.replace(secret, "[redacted]")
        return re.sub(r"(?i)(cf_clearance|csrftoken)=[^;\s]+", r"\1=[redacted]", message)[:1024]

    def _append_log(self, job: Job, message: str) -> None:
        line = self._redact(message.rstrip())
        if line:
            with self.lock:
                job.logs.append(line)
                if self.store and job.status == "running" and time.monotonic() - job.last_saved >= 1:
                    self._persist(job)

    def _set_status(self, job: Job, status: str, *, error: str | None = None) -> None:
        with self.lock:
            previous = job.status, job.started_at, job.finished_at, job.error
            job.status = status
            if status == "running":
                job.started_at = time.time()
            if status in TERMINAL_STATUSES:
                job.finished_at = time.time()
            job.error = self._redact(error) if error else None
            try:
                self._persist(job)
            except sqlite3.Error:
                job.status, job.started_at, job.finished_at, job.error = previous
                raise
            if status in TERMINAL_STATUSES:
                self._remember(job)
            self._notify_change(job.gallery_id)

    def _run_job(self, job: Job) -> None:
        archive = self.archive_path(job.gallery_id)
        try:
            if job.cancel.is_set():
                raise InterruptedError("download stopped")
            if archive.exists():
                if self.store and not self._complete_archive(job.gallery_id):
                    raise ValueError("existing archive failed verification")
            else:
                self.storage_dir.mkdir(parents=True, exist_ok=True)
                return_code = self._run_downloader(job)
                with self.lock:
                    job.return_code = return_code
                if return_code != 0:
                    raise RuntimeError(f"downloader exited with code {return_code}")
                self._package_cbz(job)
            self._archive_callback(archive)
        except Exception as exc:
            self._append_log(job, f"ERROR: {exc}")
            self._set_status(job, "cancelled" if job.cancel.is_set() and not job.published else "failed", error=str(exc))
            return
        self._set_status(job, "succeeded")

    def _run_downloader(self, job: Job) -> int:
        command = self.downloader_command if self.downloader_command is not None else [str(self.script_path)]
        self._append_log(job, f"Starting download for {job.gallery_id}")
        with self.lock:
            if job.cancel.is_set():
                raise InterruptedError("download stopped")
            process = subprocess.Popen(
                [*command, job.gallery_id], cwd=self.project_root,
                env={**self.env, **self.upstream_auth, "NH_FOLDER_PATH": str(self.storage_dir)},
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1,
                start_new_session=True, pass_fds=(self.store.fd,) if self.store else (),
            )
            self.process = process
        try:
            with process:
                assert process.stdout is not None
                try:
                    for line in iter(lambda: process.stdout.readline(4096), ""):
                        self._append_log(job, line)
                except BaseException:
                    with self.lock:
                        self._interrupt(process)
                    raise
                return process.wait()
        finally:
            with self.lock:
                if self.kill_timer is not None:
                    self.kill_timer.cancel()
                    self.kill_timer = None
                    if job.cancel.is_set():
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                self.process = None

    def _package_cbz(self, job: Job) -> None:
        folder = self.folder_path(job.gallery_id)
        archive = self.archive_path(job.gallery_id)
        if archive.exists():
            if self.store and not self._complete_archive(job.gallery_id):
                raise ValueError("existing archive failed verification")
            self._append_log(job, f"{archive.name} already exists")
            return
        if not folder.is_dir() or folder.is_symlink():
            raise FileNotFoundError(f"download folder not found: {folder}")

        temp_archive = archive.with_name(f".{archive.name}.{job.job_id}.tmp")
        self._append_log(job, f"Packaging {archive.name}")
        try:
            with zipfile.ZipFile(temp_archive, "x", compression=zipfile.ZIP_STORED) as zf:
                for path in sorted(folder.rglob("*")):
                    if job.cancel.is_set():
                        raise InterruptedError("download stopped")
                    if path.is_file() and not path.is_symlink() and path.suffix not in {".part", ".aria2"}:
                        method = zipfile.ZIP_STORED if path.suffix.lower() in IMAGE_SUFFIXES else zipfile.ZIP_DEFLATED
                        zf.write(path, path.relative_to(folder), compress_type=method)
            with open_archive(temp_archive) as (zf, _info):
                self._validate_archive(zf, job.gallery_id, verify_crc=True, cancelled=job.cancel)
            with temp_archive.open("rb") as source:
                os.fsync(source.fileno())
            with self.gallery_lock(job.gallery_id), self.lock:
                if job.cancel.is_set():
                    raise InterruptedError("download stopped")
                if archive.exists():
                    raise FileExistsError("archive appeared before publication")
                os.replace(temp_archive, archive)
                job.published = True
                directory = os.open(archive.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            try:
                shutil.rmtree(folder)
            except OSError as exc:
                self._append_log(job, f"Archive published. Download folder cleanup failed ({type(exc).__name__}).")
            self._append_log(job, f"Created {archive}")
        except Exception:
            temp_archive.unlink(missing_ok=True)
            raise


@dataclass(frozen=True)
class ProxyResponse:
    data: bytes
    content_type: str
    status: int = HTTPStatus.OK
    stale: bool = False


class LocalRedirect(Exception):
    def __init__(self, location: str, *, no_store: bool = False) -> None:
        super().__init__(location)
        self.location = location
        self.no_store = no_store


class UpstreamHeaderError(RuntimeError):
    pass


class LocalLibrary:
    PUBLIC_PREFIXES = {
        "artist",
        "artists",
        "categories",
        "category",
        "character",
        "characters",
        "group",
        "groups",
        "language",
        "languages",
        "parodies",
        "parody",
        "random",
        "search",
        "tag",
        "tags",
        "taxonomy",
        "users",
    }
    BLOCKED_PREFIXES = {"api", "favorites", "login", "register", "upload"}
    PUBLIC_API_PATTERNS = (
        re.compile(r"^/api/v2/(?:cdn|config)$"),
        re.compile(r"^/api/v2/galleries(?:/(?:popular|random|tagged|[0-9]+(?:/(?:comments|related|suggestions))?))?$"),
        re.compile(r"^/api/v2/gts/(?:backlog|new-tags)$"),
        re.compile(r"^/api/v2/search$"),
        re.compile(r"^/api/v2/tags/(?:search|(?:tag|artist|parody|character|group|language|category)(?:/[^/]+)?)$"),
        re.compile(r"^/api/v2/taxonomy(?:/(?:resolved|stats|[0-9]+(?:/(?:comments|edits))?))?$"),
        re.compile(r"^/api/v2/users/[0-9]+/[^/]+$"),
    )

    def __init__(
        self,
        manager: DownloadManager,
        *,
        env: dict[str, str] | None = None,
        cache_settings: CacheSettings | None = None,
        cache_autostart: bool = True,
        index_autostart: bool | None = None,
    ) -> None:
        self.manager = manager
        self.env = dict(env or os.environ)
        self.cache = LocalCache(
            manager,
            cache_settings or CacheSettings.from_env(self.env),
            autostart=cache_autostart,
        )
        self.manager.cache = self.cache
        self.archives = ArchiveReader(manager)
        self._last_random_ids: tuple[str, ...] = ()
        self._random_lock = threading.Lock()
        low_resource = self.env.get("NH_LOW_RESOURCE_MODE", "").lower() in {"1", "true"}
        self.thumbnail_slots = threading.BoundedSemaphore(1 if low_resource else 2)
        self.events = EventFeed(limit=4 if low_resource else 8)
        self.database = LibraryDatabase(manager.storage_dir, on_catalog_change=lambda: self.events.publish("catalog"))
        self.manager.change_callback = self.events.publish
        self.upstream = UpstreamClient(low_resource=low_resource)
        self.singleflight = Singleflight()
        self.indexer = LibraryIndexer(
            self.database,
            self._fetch_index_metadata,
            autostart=False, request_interval=2 if low_resource else 1,
            scan_interval=int(self.env.get("NH_INDEX_RECONCILE_SECONDS", "3600" if low_resource else "1800")),
            poll_interval=int(self.env.get("NH_INDEX_POLL_SECONDS", "900" if low_resource else "300")),
            gallery_lock=manager.gallery_lock,
        )
        self.state = LibraryState(self)
        start_indexer = cache_autostart if index_autostart is None else index_autostart
        if start_indexer:
            self.indexer.start()
        self.manager.archive_ready_callback = self._archive_ready
        self.manager.gallery_deleted_callback = self._archive_deleted

    def _archive_ready(self, archive: Path) -> None:
        try:
            with self.manager.gallery_lock(archive.stem):
                if self.database.archive_needs_index(archive):
                    status = self.database.index_archive(archive)
                else:
                    record = self.database.gallery(archive.stem)
                    if record is None:
                        raise FileNotFoundError(archive)
                    status = record["metadata_status"]
            if status == "pending" and self.indexer.worker is not None:
                metadata = self._fetch_index_metadata(archive.stem)
                with self.manager.gallery_lock(archive.stem):
                    self.database.index_archive(archive, metadata=metadata, source_name="upstream")
        except Exception:
            if self.indexer.worker is not None:
                self.indexer.notify(archive.stem)
            raise

    def _archive_deleted(self, gallery_id: str) -> None:
        self.database.delete_gallery(gallery_id)
        if self.indexer.worker is not None:
            self.indexer.notify(gallery_id)

    def _fetch_index_metadata(self, gallery_id: str) -> dict[str, object]:
        response = self.public_api_response(f"/api/v2/galleries/{gallery_id}")
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"upstream metadata returned HTTP {response.status}")
        metadata = json.loads(response.data)
        if not isinstance(metadata, dict) or str(metadata.get("id")) != gallery_id:
            raise ValueError("upstream gallery metadata is invalid")
        return metadata

    def _index_for_synchronous_use(self) -> None:
        if self.indexer.worker is None:
            self.indexer.index_now(repair_remote=False)

    def random_records(self, limit: int) -> list[dict[str, object]]:
        self._index_for_synchronous_use()
        records = self.database.random(limit)
        with self._random_lock:
            current_ids = tuple(str(record["id"]) for record in records)
            if current_ids == self._last_random_ids and len(records) == limit:
                records = self.database.random(limit)
                current_ids = tuple(str(record["id"]) for record in records)
            self._last_random_ids = current_ids
        return records

    def preview_media_path(self, gallery_id: str, page: str) -> ArchiveImage | CachedImage | None:
        if self.manager.archive_path(gallery_id).exists():
            return self.page_image_path(gallery_id, page)
        metadata = self._preview_metadata(gallery_id)
        pages = metadata.get("pages")
        if not isinstance(pages, list):
            return None
        page_number = int(page)
        if page_number < 1 or page_number > len(pages) or not isinstance(pages[page_number - 1], dict):
            return None
        remote_path = pages[page_number - 1].get("path")
        if not isinstance(remote_path, str) or not remote_path.startswith("galleries/"):
            return None
        suffix = Path(remote_path).suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            return None
        target = self.manager.local_preview_dir(gallery_id) / f"{page_number}{suffix}"
        return CachedImage(self.cache, target, lambda: self._fetch_cdn_image(remote_path, page_number))

    def preview_thumbnail_path(self, gallery_id: str, page: str) -> CachedImage | None:
        metadata = self._detail_preview_metadata(gallery_id)
        pages = metadata.get("pages")
        if not isinstance(pages, list):
            return None
        page_number = int(page)
        if page_number < 1 or page_number > len(pages) or not isinstance(pages[page_number - 1], dict):
            return None
        item = pages[page_number - 1]
        remote_path = item.get("thumbnail")
        if not isinstance(remote_path, str) or not remote_path.startswith("galleries/"):
            full_path = item.get("path")
            if not isinstance(full_path, str) or not full_path.startswith("galleries/"):
                return None
            full = Path(full_path)
            remote_path = f"{full.parent.as_posix()}/{full.stem}t{full.suffix}"
        suffix = Path(remote_path).suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            return None
        target = self.manager.local_preview_dir(gallery_id) / "thumbnails" / f"{page_number}{suffix}"
        return CachedImage(self.cache, target, lambda: self._fetch_cdn_thumbnail(remote_path, page_number))

    def proxy_html(self, path_with_query: str) -> str:
        if not self.is_public_html_path(path_with_query):
            raise PermissionError("route is not available on the local gallery")
        source, stale = self._cached_proxy_html(path_with_query)
        return self.rewrite_html(source, stale=stale)

    def proxy_response(self, path_with_query: str) -> ProxyResponse:
        if self._looks_like_html_path(path_with_query):
            return ProxyResponse(self.proxy_html(path_with_query).encode("utf-8"), "text/html; charset=utf-8")
        response = self._fetch_nhentai(path_with_query)
        return ProxyResponse(response.data, response.content_type, response.status)

    def public_api_response(self, path_with_query: str) -> ProxyResponse:
        path = urlparse(path_with_query).path
        if path == "/api/v2/zones" or path.startswith("/api/v2/zones/"):
            return ProxyResponse(b'{"zones":{}}', "application/json; charset=utf-8")
        if not self.is_public_api_path(path):
            raise PermissionError("API route is not available on the local gallery")

        cache_path = self.cache.api_path(path_with_query)
        cached = self.cache.read_bytes(cache_path, self.cache.settings.api_ttl_seconds)
        if cached is not None and cached[1]:
            return ProxyResponse(cached[0], "application/json; charset=utf-8")
        def refresh():
            latest = self.cache.read_bytes(cache_path, self.cache.settings.api_ttl_seconds, count=False) or cached
            if latest is not None and latest[1]:
                return ProxyResponse(latest[0], "application/json; charset=utf-8")
            try:
                response = self._fetch_nhentai(path_with_query)
            except Exception:
                if latest is not None:
                    return ProxyResponse(latest[0], "application/json; charset=utf-8", stale=True)
                raise
            if 200 <= response.status < 300:
                self.cache.write_bytes(cache_path, response.data)
            if response.status >= 500 and latest is not None:
                return ProxyResponse(latest[0], "application/json; charset=utf-8", stale=True)
            return ProxyResponse(response.data, response.content_type, response.status)

        return self.singleflight.call(("api", path_with_query), refresh)

    def page_image_path(self, gallery_id: str, page: str) -> ArchiveImage | None:
        manifest = self.archives.manifest(gallery_id)
        index = manifest.by_page.get(page)
        return manifest.images[index] if index is not None else None

    def media_path(self, gallery_id: str, filename: str) -> ArchiveImage | None:
        return self.archives.manifest(gallery_id).by_name.get(filename)

    def local_thumbnail_path(self, gallery_id: str, filename: str) -> CachedImage | None:
        image = self.media_path(gallery_id, filename)
        if image is None:
            return None
        key = hashlib.sha256(repr((image.version, image.member)).encode()).hexdigest()
        target = self.manager.local_preview_dir(gallery_id) / "local-thumbnails" / f"{key}.webp"
        return CachedImage(self.cache, target, lambda: self._render_thumbnail(image))

    def _render_thumbnail(self, image: ArchiveImage) -> bytes:
        with self.thumbnail_slots:
            with image.open() as (source, size, *_):
                if size > 16 * 1024 * 1024:
                    raise ValueError("page is too large to generate a thumbnail")
                original = BytesIO(source.read())
            try:
                with Image.open(original, formats=("JPEG", "PNG", "WEBP", "GIF")) as page:
                    if page.width * page.height > 16_000_000:
                        raise ValueError("page has too many pixels to generate a thumbnail")
                    page.thumbnail((440, 440))
                    ImageOps.exif_transpose(page, in_place=True)
                    mode = "RGBA" if page.has_transparency_data else "RGB"
                    target = BytesIO()
                    page.convert(mode).save(target, "WEBP", quality=78, method=1)
                    return target.getvalue()
            except Image.DecompressionBombError as exc:
                raise ValueError("page has too many pixels to generate a thumbnail") from exc

    def catalog_thumbnail_path(self, gallery_id: str) -> ArchiveImage | None:
        images = self.archives.manifest(gallery_id).images
        return images[0] if images else None

    def rewrite_html(self, source: str, *, stale: bool = False) -> str:
        source = re.sub(
            r"<link\b[^>]*\brel=[\"'][^\"']*\b(?:icon|shortcut icon|apple-touch-icon)\b[^\"']*[\"'][^>]*>",
            "",
            source,
            flags=re.IGNORECASE,
        )
        source = re.sub(r"<meta\b[^>]*(?:delegate-ch|tsyndicate|exoclick)[^>]*>", "", source, flags=re.IGNORECASE)
        source = re.sub(
            r"<script\b[^>]*\bsrc=[\"'][^\"']*(?:cloudflareinsights|tsyndicate|exoclick|popads)[^\"']*[\"'][^>]*>\s*</script>",
            "",
            source,
            flags=re.IGNORECASE,
        )
        source = re.sub(r"<iframe\b[^>]*>.*?</iframe>", "", source, flags=re.IGNORECASE | re.DOTALL)
        source = re.sub(
            r"<a\b[^>]*\bhref=[\"'](?:https?:)?//[^\"']*(?:tsyndicate|exoclick|popads)[^\"']*[\"'][^>]*>.*?</a>",
            "",
            source,
            flags=re.IGNORECASE | re.DOTALL,
        )
        source = re.sub(
            r"<li\b[^>]*\bclass=[\"'][^\"']*(?:menu-sign-in|menu-register)[^\"']*[\"'][^>]*>.*?</li>",
            "",
            source,
            flags=re.IGNORECASE | re.DOTALL,
        )
        source = re.sub(
            r"(?P<prefix>\bsrc=[\"'])(?:https?:)?//(?:www\.)?nhentai\.net/logo\.svg(?P<suffix>[\"'])",
            r"\g<prefix>/logo.png\g<suffix>",
            source,
            flags=re.IGNORECASE,
        )
        source = re.sub(
            r"(?P<prefix>\bsrc=[\"'])(?:\./|/)?logo\.svg(?P<suffix>[\"'])",
            r"\g<prefix>/logo.png\g<suffix>",
            source,
            flags=re.IGNORECASE,
        )
        rewritten = ABS_NHENTAI_HREF_RE.sub(r"\g<prefix>\g<url>\g<suffix>", source)
        rewritten = re.sub(r'(?P<quote>["\'])(?:(?:\.\./)|(?:\./))+_app/', r'\g<quote>/_app/', rewritten)
        rewritten = re.sub(r"(<head\b[^>]*>)", rf"\1{BRAND_HEAD_HTML}", rewritten, count=1, flags=re.IGNORECASE)
        menu = '<nav><a href="/">Discover</a> · <a href="/downloads/">Downloads</a> · <a href="/queue/">Queue</a></nav>'
        rewritten = re.sub(r"(<body\b[^>]*>)", rf"\1{menu}", rewritten, count=1, flags=re.IGNORECASE)
        if stale:
            banner = '<div class="nh-local-stale">Upstream unavailable — showing cached content.</div>'
            rewritten = re.sub(r"(<body\b[^>]*>)", rf"\1{banner}", rewritten, count=1, flags=re.IGNORECASE)
        return rewritten

    def catalog_source(self, path: str) -> tuple[str, bool]:
        try:
            return self._cached_proxy_html(path)
        except LocalRedirect as redirect:
            original, target = urlparse(path), urlparse(redirect.location)
            if target.path.rstrip("/") != original.path.rstrip("/") or not self.is_public_html_path(redirect.location):
                raise RuntimeError("Upstream catalog redirected outside the requested listing") from redirect
            return self._cached_proxy_html(redirect.location)

    def _cached_proxy_html(self, path_with_query: str) -> tuple[str, bool]:
        cache_path = self.cache.proxy_path(path_with_query)
        is_random = urlparse(path_with_query).path.rstrip("/") == "/random"
        cached = None if is_random else self.cache.read_html(cache_path)
        if cached is not None and cached[1]:
            return cached[0], False
        def refresh():
            latest = None if is_random else self.cache.read_html(cache_path, count=False) or cached
            if latest is not None and latest[1]:
                return latest[0], False
            try:
                response = self._fetch_nhentai(path_with_query)
                if response.final_path != self._normalized_path(path_with_query):
                    raise LocalRedirect(response.final_path, no_store=is_random)
                if response.status >= 400:
                    raise RuntimeError(f"upstream returned HTTP {response.status}")
                source = response.data.decode(response.charset, "replace")
            except LocalRedirect:
                raise
            except Exception:
                if latest is not None:
                    return latest[0], True
                raise
            if not is_random:
                self.cache.write_html(cache_path, source)
            return source, False

        return refresh() if is_random else self.singleflight.call(("html", path_with_query), refresh)

    def update_upstream_auth(self, payload: dict[str, object]) -> None:
        changes = {}
        for field, key in (("cookie", "NH_COOKIE"), ("user_agent", "NH_USER_AGENT")):
            value = payload.get(field, "")
            if not isinstance(value, str):
                raise UpstreamHeaderError("Cookie and User-Agent must be text.")
            if value.strip(" "):
                changes[key] = value.strip(" ")
        if not changes:
            raise UpstreamHeaderError("Enter a Cookie or User-Agent to update.")
        with self.manager.lock:
            updated = {**self.manager.upstream_auth, **changes}
            self._upstream_headers(include_cookie=True, credentials=updated)
            self.manager.upstream_auth = updated

    def _upstream_headers(self, *, include_cookie: bool, credentials: dict[str, str] | None = None) -> dict[str, str]:
        fields = [("User-Agent", "auth.user_agent", "NH_USER_AGENT")]
        if include_cookie:
            fields.append(("Cookie", "auth.cookie", "NH_COOKIE"))
        overrides = self.manager.upstream_auth if credentials is None else credentials
        headers = {}
        for header, setting, env_key in fields:
            value = overrides.get(env_key, self.env.get(env_key))
            if not value:
                continue
            invalid = re.search(r"[^\x20-\x7e\x80-\xff]", value)
            if invalid:
                raise UpstreamHeaderError(
                    f"{setting} ({env_key}) contains U+{ord(invalid[0]):04X} "
                    f"at character {invalid.start() + 1}. Copy the complete {header} header from the browser."
                )
            headers[header] = value
        return headers

    def _fetch_nhentai(self, path_with_query: str) -> UpstreamResponse:
        return self.upstream.get(f"https://nhentai.net{path_with_query}",
                                 self._upstream_headers(include_cookie=True))

    def _normalized_path(self, path_with_query: str) -> str:
        parsed = urlparse(path_with_query)
        path = parsed.path or "/"
        return f"{path}?{parsed.query}" if parsed.query else path

    def is_public_html_path(self, path_with_query: str) -> bool:
        path = urlparse(path_with_query).path
        if path == "/":
            return True
        first = path.strip("/").split("/", 1)[0].lower()
        return first in self.PUBLIC_PREFIXES and first not in self.BLOCKED_PREFIXES

    def is_public_api_path(self, path: str) -> bool:
        return any(pattern.fullmatch(path) for pattern in self.PUBLIC_API_PATTERNS)

    def _looks_like_html_path(self, path_with_query: str) -> bool:
        path = urlparse(path_with_query).path
        if path.startswith("/_app/"):
            return False
        suffix = Path(path).suffix.lower()
        return suffix in {"", ".html"}

    def _preview_metadata(self, gallery_id: str) -> dict[str, object]:
        path = self.manager.local_preview_dir(gallery_id) / "metadata.json"
        try:
            cached = self.cache.read_bytes(path, self.cache.settings.preview_max_age_seconds)
            if cached is not None:
                return self._normalize_preview_metadata(json.loads(cached[0]), gallery_id)
        except (OSError, ValueError):
            pass
        try:
            response = self.public_api_response(f"/api/v2/galleries/{gallery_id}")
            if not 200 <= response.status < 300:
                raise RuntimeError(f"upstream metadata returned HTTP {response.status}")
            metadata = self._normalize_preview_metadata(json.loads(response.data), gallery_id)
        except (OSError, RuntimeError, ValueError) as api_error:
            try:
                cached = self.cache.read_bytes(self.manager.local_metadata_path(gallery_id), self.cache.settings.html_ttl_seconds)
                if cached is None:
                    raise FileNotFoundError(gallery_id)
                metadata = self._normalize_preview_metadata(json.loads(cached[0]), gallery_id)
            except (OSError, ValueError):
                cached_html = self.manager.local_html_dir(gallery_id) / "cover_page.html"
                cached = self.cache.read_html(cached_html)
                if cached is None:
                    raise api_error
                metadata = self._normalize_preview_metadata(parse_gallery_metadata(cached[0], gallery_id), gallery_id)
        self.cache.write_bytes(path, json.dumps(metadata, ensure_ascii=False).encode("utf-8"))
        return metadata

    @staticmethod
    def _normalize_preview_metadata(metadata: object, gallery_id: str) -> dict[str, object]:
        if not isinstance(metadata, dict) or str(metadata.get("id")) != gallery_id:
            raise ValueError("upstream gallery metadata is invalid")
        if isinstance(metadata.get("pages"), list):
            return metadata
        images = metadata.get("images")
        legacy_pages = images.get("pages") if isinstance(images, dict) else None
        media_id = str(metadata.get("media_id") or "")
        if not isinstance(legacy_pages, list) or not media_id.isdigit():
            raise ValueError("upstream gallery metadata has no pages")
        extensions = {"j": ".jpg", "p": ".png", "g": ".gif", "w": ".webp"}
        pages = []
        for number, item in enumerate(legacy_pages, 1):
            suffix = extensions.get(str(item.get("t"))) if isinstance(item, dict) else None
            if not suffix:
                pages.append({"number": number})
                continue
            pages.append({"number": number, "path": f"galleries/{media_id}/{number}{suffix}",
                          "thumbnail": f"galleries/{media_id}/{number}t{suffix}"})
        return {**metadata, "pages": pages}

    def _detail_preview_metadata(self, gallery_id: str) -> dict[str, object]:
        source = self._archive_cover_html(gallery_id) or ""
        try:
            return self._normalize_preview_metadata(parse_gallery_metadata(source, gallery_id), gallery_id)
        except ValueError:
            return self._preview_metadata(gallery_id)

    def _fetch_cdn_image(self, remote_path: str, page_number: int) -> bytes:
        return self._fetch_cdn_asset(remote_path, page_number, subdomain="i", max_bytes=100 * 1024 * 1024)

    def _fetch_cdn_thumbnail(self, remote_path: str, page_number: int) -> bytes:
        return self._fetch_cdn_asset(remote_path, page_number, subdomain="t", max_bytes=20 * 1024 * 1024)

    def _fetch_cdn_asset(self, remote_path: str, page_number: int, *, subdomain: str, max_bytes: int) -> bytes:
        configured = self.env.get("NH_MEDIA_SERVER_LIST", "1 2 3 4 5 6 7 8 9").split()
        servers = [item for item in configured if item.isdigit() and 1 <= int(item) <= 9]
        if not servers:
            servers = ["1", "2", "3", "4"]
        offset = (page_number - 1) % len(servers)
        servers = servers[offset:] + servers[:offset]
        headers = self._upstream_headers(include_cookie=False)
        error = "no image CDN response"
        safe_path = quote(remote_path.lstrip("/"), safe="/._-")
        deadline = time.monotonic() + 30
        for server in servers:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                response = self.upstream.get(f"https://{subdomain}{server}.nhentai.net/{safe_path}", headers,
                                             kind=subdomain, max_bytes=max_bytes, retries=0, budget=remaining)
                if response.status == 200 and response.content_type.lower().startswith("image/"):
                    return response.data
                error = f"invalid image CDN response (HTTP {response.status})"
            except (OSError, RuntimeError, ValueError) as exc:
                error = str(exc)
            time.sleep(min(.1, max(0, deadline - time.monotonic())))
        raise RuntimeError(f"all preview image servers failed: {error}")

    def _archive_cover_html(self, gallery_id: str) -> str:
        return cover_html(self.manager.archive_path(gallery_id))


def make_handler(
    manager: DownloadManager,
    allowed_networks: tuple[ipaddress._BaseNetwork, ...],
    trusted_proxies: tuple[ipaddress._BaseNetwork, ...] = (),
) -> type[BaseHTTPRequestHandler]:
    class NhRequestHandler(BaseHTTPRequestHandler):
        server_version = "NhDownloaderHTTP/1.0"

        def do_OPTIONS(self) -> None:
            if not self._is_allowed() or not self._origin_allowed():
                self._send_json({"error": "forbidden"}, status=HTTPStatus.FORBIDDEN)
                return
            self._send_json({"ok": True})

        def do_GET(self) -> None:
            if not self._is_allowed() or not self._origin_allowed():
                self._send_json({"error": "forbidden"}, status=HTTPStatus.FORBIDDEN)
                return

            path = urlparse(self.path).path
            if path == "/health":
                self._send_json({"ok": True})
                return
            if path == "/api/queue":
                self._send_json(manager.queue_snapshot())
                return
            if path.startswith("/api/jobs/"):
                job_id = path.removeprefix("/api/jobs/")
                job = manager.get_job(job_id)
                if job is None:
                    self._send_json({"error": "job not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_json(job.to_dict())
                return
            if path.startswith("/api/galleries/"):
                gallery_id = path.removeprefix("/api/galleries/")
                if not is_valid_gallery_id(gallery_id):
                    self._send_json({"error": "id must be a string of digits"}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(manager.gallery_status(gallery_id))
                return
            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if not self._is_allowed() or not self._origin_allowed():
                self._send_json({"error": "forbidden"}, status=HTTPStatus.FORBIDDEN)
                return

            path = urlparse(self.path).path
            if path not in {"/api/download", "/api/galleries/status"}:
                self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                return

            try:
                payload = self._read_json()
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/galleries/status":
                gallery_ids = payload.get("ids")
                if not isinstance(gallery_ids, list) or len(gallery_ids) > 100 or not all(is_valid_gallery_id(item) for item in gallery_ids):
                    self._send_json({"error": "ids must be a list of at most 100 digit strings"}, status=HTTPStatus.BAD_REQUEST)
                    return
                unique_ids = list(dict.fromkeys(gallery_ids))
                self._send_json({"galleries": manager.galleries_status(unique_ids)})
                return

            gallery_id = payload.get("id")
            if not is_valid_gallery_id(gallery_id):
                self._send_json({"error": "id must be a string of digits"}, status=HTTPStatus.BAD_REQUEST)
                return

            try:
                job, created = manager.submit(gallery_id)
            except queue.Full:
                self._send_json({"error": "download queue is full"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                return
            status = HTTPStatus.ACCEPTED if created else HTTPStatus.OK
            self._send_json(job.to_dict(), status=status)

        def do_DELETE(self) -> None:
            if not self._is_allowed() or not self._origin_allowed():
                self._send_json({"error": "forbidden"}, status=HTTPStatus.FORBIDDEN)
                return

            path = urlparse(self.path).path
            if not path.startswith("/api/galleries/"):
                self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                return

            gallery_id = path.removeprefix("/api/galleries/")
            if not is_valid_gallery_id(gallery_id):
                self._send_json({"error": "id must be a string of digits"}, status=HTTPStatus.BAD_REQUEST)
                return

            result = manager.delete_gallery(gallery_id)
            if result.get("blocked"):
                self._send_json(result, status=HTTPStatus.CONFLICT)
                return
            self._send_json(result)

        def _read_json(self) -> dict[str, object]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise ValueError("invalid Content-Length") from exc
            if length <= 0:
                raise ValueError("empty request body")
            if length > MAX_JSON_BODY_BYTES:
                raise ValueError("request body is too large")
            body = self.rfile.read(length)
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("invalid JSON body") from exc
            if not isinstance(payload, dict):
                raise ValueError("JSON body must be an object")
            return payload

        def _is_allowed(self) -> bool:
            return is_ip_allowed(self._client_ip(), allowed_networks)

        def _client_ip(self) -> str:
            return resolve_client_ip(
                self.client_address[0], self.headers.get("X-Forwarded-For"), trusted_proxies
            )

        def _origin_allowed(self) -> bool:
            origin = self.headers.get("Origin")
            return origin is None or origin.startswith("moz-extension://")

        def _send_json(self, payload: dict[str, object], status: HTTPStatus = HTTPStatus.OK) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            origin = self.headers.get("Origin")
            if origin and self._origin_allowed():
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, fmt: str, *args: object) -> None:
            print(f"{self._client_ip()} - {fmt % args}")

    return NhRequestHandler


def make_library_handler(
    library: LocalLibrary,
    allowed_networks: tuple[ipaddress._BaseNetwork, ...],
    trusted_proxies: tuple[ipaddress._BaseNetwork, ...] = (),
    base_path: str = "",
    *,
    frontend_dist: Path = FRONTEND_DIST,
    brand_logo: Path = BRAND_LOGO_PATH,
) -> type[BaseHTTPRequestHandler]:
    base_path = normalize_base_path(base_path)
    catalog = CatalogAPI(library)
    state = library.state
    management = {
        "/reading": (state.history, state.clear_history),
        "/collections": (state.collections, state.update_collection),
        "/storage": (lambda _params: state.storage(), state.configure),
        "/maintenance": (state.maintenance.list, state.maintenance.start),
        "/saved-searches": (state.saved_searches, state.update_searches),
        "/queue/control": (None, lambda payload: library.manager.control(payload.get("job"), payload.get("action"))),
    }

    class NhLibraryRequestHandler(BaseHTTPRequestHandler):
        server_version = "NhLocalLibraryHTTP/1.0"

        def do_OPTIONS(self) -> None:
            if not self._is_allowed():
                self._send_text("forbidden", status=HTTPStatus.FORBIDDEN)
                return
            self._send_text("ok")

        def do_GET(self) -> None:
            if not self._is_allowed():
                self._send_text("forbidden", status=HTTPStatus.FORBIDDEN)
                return

            parsed = urlparse(self.path)
            path = self._route_path(parsed.path)
            if path is None:
                self._send_text("not found", status=HTTPStatus.NOT_FOUND)
                return
            query = f"?{parsed.query}" if parsed.query else ""

            if LOCAL_GALLERY_PAGE_RE.fullmatch(path) or LOCAL_GALLERY_READER_RE.fullmatch(path):
                self._send_redirect(path.removeprefix("/downloads").rstrip("/") + "/" + query, no_store=True)
                return

            if path in {"/logo.png", "/logo.svg", "/favicon.png", "/favicon.ico"}:
                self._send_file(brand_logo if brand_logo.is_file() else DEFAULT_LOGO_PATH,
                                cache_control="public, max-age=3600")
                return
            if path.startswith(APP_ASSET_PREFIX):
                filename = path.removeprefix(APP_ASSET_PREFIX)
                asset = frontend_dist / "assets" / filename
                if not re.fullmatch(r"[a-zA-Z0-9_.-]+\.(?:js|css|woff2)", filename) or not asset.is_file():
                    self._send_text("not found", status=HTTPStatus.NOT_FOUND)
                    return
                self._send_file(asset, cache_control="public, max-age=31536000, immutable")
                return
            if path == f"{LOCAL_API_PREFIX}/catalog" or path.startswith(f"{LOCAL_API_PREFIX}/catalog/"):
                self._send_catalog(path.removeprefix(f"{LOCAL_API_PREFIX}/catalog"), parse_qs(parsed.query))
                return
            if self._management(path, query=parsed.query):
                return
            app_path = path.rstrip("/")
            if (
                app_path in {"", "/downloads", "/downloads/random", "/downloads/search", "/search", "/queue", "/settings", "/collections", "/reading"}
                or app_path.removeprefix("/").removeprefix("downloads/") in DIRECTORIES
                or GALLERY_PAGE_RE.fullmatch(path)
                or GALLERY_READER_RE.fullmatch(path)
                or TAXONOMY.fullmatch(path.removeprefix("/downloads") if path.startswith("/downloads/") else path)
            ):
                try:
                    shell = (frontend_dist / "index.html").read_text(encoding="utf-8")
                except FileNotFoundError:
                    self._send_text("Frontend build is missing. Build frontend/dist or start the Vite development server.",
                                    status=HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                shell = shell.replace("__NH_BASE_PATH__", html.escape(base_path, quote=True))
                shell = shell.replace('"./assets/', f'"{base_path}{APP_ASSET_PREFIX}')
                self._send_bytes(shell.encode("utf-8"), "text/html; charset=utf-8",
                                 extra_headers={"Cache-Control": "no-cache"})
                return
            if path == f"{LOCAL_API_PREFIX}/events":
                if not self._same_origin():
                    self._send_json({"error": "same-origin request required"}, status=HTTPStatus.FORBIDDEN)
                    return
                self._send_events()
                return
            if path == f"{LOCAL_API_PREFIX}/queue":
                self._send_json({**library.manager.queue_snapshot(self._log_limit(parsed.query)),
                                 "catalogVersion": library.events.catalog_version()})
                return
            if path.startswith(f"{LOCAL_API_PREFIX}/jobs/"):
                job_id = path.removeprefix(f"{LOCAL_API_PREFIX}/jobs/")
                job = library.manager.get_job(job_id)
                if job is None:
                    self._send_json({"error": "job not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_json(job.to_dict(self._log_limit(parsed.query)))
                return
            if path.startswith(f"{LOCAL_API_PREFIX}/galleries/"):
                gallery_id = path.removeprefix(f"{LOCAL_API_PREFIX}/galleries/")
                if not is_valid_gallery_id(gallery_id):
                    self._send_json({"error": "id must be a string of digits"}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(library.manager.gallery_status(gallery_id))
                return
            if path.startswith("/api/v2/"):
                try:
                    self._send_proxy(library.public_api_response(f"{path}{query}"))
                except PermissionError as exc:
                    self._send_text(str(exc), status=HTTPStatus.FORBIDDEN)
                except Exception as exc:  # noqa: BLE001 - surface read-only proxy failures.
                    self._send_text(f"upstream API fetch failed: {exc}", status=HTTPStatus.BAD_GATEWAY)
                return

            for rule, resolve, max_age in (
                (CATALOG_THUMB_RE, library.catalog_thumbnail_path, 3600),
                (MEDIA_RE, library.media_path, 3600),
                (LOCAL_THUMB_RE, library.local_thumbnail_path, 86400),
                (PREVIEW_MEDIA_RE, library.preview_media_path, 3600),
                (PREVIEW_THUMB_RE, library.preview_thumbnail_path, 86400),
            ):
                match = rule.fullmatch(path)
                if match is None:
                    continue
                try:
                    image = resolve(*(unquote(part) for part in match.groups()))
                except (OSError, *ZIP_ERRORS):
                    self._send_text("image is unavailable", status=HTTPStatus.BAD_GATEWAY)
                    return
                if image is None:
                    self._send_text("not found", status=HTTPStatus.NOT_FOUND)
                    return
                self._send_file(image, cache_control=f"private, max-age={max_age}")
                return

            if path.startswith(("/api/", "/_nh-local/", "/media/", "/local-thumbnail/", "/catalog-thumbnail/",
                                "/preview-media/", "/preview-thumbnail/")):
                self._send_text("not found", status=HTTPStatus.NOT_FOUND)
                return

            try:
                self._send_proxy(library.proxy_response(f"{path}{query}"))
            except LocalRedirect as redirect:
                self._send_redirect(redirect.location, no_store=redirect.no_store)
            except PermissionError as exc:
                self._send_text(str(exc), status=HTTPStatus.NOT_FOUND)
            except Exception as exc:  # noqa: BLE001 - surface proxy failures to the browser.
                self._send_text(f"upstream fetch failed: {exc}", status=HTTPStatus.BAD_GATEWAY)

        def do_POST(self) -> None:
            if not self._is_allowed():
                self._send_json({"error": "forbidden"}, status=HTTPStatus.FORBIDDEN)
                return
            path = self._route_path(urlparse(self.path).path)
            if path is None:
                self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                return
            if self._management(path, mutation=True):
                return
            auth_update = path == f"{LOCAL_API_PREFIX}/settings/upstream"
            if path not in {
                f"{LOCAL_API_PREFIX}/settings/upstream",
                f"{LOCAL_API_PREFIX}/download",
                f"{LOCAL_API_PREFIX}/galleries/status",
                f"{LOCAL_API_PREFIX}/taxonomies/counts",
                f"{LOCAL_API_PREFIX}/batch/download",
                f"{LOCAL_API_PREFIX}/batch/delete",
            }:
                self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                return
            if (auth_update or path.startswith(f"{LOCAL_API_PREFIX}/batch/")) and (
                self.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}
                or self.headers.get_content_type() != "application/json"
                or (auth_update and not self.headers.get("Origin"))
                or (self.headers.get("Origin") and
                    self.headers["Origin"] not in {f'{scheme}://{self.headers.get("Host")}' for scheme in ("http", "https")})
            ):
                self._send_json({"error": "same-origin JSON required"}, status=HTTPStatus.FORBIDDEN)
                return
            try:
                payload = self._read_json()
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return
            if auth_update:
                try:
                    library.update_upstream_auth(payload)
                except UpstreamHeaderError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"ok": True})
                return
            if path.startswith(f"{LOCAL_API_PREFIX}/batch/"):
                ids = payload.get("ids")
                if not isinstance(ids, list) or len(ids) > 100 or not all(
                    is_valid_gallery_id(item) and len(item) <= 18 for item in ids
                ):
                    self._send_json({"error": "ids must be a list of at most 100 gallery IDs"}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(library.manager.batch(path.rsplit("/", 1)[-1], ids))
                return
            if path.endswith("/galleries/status"):
                gallery_ids = payload.get("ids")
                if not isinstance(gallery_ids, list) or len(gallery_ids) > 100 or not all(is_valid_gallery_id(item) for item in gallery_ids):
                    self._send_json({"error": "ids must be a list of at most 100 digit strings"}, status=HTTPStatus.BAD_REQUEST)
                    return
                unique_ids = list(dict.fromkeys(gallery_ids))
                self._send_json({"galleries": library.manager.galleries_status(unique_ids)})
                return
            if path.endswith("/taxonomies/counts"):
                taxonomies = payload.get("taxonomies")
                if (
                    not isinstance(taxonomies, list)
                    or len(taxonomies) > 100
                    or not all(
                        isinstance(item, dict)
                        and item.get("type") in GALLERY_TYPES
                        and isinstance(item.get("slug"), str)
                        and 0 < len(item["slug"]) <= 200
                        for item in taxonomies
                    )
                ):
                    self._send_json(
                        {"error": "taxonomies must contain at most 100 valid type/slug objects"},
                        status=HTTPStatus.BAD_REQUEST,
                    )
                    return
                values = [(str(item["type"]), str(item["slug"])) for item in taxonomies]
                self._send_json({"counts": library.database.taxonomy_counts(values)})
                return
            gallery_id = payload.get("id")
            if not is_valid_gallery_id(gallery_id):
                self._send_json({"error": "id must be a string of digits"}, status=HTTPStatus.BAD_REQUEST)
                return
            try:
                job, created = library.manager.submit(gallery_id)
            except queue.Full:
                self._send_json({"error": "download queue is full"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                return
            self._send_json(job.to_dict(), status=HTTPStatus.ACCEPTED if created else HTTPStatus.OK)

        def do_DELETE(self) -> None:
            if not self._is_allowed():
                self._send_json({"error": "forbidden"}, status=HTTPStatus.FORBIDDEN)
                return
            path = self._route_path(urlparse(self.path).path)
            if path is None:
                self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                return
            prefix = f"{LOCAL_API_PREFIX}/galleries/"
            if not path.startswith(prefix):
                self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                return
            gallery_id = path.removeprefix(prefix)
            if not is_valid_gallery_id(gallery_id):
                self._send_json({"error": "id must be a string of digits"}, status=HTTPStatus.BAD_REQUEST)
                return
            result = library.manager.delete_gallery(gallery_id)
            self._send_json(result, status=HTTPStatus.CONFLICT if result.get("blocked") else HTTPStatus.OK)

        def _same_origin(self):
            origin = self.headers.get("Origin")
            host = self.headers.get("Host")
            return (self.headers.get("Sec-Fetch-Site") not in {"cross-site", "same-site"}
                    and (not origin or origin in (f"http://{host}", f"https://{host}")))

        @staticmethod
        def _log_limit(query):
            limit = parse_qs(query).get("logs", [None])[0]
            return min(80, int(limit)) if limit is not None and re.fullmatch(r"[0-9]{1,3}", limit) else None

        def _send_events(self):
            feed = library.events
            if not feed.clients.acquire(blocking=False):
                self._send_json({"error": "event stream is busy"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                return
            try:
                self.connection.settimeout(5)
                self.close_connection = True
                sequence = feed.cursor()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "private, no-cache, no-transform")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                self.wfile.write(b"retry: 3000\n\n")
                self._event("snapshot", feed, sequence, self._event_snapshot())
                heartbeat = time.monotonic() + 15
                while not feed.closed:
                    sequence, updates = feed.wait(sequence, min(2, max(0, heartbeat - time.monotonic())))
                    # Request bodies are disallowed on this stream. Read readiness
                    # signals a disconnected peer or a pipelined request.
                    if sequence is None or select.select([self.connection], [], [], 0)[0]:
                        break
                    if updates is None:
                        self._event("snapshot", feed, sequence, self._event_snapshot())
                    elif updates:
                        delta = {}
                        topics = {name for name, _gallery in updates}
                        if "queue" in topics:
                            ids = dict.fromkeys(gallery for _name, gallery in updates if gallery)
                            delta["galleries"] = library.manager.galleries_status(ids)
                            delta["queueChanges"] = library.manager.queue_changes(ids)
                        if "maintenance" in topics:
                            delta["maintenance"] = state.maintenance.list({})["items"]
                        if "catalog" in topics:
                            delta["catalogVersion"] = feed.catalog_version()
                        self._event("delta", feed, sequence, delta)
                    if time.monotonic() >= heartbeat:
                        self.wfile.write(b": heartbeat\n\n")
                        heartbeat = time.monotonic() + 15
            except (OSError, sqlite3.Error):
                pass
            finally:
                feed.clients.release()

        def _event_snapshot(self):
            snapshot = library.manager.queue_snapshot(0)
            ids = dict.fromkeys(job["id"] for group in ("running", "queued", "recent") for job in snapshot[group])
            return {"queue": snapshot, "galleries": library.manager.galleries_status(ids),
                    "maintenance": state.maintenance.list({})["items"], "catalogVersion": library.events.catalog_version()}

        def _event(self, kind, feed, sequence, values):
            body = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
            self.wfile.write(f"id: {feed.epoch}-{sequence}\nevent: {kind}\ndata: {body}\n\n".encode("utf-8"))

        def _management(self, path: str, *, query="", mutation=False) -> bool:
            if not path.startswith(LOCAL_API_PREFIX + "/"):
                return False
            route = path.removeprefix(LOCAL_API_PREFIX)
            methods = management.get(route)
            reading = re.fullmatch(r"/reading/([0-9]{1,18})", route)
            collection = re.fullmatch(r"/collections/([0-9]{1,18})", route)
            if reading:
                gallery_id = reading[1]
                methods = (lambda _params: state.reading(gallery_id),
                           lambda payload: state.update_reading(gallery_id, payload))
            if collection:
                methods = (lambda params: state.collections(params, int(collection[1])), None)
            if methods is None:
                return False
            operation = methods[mutation]
            if operation is None:
                return False
            if not self._same_origin() or (mutation and self.headers.get_content_type() != "application/json"):
                self._send_json({"error": "same-origin request required"}, status=HTTPStatus.FORBIDDEN)
                return True
            try:
                arguments = self._read_json() if mutation else {name: values[0] for name, values in parse_qs(query).items()}
                self._send_json(operation(arguments))
            except FileNotFoundError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            except (OSError, sqlite3.Error, queue.Full, *ZIP_ERRORS):
                self._send_json({"error": "library operation unavailable"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
            return True

        def _send_catalog(self, path: str, params: dict[str, list[str]]) -> None:
            try:
                match = re.fullmatch(r"/g/([0-9]{1,18})(?:/([0-9]{1,18}|related))?", path)
                if not path:
                    result = catalog.catalog(params)
                elif match and match[2] == "related":
                    result = catalog.related(match[1])
                elif match and match[2]:
                    result = catalog.reader(match[1], match[2], params.get("entry", [""])[0])
                elif match:
                    result = catalog.detail(match[1])
                else:
                    self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                    return
            except UpstreamHeaderError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_GATEWAY)
                return
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return
            except Exception as exc:
                print(f"catalog request failed: {exc}")
                self._send_json({"error": "Catalog data is unavailable. Try again."}, status=HTTPStatus.BAD_GATEWAY)
                return
            self._send_json(result)

        def _is_allowed(self) -> bool:
            return is_ip_allowed(self._client_ip(), allowed_networks)

        @staticmethod
        def _route_path(path: str) -> str | None:
            if not base_path:
                return path
            if path == base_path:
                return "/"
            if path.startswith(f"{base_path}/"):
                return path[len(base_path):]
            return None

        def _client_ip(self) -> str:
            return resolve_client_ip(
                self.client_address[0], self.headers.get("X-Forwarded-For"), trusted_proxies
            )

        def _send_text(self, payload: str, status: HTTPStatus = HTTPStatus.OK) -> None:
            self._send_bytes(payload.encode("utf-8"), "text/plain; charset=utf-8", status=status)

        def _send_file(self, path: Path | ArchiveImage | CachedImage, *, cache_control: str) -> None:
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            sent = False
            try:
                with ExitStack() as stack:
                    if isinstance(path, Path):
                        source = stack.enter_context(path.open("rb"))
                        info = os.fstat(source.fileno())
                        size, modified, stamp = info.st_size, info.st_mtime, revision(info)
                    else:
                        source, size, modified, stamp = stack.enter_context(path.open())
                    tag = '"' + hashlib.sha256(repr(stamp).encode()).hexdigest() + '"'
                    unchanged = self._unchanged(tag, modified)
                    remaining = size
                    chunk = b"" if unchanged else source.read(min(65536, remaining))
                    self.send_response(HTTPStatus.NOT_MODIFIED if unchanged else HTTPStatus.OK)
                    self.send_header("ETag", tag)
                    self.send_header("Cache-Control", cache_control)
                    if modified is not None:
                        self.send_header("Last-Modified", formatdate(modified, usegmt=True))
                    if not unchanged:
                        self.send_header("Content-Type", content_type)
                        self.send_header("Content-Length", str(size))
                    sent = True
                    self.end_headers()
                    while chunk:
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                        chunk = source.read(min(65536, remaining))
                    if not unchanged and remaining:
                        self.close_connection = True
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True
            except (OSError, *ZIP_ERRORS) as exc:
                if sent:
                    self.close_connection = True
                else:
                    status = HTTPStatus.NOT_FOUND if isinstance(exc, FileNotFoundError) else HTTPStatus.BAD_GATEWAY
                    self._send_text("image or asset is unavailable", status=status)

        def _unchanged(self, tag: str, modified: float | None) -> bool:
            match = self.headers.get("If-None-Match")
            if match is not None:
                return any(value.strip().removeprefix("W/") in (tag, "*") for value in match.split(","))
            since = self.headers.get("If-Modified-Since")
            if since and modified is not None:
                try:
                    return int(modified) <= parsedate_to_datetime(since).timestamp()
                except (ValueError, OverflowError, OSError):
                    pass
            return False

        def _send_proxy(self, response: ProxyResponse) -> None:
            extra_headers = {"X-NH-Cache": "stale"} if response.stale else None
            data = response.data
            if base_path and response.content_type.lower().startswith("text/html"):
                data = prefix_html_paths(data.decode("utf-8"), base_path).encode("utf-8")
            self._send_bytes(data, response.content_type, status=response.status, extra_headers=extra_headers)

        def _send_redirect(self, location: str, *, no_store: bool = False) -> None:
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", add_base_path(location, base_path))
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store" if no_store else "private, max-age=900")
            self.end_headers()

        def _read_json(self) -> dict[str, object]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise ValueError("invalid Content-Length") from exc
            if length <= 0:
                raise ValueError("empty request body")
            if length > MAX_JSON_BODY_BYTES:
                raise ValueError("request body is too large")
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("invalid JSON body") from exc
            if not isinstance(payload, dict):
                raise ValueError("JSON body must be an object")
            return payload

        def _send_json(self, payload: dict[str, object], status: HTTPStatus = HTTPStatus.OK) -> None:
            self._send_bytes(json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                             "application/json; charset=utf-8", status=status,
                             extra_headers={"Cache-Control": "no-store"})

        def _send_bytes(
            self,
            data: bytes,
            content_type: str,
            status: int = HTTPStatus.OK,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            if content_type.lower().startswith("text/html"):
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; img-src 'self' data: blob: https://*.nhentai.net; "
                    "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com; "
                    "font-src 'self' https://cdnjs.cloudflare.com; connect-src 'self'; frame-src 'none'; object-src 'none'",
                )
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, fmt: str, *args: object) -> None:
            print(f"{self._client_ip()} - {fmt % args}")

    return NhLibraryRequestHandler


def restore_library_from_database(
    source_path: Path,
    manager: DownloadManager,
    library: LocalLibrary,
    *,
    report_path: Path | None = None,
) -> dict[str, object]:
    """Re-download every still-available gallery described by an old SQLite index."""

    records = LibraryDatabase.restore_records(source_path)
    report_path = report_path or manager.local_cache_root() / "restore-report.json"
    report: dict[str, object] = {
        "source": str(source_path.resolve()),
        "target": str(manager.storage_dir),
        "started_at": time.time(),
        "updated_at": time.time(),
        "total": len(records),
        "downloaded": [],
        "already_present": [],
        "failed": [],
    }

    def write_report() -> None:
        report["updated_at"] = time.time()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        temp = report_path.with_name(f".{report_path.name}.{uuid.uuid4().hex}.tmp")
        temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, report_path)

    write_report()
    for position, record in enumerate(records, 1):
        gallery_id = str(record["id"])
        existed = manager.archive_path(gallery_id).exists()
        print(f"restore [{position}/{len(records)}] gallery {gallery_id}", flush=True)
        job, _created = manager.submit(gallery_id)
        if job.status not in TERMINAL_STATUSES:
            manager.queue.join()
        job = manager.get_job(job.job_id) or job
        if job.status != "succeeded" or not manager.archive_path(gallery_id).exists():
            report["failed"].append(
                {"id": gallery_id, "error": job.error or "download did not produce a CBZ"}
            )
            write_report()
            continue

        target_record = library.database.gallery(gallery_id)
        if target_record is None or target_record.get("metadata_status") != "complete":
            library.database.upsert_gallery(
                manager.archive_path(gallery_id),
                record["metadata"],
                complete=record.get("metadata_status") == "complete",
                source="restore",
            )
        library.database.set_downloaded_at(gallery_id, float(record["downloaded_at"]))
        key = "already_present" if existed else "downloaded"
        report[key].append(gallery_id)
        if position % 25 == 0:
            write_report()

    report["finished_at"] = time.time()
    write_report()
    print(
        f"restore complete: downloaded={len(report['downloaded'])} "
        f"already_present={len(report['already_present'])} failed={len(report['failed'])}; "
        f"report={report_path}",
        flush=True,
    )
    return report


def build_arg_parser(env: dict[str, str] | None = None) -> argparse.ArgumentParser:
    env = env or os.environ
    parser = argparse.ArgumentParser(description="LAN HTTP server for nh-project downloads")
    parser.add_argument("--config", help="YAML configuration file (defaults to ./config.yaml when present)")
    parser.add_argument("--host", default=env.get("NH_SERVER_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(env.get("NH_SERVER_PORT", "8765")))
    parser.add_argument("--library-host", default=env.get("NH_LIBRARY_HOST"))
    parser.add_argument("--library-port", type=int, default=int(env.get("NH_LIBRARY_PORT", "8766")))
    parser.add_argument(
        "--base-path",
        default=env.get("NH_BASE_PATH", ""),
        help="public URL prefix for the library server, for example /nh",
    )
    parser.add_argument("--cookie-file", default=env.get("NH_COOKIE_FILE"), help="legacy cookie.sh file")
    parser.add_argument("--download-script", default=env.get("NH_DOWNLOAD_SCRIPT", str(PROJECT_ROOT / "nh2_requireCfToken.sh")))
    parser.add_argument("--storage-dir", default=env.get("NH_FOLDER_PATH"))
    parser.add_argument("--low-resource-mode", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--download-parallel", type=int)
    parser.add_argument("--index-reconcile-seconds", type=int)
    parser.add_argument("--index-poll-seconds", type=int)
    parser.add_argument("--html-cache-ttl", type=int, help="HTML freshness lifetime in seconds")
    parser.add_argument("--api-cache-ttl", type=int, help="public read-only API freshness lifetime in seconds")
    parser.add_argument("--html-cache-max-age", type=int, help="remove HTML cache entries unused for this many seconds")
    parser.add_argument("--html-cache-max-bytes", type=int, help="maximum combined HTML and metadata cache size")
    parser.add_argument("--extract-cache-max-bytes", type=int, help="maximum extracted image cache size")
    parser.add_argument("--preview-cache-max-age", type=int, help="remove temporary preview files unused for this many seconds")
    parser.add_argument("--preview-cache-max-bytes", type=int, help="maximum temporary preview cache size")
    parser.add_argument("--cache-sweep-interval", type=int, help="background cache cleanup interval in seconds")
    parser.add_argument("--cache-eviction-target-percent", type=int)
    parser.add_argument("--cache-access-flush-interval", type=int)
    parser.add_argument("--cache-eviction-batch-entries", type=int)
    parser.add_argument("--cache-min-free-bytes", type=int)
    parser.add_argument(
        "--reindex-library",
        action="store_true",
        help="reconcile all CBZ metadata with SQLite, repair missing metadata, then exit",
    )
    parser.add_argument(
        "--refresh-gallery",
        metavar="ID",
        help="force an upstream metadata refresh for one downloaded gallery, then exit",
    )
    parser.add_argument(
        "--restore-library-db",
        metavar="PATH",
        help="re-download galleries from an existing library.sqlite3, preserve old download times, then exit",
    )
    parser.add_argument(
        "--restore-report",
        metavar="PATH",
        help="JSON report path for --restore-library-db (defaults inside the target .nh-local directory)",
    )
    parser.add_argument(
        "--allowed-network",
        action="append",
        dest="allowed_networks",
        default=None,
        help="CIDR allowed to use the API. Repeatable.",
    )
    parser.add_argument(
        "--trusted-proxy",
        action="append",
        dest="trusted_proxies",
        default=None,
        help="Reverse-proxy CIDR trusted to supply X-Forwarded-For. Repeatable.",
    )
    return parser


def main() -> None:
    bootstrap = argparse.ArgumentParser(add_help=False)
    bootstrap.add_argument("--config")
    bootstrap_args, _unknown = bootstrap.parse_known_args()
    config_path, config_required = find_config_path(bootstrap_args.config, PROJECT_ROOT)
    try:
        config = load_yaml_config(config_path, required=config_required)
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    env = config_environment(config, config_path)
    env.update(os.environ)
    args = build_arg_parser(env).parse_args()
    if args.cookie_file:
        env = load_cookie_env(Path(args.cookie_file), env)
    elif not env.get("NH_COOKIE") and not env.get("NH_USER_AGENT"):
        legacy_cookie = PROJECT_ROOT / "cookie.sh"
        if legacy_cookie.exists():
            env = load_cookie_env(legacy_cookie, env)
    if args.storage_dir:
        env["NH_FOLDER_PATH"] = args.storage_dir
    if args.low_resource_mode is not None:
        env["NH_LOW_RESOURCE_MODE"] = str(args.low_resource_mode).lower()
    if args.download_parallel is not None:
        if args.download_parallel <= 0:
            raise SystemExit("--download-parallel must be positive")
        env["NH_PARALLEL"] = str(args.download_parallel)
    if env.get("NH_LOW_RESOURCE_MODE", "").lower() in {"1", "true"}:
        env.setdefault("NH_CACHE_EVICTION_BATCH_ENTRIES", "64")
    cache_args = {
        "NH_INDEX_RECONCILE_SECONDS": args.index_reconcile_seconds,
        "NH_INDEX_POLL_SECONDS": args.index_poll_seconds,
        "NH_HTML_CACHE_TTL_SECONDS": args.html_cache_ttl,
        "NH_API_CACHE_TTL_SECONDS": args.api_cache_ttl,
        "NH_HTML_CACHE_MAX_AGE_SECONDS": args.html_cache_max_age,
        "NH_HTML_CACHE_MAX_BYTES": args.html_cache_max_bytes,
        "NH_EXTRACT_CACHE_MAX_BYTES": args.extract_cache_max_bytes,
        "NH_PREVIEW_CACHE_MAX_AGE_SECONDS": args.preview_cache_max_age,
        "NH_PREVIEW_CACHE_MAX_BYTES": args.preview_cache_max_bytes,
        "NH_CACHE_SWEEP_INTERVAL_SECONDS": args.cache_sweep_interval,
        "NH_CACHE_EVICTION_TARGET_PERCENT": args.cache_eviction_target_percent,
        "NH_CACHE_ACCESS_FLUSH_INTERVAL_SECONDS": args.cache_access_flush_interval,
        "NH_CACHE_EVICTION_BATCH_ENTRIES": args.cache_eviction_batch_entries,
        "NH_CACHE_MIN_FREE_BYTES": args.cache_min_free_bytes,
    }
    for name, value in cache_args.items():
        if value is not None:
            env[name] = str(value)

    maintenance_mode = args.reindex_library or args.refresh_gallery is not None or args.restore_library_db is not None
    restore_mode = args.restore_library_db is not None
    manager = DownloadManager(
        project_root=PROJECT_ROOT,
        script_path=Path(args.download_script),
        storage_dir=expand_path(env.get("NH_FOLDER_PATH", str(Path.home() / "nh"))),
        env=env,
        persistent=not maintenance_mode,
        autostart=False,
    )
    configured_networks = [
        item.strip() for item in env.get("NH_ALLOWED_NETWORKS", "").split(",") if item.strip()
    ]
    networks = parse_networks(args.allowed_networks or configured_networks or DEFAULT_ALLOWED_NETWORKS)
    configured_proxies = [
        item.strip() for item in env.get("NH_TRUSTED_PROXIES", "").split(",") if item.strip()
    ]
    trusted_proxies = parse_networks(args.trusted_proxies or configured_proxies)
    library = LocalLibrary(
        manager, env=env, cache_autostart=not maintenance_mode, index_autostart=not maintenance_mode
    )
    if restore_mode or not maintenance_mode:
        manager.start()
    if maintenance_mode:
        if args.restore_library_db is not None:
            restore_library_from_database(
                expand_path(args.restore_library_db),
                manager,
                library,
                report_path=expand_path(args.restore_report) if args.restore_report else None,
            )
        if args.reindex_library:
            library.indexer.index_now(repair_remote=True)
            print(f"library index rebuilt at {library.database.path}")
        if args.refresh_gallery is not None:
            gallery_id = args.refresh_gallery
            if not is_valid_gallery_id(gallery_id):
                raise SystemExit("--refresh-gallery ID must contain digits only")
            archive = manager.archive_path(gallery_id)
            if not archive.exists():
                raise SystemExit(f"downloaded archive not found: {archive}")
            metadata = library._fetch_index_metadata(gallery_id)
            library.database.index_archive(archive, metadata=metadata, source_name="upstream")
            print(f"refreshed metadata for {gallery_id}")
        return
    handler = make_handler(manager, networks, trusted_proxies)
    try:
        base_path = normalize_base_path(args.base_path)
    except ValueError as exc:
        raise SystemExit(f"invalid --base-path: {exc}") from exc
    library_handler = make_library_handler(library, networks, trusted_proxies, base_path)

    httpd = ThreadingHTTPServer((args.host, args.port), handler)
    library_host = args.library_host or args.host
    library_httpd = ThreadingHTTPServer((library_host, args.library_port), library_handler)
    library_thread = threading.Thread(target=library_httpd.serve_forever, name="nh-local-library-server", daemon=True)
    library_thread.start()
    print(f"nh downloader server listening on http://{args.host}:{args.port}")
    print(f"nh local library server listening on http://{library_host}:{args.library_port}{base_path or '/'}")
    print("allowed networks:", ", ".join(str(network) for network in networks))
    print("trusted proxies:", ", ".join(str(network) for network in trusted_proxies) or "none")
    def shutdown(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, shutdown)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        library.events.close()
        library_httpd.shutdown()
        manager.close()
        library.state.maintenance.stop.set()
        library.indexer.close()
        library.upstream.close()
        library.cache.close()
        library_httpd.server_close()


if __name__ == "__main__":
    main()
