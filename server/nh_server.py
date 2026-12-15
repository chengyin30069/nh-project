#!/usr/bin/env python3
"""LAN-only HTTP API for queueing nh-project downloads."""

from __future__ import annotations

import argparse
import hashlib
import html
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
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, quote, unquote, urlparse
from urllib.error import HTTPError
from urllib.request import Request, urlopen

try:
    from server.library_db import GALLERY_TYPES, LibraryDatabase, LibraryIndexer, parse_gallery_metadata
    from server.catalog_api import CatalogAPI, DIRECTORIES, TAXONOMY
    from server.config import config_environment, find_config_path, load_yaml_config
except ModuleNotFoundError:  # Direct execution: python3 server/nh_server.py
    from library_db import GALLERY_TYPES, LibraryDatabase, LibraryIndexer, parse_gallery_metadata
    from catalog_api import CatalogAPI, DIRECTORIES, TAXONOMY
    from config import config_environment, find_config_path, load_yaml_config


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
APP_ASSET_PREFIX = "/_nh-local/app/assets/"
BRAND_LOGO_PATH = PROJECT_ROOT / "logo.png"
DEFAULT_LOGO_PATH = PROJECT_ROOT / "server" / "static" / "nhentai-logo.svg"
DEFAULT_ALLOWED_NETWORKS = (
    "192.168.50.0/24",
    "127.0.0.1/32",
    "::1/128",
    "172.17.0.0/16",
    "100.64.0.0/10",
)
TERMINAL_STATUSES = {"succeeded", "failed"}
GALLERY_ID_RE = re.compile(r"^[0-9]+$")
GALLERY_PAGE_RE = re.compile(r"^/g/([0-9]+)/?$")
GALLERY_READER_RE = re.compile(r"^/g/([0-9]+)/([0-9]+)/?$")
LOCAL_GALLERY_PAGE_RE = re.compile(r"^/downloads/g/([0-9]+)/?$")
LOCAL_GALLERY_READER_RE = re.compile(r"^/downloads/g/([0-9]+)/([0-9]+)/?$")
MEDIA_RE = re.compile(r"^/media/([0-9]+)/([^/]+)$")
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
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
ROOT_URL_ATTRIBUTE_RE = re.compile(
    r'(?P<prefix>\s(?:href|src|action|poster|data-upstream-href|data-local-href|data-nh-fallback-src)\s*=\s*["\'])(?P<url>/(?!/)[^"\']*)(?P<suffix>["\'])',
    re.IGNORECASE,
)
ABS_NHENTAI_HREF_RE = re.compile(
    r'(?P<prefix>\s(?:href|action)=["\'])https://nhentai\.net(?P<url>/[^"\']*)(?P<suffix>["\'])',
    re.IGNORECASE,
)
IMAGE_INDEX_FILENAME = ".images.json"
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

    def to_dict(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "id": self.gallery_id,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "return_code": self.return_code,
            "error": self.error,
            "logs": list(self.logs),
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
        autostart: bool = True,
    ) -> None:
        self.project_root = project_root
        self.script_path = script_path or project_root / "nh2_requireCfToken.sh"
        self.env = dict(env or os.environ)
        self.upstream_auth: dict[str, str] = {}
        self.env.setdefault("NH_FOLDER_PATH", str(Path.home() / "nh"))
        self.env.setdefault("NH_MAX_RETRY", "20")
        self.env.setdefault("NH_MEDIA_SERVER_LIST", "1 2 3 4 5 6 7 8 9")
        self.env.setdefault("NH_PARALLEL", "100")
        self.storage_dir = storage_dir or expand_path(self.env["NH_FOLDER_PATH"])
        self.downloader_command = downloader_command

        self.jobs: dict[str, Job] = {}
        self.active_by_gallery_id: dict[str, str] = {}
        self.gallery_locks: dict[str, threading.RLock] = {}
        self.queued_job_ids: deque[str] = deque()
        self.recent_job_ids: deque[str] = deque(maxlen=30)
        self.lock = threading.RLock()
        self.queue: queue.Queue[Job] = queue.Queue()
        self.worker: threading.Thread | None = None
        self.archive_ready_callback = None
        self.gallery_deleted_callback = None
        if autostart:
            self.start()

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        self.worker = threading.Thread(target=self._worker_loop, name="nh-download-worker", daemon=True)
        self.worker.start()

    def submit(self, gallery_id: str) -> tuple[Job, bool]:
        if not is_valid_gallery_id(gallery_id):
            raise ValueError("gallery id must contain digits only")

        with self.gallery_lock(gallery_id), self.lock:
            existing_id = self.active_by_gallery_id.get(gallery_id)
            if existing_id:
                existing = self.jobs[existing_id]
                if existing.status not in TERMINAL_STATUSES:
                    return existing, False

            job = Job(job_id=uuid.uuid4().hex, gallery_id=gallery_id)
            archive_path = self.archive_path(gallery_id)
            if archive_path.exists():
                job.status = "succeeded"
                job.finished_at = time.time()
                job.logs.append(f"{archive_path.name} already exists")
                if self.archive_ready_callback is not None:
                    try:
                        self.archive_ready_callback(archive_path)
                    except Exception as exc:
                        job.logs.append(f"Metadata pending: {exc}")
                self.jobs[job.job_id] = job
                self.active_by_gallery_id[gallery_id] = job.job_id
                self.recent_job_ids.appendleft(job.job_id)
                return job, True

            self.jobs[job.job_id] = job
            self.active_by_gallery_id[gallery_id] = job.job_id
            self.queued_job_ids.append(job.job_id)
            self.queue.put(job)
            return job, True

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

    def queue_snapshot(self) -> dict[str, object]:
        with self.lock:
            running = [job.to_dict() for job in self.jobs.values() if job.status == "running"]
            queued = [
                self.jobs[job_id].to_dict()
                for job_id in self.queued_job_ids
                if job_id in self.jobs and self.jobs[job_id].status == "queued"
            ]
            recent = [
                self.jobs[job_id].to_dict()
                for job_id in self.recent_job_ids
                if job_id in self.jobs and self.jobs[job_id].status in TERMINAL_STATUSES
            ]
            return {
                "running": running,
                "queued": queued,
                "recent": recent,
                "counts": {
                    "running": len(running),
                    "queued": len(queued),
                    "recent": len(recent),
                },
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
            self.local_html_dir(gallery_id),
            self.local_metadata_path(gallery_id),
            self.local_extract_dir(gallery_id),
            self.local_preview_dir(gallery_id),
            self.archive_path(gallery_id),
        ):
            if path.is_dir():
                shutil.rmtree(path)
                deleted_paths.append(str(path))
            elif path.exists():
                path.unlink()
                deleted_paths.append(str(path))
        if self.gallery_deleted_callback is not None:
            self.gallery_deleted_callback(gallery_id)

        with self.lock:
            if self.active_by_gallery_id.get(gallery_id) == job_id:
                self.active_by_gallery_id.pop(gallery_id, None)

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
                self._mark_dequeued(job)
                self._run_job(job)
            finally:
                self.queue.task_done()

    def _mark_dequeued(self, job: Job) -> None:
        with self.lock:
            try:
                self.queued_job_ids.remove(job.job_id)
            except ValueError:
                pass

    def _append_log(self, job: Job, message: str) -> None:
        line = message.rstrip()
        if not line:
            return
        with self.lock:
            job.logs.append(line)

    def _set_status(self, job: Job, status: str, *, error: str | None = None) -> None:
        with self.lock:
            job.status = status
            if status == "running":
                job.started_at = time.time()
            if status in TERMINAL_STATUSES:
                job.finished_at = time.time()
                if job.job_id in self.recent_job_ids:
                    self.recent_job_ids.remove(job.job_id)
                self.recent_job_ids.appendleft(job.job_id)
            if error:
                job.error = error

    def _run_job(self, job: Job) -> None:
        self._set_status(job, "running")
        archive = self.archive_path(job.gallery_id)
        if archive.exists():
            self._append_log(job, f"{archive.name} already exists")
            self._set_status(job, "succeeded")
            return

        try:
            self.storage_dir.mkdir(parents=True, exist_ok=True)
            return_code = self._run_downloader(job)
            with self.lock:
                job.return_code = return_code
            if return_code != 0:
                raise RuntimeError(f"downloader exited with code {return_code}")
            self._package_cbz(job)
        except Exception as exc:  # noqa: BLE001 - keep job failures visible to clients.
            self._append_log(job, f"ERROR: {exc}")
            self._set_status(job, "failed", error=str(exc))
            return

        self._set_status(job, "succeeded")

    def _run_downloader(self, job: Job) -> int:
        if self.downloader_command is None:
            command = [str(self.script_path), job.gallery_id]
        else:
            command = [*self.downloader_command, job.gallery_id]

        self._append_log(job, f"Starting download for {job.gallery_id}")
        with subprocess.Popen(
            command,
            cwd=self.project_root,
            env={**self.env, **self.upstream_auth},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        ) as process:
            assert process.stdout is not None
            for line in process.stdout:
                self._append_log(job, line)
            return process.wait()

    def _package_cbz(self, job: Job) -> None:
        folder = self.folder_path(job.gallery_id)
        archive = self.archive_path(job.gallery_id)
        if archive.exists():
            self._append_log(job, f"{archive.name} already exists")
            return
        if not folder.is_dir():
            raise FileNotFoundError(f"download folder not found: {folder}")

        temp_archive = archive.with_name(f".{archive.name}.{job.job_id}.tmp")
        self._append_log(job, f"Packaging {archive.name}")
        try:
            with zipfile.ZipFile(temp_archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for path in sorted(folder.rglob("*")):
                    if path.is_file():
                        zf.write(path, path.relative_to(folder))
            os.replace(temp_archive, archive)
            shutil.rmtree(folder)
            self._append_log(job, f"Created {archive}")
            if self.archive_ready_callback is not None:
                try:
                    self.archive_ready_callback(archive)
                except Exception as exc:  # Metadata repair is independent from the completed download.
                    self._append_log(job, f"Metadata pending: {exc}")
        except Exception:
            temp_archive.unlink(missing_ok=True)
            raise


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


class LocalCache:
    """Bounded HTML and extracted-image cache rooted inside the library."""

    def __init__(self, manager: DownloadManager, settings: CacheSettings, *, autostart: bool = True) -> None:
        self.manager = manager
        self.settings = settings
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        if autostart:
            self.worker = threading.Thread(target=self._sweep_loop, name="nh-cache-sweeper", daemon=True)
            self.worker.start()

    def proxy_path(self, path_with_query: str) -> Path:
        digest = hashlib.sha256(path_with_query.encode("utf-8")).hexdigest()
        return self.manager.local_cache_root() / "proxy" / f"{digest}.html"

    def api_path(self, path_with_query: str) -> Path:
        digest = hashlib.sha256(path_with_query.encode("utf-8")).hexdigest()
        return self.manager.local_cache_root() / "proxy" / f"api-{digest}.json"

    def read_bytes(self, path: Path, ttl_seconds: int) -> tuple[bytes, bool] | None:
        try:
            stat = path.stat()
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        now = time.time()
        try:
            os.utime(path, (now, stat.st_mtime))
        except FileNotFoundError:
            pass
        return data, now - stat.st_mtime <= ttl_seconds

    def read_html(self, path: Path) -> tuple[str, bool] | None:
        try:
            stat = path.stat()
            source = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return None
        now = time.time()
        try:
            os.utime(path, (now, stat.st_mtime))
        except FileNotFoundError:
            pass
        return source, now - stat.st_mtime <= self.settings.html_ttl_seconds

    def write_html(self, path: Path, source: str) -> None:
        self.write_bytes(path, source.encode("utf-8"))

    def write_bytes(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temp.write_bytes(data)
        os.replace(temp, path)
        self.cleanup()

    def touch_extract(self, extract_dir: Path) -> None:
        marker = extract_dir / ".complete"
        if marker.exists():
            try:
                marker.touch()
            except FileNotFoundError:
                pass

    def cleanup(self, *, protect_extract: str | None = None) -> None:
        if not self.lock.acquire(blocking=False):
            return
        try:
            self._cleanup_html()
            self._cleanup_extract(protect_extract=protect_extract)
            self._cleanup_preview()
        finally:
            self.lock.release()

    def _cleanup_html(self) -> None:
        root = self.manager.local_cache_root()
        files: list[tuple[float, int, Path]] = []
        now = time.time()
        for name in ("html", "metadata", "proxy"):
            directory = root / name
            if not directory.exists():
                continue
            for path in directory.rglob("*"):
                if not path.is_file() or path.name.startswith("."):
                    continue
                try:
                    stat = path.stat()
                except FileNotFoundError:
                    continue
                last_used = max(stat.st_atime, stat.st_mtime)
                if now - last_used > self.settings.html_max_age_seconds:
                    path.unlink(missing_ok=True)
                    continue
                files.append((last_used, stat.st_size, path))
        total = sum(item[1] for item in files)
        for _last_used, size, path in sorted(files):
            if total <= self.settings.html_max_bytes:
                break
            try:
                path.unlink()
                total -= size
            except FileNotFoundError:
                pass

    def _cleanup_extract(self, *, protect_extract: str | None = None) -> None:
        root = self.manager.local_cache_root() / "extract"
        if not root.exists():
            return
        entries: list[tuple[float, int, Path]] = []
        for directory in root.iterdir():
            if not directory.is_dir() or directory.name.startswith("."):
                continue
            marker = directory / ".complete"
            try:
                last_used = marker.stat().st_mtime
            except FileNotFoundError:
                last_used = directory.stat().st_mtime
            size = sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())
            entries.append((last_used, size, directory))
        total = sum(item[1] for item in entries)
        for _last_used, size, directory in sorted(entries):
            if total <= self.settings.extract_max_bytes:
                break
            gallery_id = directory.name
            if gallery_id == protect_extract:
                continue
            lock = self.manager.gallery_lock(gallery_id)
            if not lock.acquire(blocking=False):
                continue
            try:
                if directory.exists():
                    shutil.rmtree(directory)
                    total -= size
            finally:
                lock.release()

    def _cleanup_preview(self) -> None:
        root = self.manager.local_cache_root() / "preview"
        if not root.exists():
            return
        now = time.time()
        files: list[tuple[float, int, Path]] = []
        for path in root.rglob("*"):
            if not path.is_file() or path.name.startswith("."):
                continue
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            last_used = max(stat.st_atime, stat.st_mtime)
            if now - last_used > self.settings.preview_max_age_seconds:
                path.unlink(missing_ok=True)
                continue
            files.append((last_used, stat.st_size, path))
        total = sum(item[1] for item in files)
        for _last_used, size, path in sorted(files):
            if total <= self.settings.preview_max_bytes:
                break
            try:
                path.unlink()
                total -= size
            except FileNotFoundError:
                pass
        for directory in sorted((path for path in root.rglob("*") if path.is_dir()), reverse=True):
            try:
                directory.rmdir()
            except OSError:
                pass

    def _sweep_loop(self) -> None:
        while not self.stop_event.wait(self.settings.sweep_interval_seconds):
            self.cleanup()


@dataclass(frozen=True)
class UpstreamResponse:
    data: bytes
    content_type: str
    charset: str
    status: int
    final_path: str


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
        self._image_indexes: dict[str, tuple[int, tuple[Path, ...]]] = {}
        self._image_index_lock = threading.Lock()
        self._last_random_ids: tuple[str, ...] = ()
        self._random_lock = threading.Lock()
        self.database = LibraryDatabase(manager.storage_dir)
        self.indexer = LibraryIndexer(
            self.database,
            self._fetch_index_metadata,
            autostart=cache_autostart if index_autostart is None else index_autostart,
        )
        self.manager.archive_ready_callback = self._archive_ready
        self.manager.gallery_deleted_callback = self.database.delete_gallery

    def _archive_ready(self, archive: Path) -> None:
        status = self.database.index_archive(archive)
        if status == "pending":
            self.indexer.wake()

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

    def preview_media_path(self, gallery_id: str, page: str) -> Path | None:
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
        try:
            if target.is_file():
                target.touch()
                return target
        except FileNotFoundError:
            pass
        with self.manager.gallery_lock(gallery_id):
            if target.is_file():
                target.touch()
                return target
            data = self._fetch_cdn_image(remote_path, page_number)
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            temp.write_bytes(data)
            os.replace(temp, target)
        self.cache.cleanup()
        return target

    def preview_thumbnail_path(self, gallery_id: str, page: str) -> Path | None:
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
        try:
            if target.is_file():
                target.touch()
                return target
        except FileNotFoundError:
            pass
        with self.manager.gallery_lock(f"preview-thumbnail-{gallery_id}-{page_number}"):
            if target.is_file():
                target.touch()
                return target
            data = self._fetch_cdn_thumbnail(remote_path, page_number)
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            temp.write_bytes(data)
            os.replace(temp, target)
        self.cache.cleanup()
        return target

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
        try:
            response = self._fetch_nhentai(path_with_query)
        except Exception:
            if cached is not None:
                return ProxyResponse(cached[0], "application/json; charset=utf-8", stale=True)
            raise
        if 200 <= response.status < 300:
            self.cache.write_bytes(cache_path, response.data)
            return ProxyResponse(response.data, response.content_type, response.status)
        if response.status >= 500 and cached is not None:
            return ProxyResponse(cached[0], "application/json; charset=utf-8", stale=True)
        return ProxyResponse(response.data, response.content_type, response.status)

    def page_image_path(self, gallery_id: str, page: str) -> Path | None:
        return next((path for path in self._gallery_images(gallery_id) if path.stem == page), None)

    def media_path(self, gallery_id: str, filename: str) -> Path | None:
        return next((path for path in self._gallery_images(gallery_id) if path.name == filename), None)

    def catalog_thumbnail_path(self, gallery_id: str) -> Path | None:
        images = self._gallery_images(gallery_id)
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
            if cached is not None:
                return cached[0], True
            raise
        self.cache.write_html(cache_path, source)
        return source, False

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
        request = Request(f"https://nhentai.net{path_with_query}", headers=self._upstream_headers(include_cookie=True))
        try:
            response = urlopen(request, timeout=20)  # noqa: S310 - fixed upstream host.
        except HTTPError as exc:
            response = exc
        with response:
            final_url = urlparse(response.geturl())
            if final_url.scheme != "https" or final_url.hostname != "nhentai.net":
                raise PermissionError("upstream redirected outside nhentai.net")
            charset = response.headers.get_content_charset() or "utf-8"
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            final_path = final_url.path or "/"
            if final_url.query:
                final_path = f"{final_path}?{final_url.query}"
            return UpstreamResponse(response.read(), content_type, charset, response.status, final_path)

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
            metadata = self._normalize_preview_metadata(json.loads(path.read_bytes()), gallery_id)
            path.touch()
            return metadata
        except (OSError, ValueError):
            pass
        try:
            response = self.public_api_response(f"/api/v2/galleries/{gallery_id}")
            if not 200 <= response.status < 300:
                raise RuntimeError(f"upstream metadata returned HTTP {response.status}")
            metadata = self._normalize_preview_metadata(json.loads(response.data), gallery_id)
        except (OSError, RuntimeError, ValueError) as api_error:
            try:
                metadata = self._normalize_preview_metadata(
                    json.loads(self.manager.local_metadata_path(gallery_id).read_bytes()), gallery_id
                )
            except (OSError, ValueError):
                cached_html = self.manager.local_html_dir(gallery_id) / "cover_page.html"
                cached = self.cache.read_html(cached_html)
                if cached is None:
                    raise api_error
                metadata = self._normalize_preview_metadata(parse_gallery_metadata(cached[0], gallery_id), gallery_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temp.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
        self.cache.cleanup()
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

    def _detail_preview_metadata(self, gallery_id: str, *, fetch_remote: bool = True) -> dict[str, object]:
        source = self._archive_cover_html(gallery_id) or ""
        try:
            return self._normalize_preview_metadata(parse_gallery_metadata(source, gallery_id), gallery_id)
        except ValueError:
            if not fetch_remote:
                return {}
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
        last_error: Exception | None = None
        safe_path = quote(remote_path.lstrip("/"), safe="/._-")
        for server in servers:
            request = Request(f"https://{subdomain}{server}.nhentai.net/{safe_path}", headers=headers)
            try:
                with urlopen(request, timeout=20) as response:  # noqa: S310 - validated nhentai CDN host.
                    final = urlparse(response.geturl())
                    if final.scheme != "https" or not re.fullmatch(rf"{subdomain}[1-9]\.nhentai\.net", final.hostname or ""):
                        raise PermissionError("image CDN redirected outside nhentai.net")
                    content_type = response.headers.get("Content-Type", "").lower()
                    if not content_type.startswith("image/"):
                        raise ValueError("preview response is not an image")
                    data = response.read(max_bytes + 1)
                    if len(data) > max_bytes:
                        raise ValueError("preview image exceeds size limit")
                    return data
            except Exception as exc:  # noqa: BLE001 - retry the configured CDN mirrors.
                last_error = exc
        raise RuntimeError(f"all preview image servers failed: {last_error}")

    def _ensure_extracted(self, gallery_id: str) -> Path | None:
        archive = self.manager.archive_path(gallery_id)
        if not archive.exists():
            return None
        with self.manager.gallery_lock(gallery_id):
            extract_dir = self.manager.local_extract_dir(gallery_id)
            marker = extract_dir / ".complete"
            if marker.exists():
                self.cache.touch_extract(extract_dir)
                return extract_dir
            temp_dir = extract_dir.with_name(f".{gallery_id}.{uuid.uuid4().hex}.tmp")
            temp_dir.mkdir(parents=True, exist_ok=True)
            try:
                with zipfile.ZipFile(archive) as zf:
                    members = [
                        member
                        for member in zf.infolist()
                        if not member.is_dir() and Path(member.filename).suffix.lower() in IMAGE_SUFFIXES
                    ]
                    max_uncompressed = max(archive.stat().st_size * 20, 1024 * 1024 * 1024)
                    if sum(member.file_size for member in members) > max_uncompressed:
                        raise ValueError("CBZ expanded size exceeds safety limit")
                    for member in members:
                        target = temp_dir / member.filename
                        try:
                            target.resolve().relative_to(temp_dir.resolve())
                        except ValueError:
                            continue
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(member) as source, target.open("wb") as output:
                            shutil.copyfileobj(source, output)
                self._write_image_index(temp_dir, self._scan_gallery_images(temp_dir))
                (temp_dir / ".complete").write_text("ok\n", encoding="utf-8")
                if extract_dir.exists():
                    shutil.rmtree(extract_dir)
                os.replace(temp_dir, extract_dir)
            except Exception:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
        self.cache.cleanup(protect_extract=gallery_id)
        return extract_dir

    def _archive_cover_html(self, gallery_id: str) -> str | None:
        archive = self.manager.archive_path(gallery_id)
        if not archive.exists():
            return None
        try:
            with zipfile.ZipFile(archive) as zf:
                candidates = [name for name in zf.namelist() if Path(name).name == "cover_page.html"]
                if not candidates:
                    return None
                return zf.read(sorted(candidates)[0]).decode("utf-8", "replace")
        except (OSError, zipfile.BadZipFile, KeyError):
            return None

    def _gallery_images(self, gallery_id: str) -> list[Path]:
        extract_dir = self._ensure_extracted(gallery_id)
        if extract_dir is None:
            return []
        index_path = extract_dir / IMAGE_INDEX_FILENAME
        try:
            index_stamp = index_path.stat().st_mtime_ns
        except FileNotFoundError:
            index_stamp = None
        with self._image_index_lock:
            cached = self._image_indexes.get(gallery_id)
        if cached is not None and cached[0] == index_stamp:
            return list(cached[1])

        images = self._read_image_index(extract_dir, index_path)
        if images is None:
            with self.manager.gallery_lock(gallery_id):
                images = self._read_image_index(extract_dir, index_path)
                if images is None:
                    images = self._scan_gallery_images(extract_dir)
                    self._write_image_index(extract_dir, images)
        index_stamp = index_path.stat().st_mtime_ns
        with self._image_index_lock:
            self._image_indexes[gallery_id] = (index_stamp, tuple(images))
        return images

    def _scan_gallery_images(self, extract_dir: Path) -> list[Path]:
        images = [
            path
            for path in extract_dir.rglob("*")
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES and path.stem.isdigit()
        ]
        return sorted(images, key=lambda path: (int(path.stem), path.name, path.as_posix()))

    def _read_image_index(self, extract_dir: Path, index_path: Path) -> list[Path] | None:
        try:
            entries = json.loads(index_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None
        if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
            return None
        images: list[Path] = []
        for entry in entries:
            path = extract_dir / entry
            try:
                path.resolve().relative_to(extract_dir.resolve())
            except ValueError:
                return None
            if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
                return None
            images.append(path)
        return images

    def _write_image_index(self, extract_dir: Path, images: list[Path]) -> None:
        index_path = extract_dir / IMAGE_INDEX_FILENAME
        entries = [path.relative_to(extract_dir).as_posix() for path in images]
        temp = index_path.with_name(f".{index_path.name}.{uuid.uuid4().hex}.tmp")
        temp.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, index_path)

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

            job, created = manager.submit(gallery_id)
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
            app_path = path.rstrip("/")
            if (
                app_path in {"", "/downloads", "/downloads/random", "/downloads/search", "/search", "/queue", "/settings"}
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
            if path == f"{LOCAL_API_PREFIX}/queue":
                self._send_json(library.manager.queue_snapshot())
                return
            if path.startswith(f"{LOCAL_API_PREFIX}/jobs/"):
                job_id = path.removeprefix(f"{LOCAL_API_PREFIX}/jobs/")
                job = library.manager.get_job(job_id)
                if job is None:
                    self._send_json({"error": "job not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                self._send_json(job.to_dict())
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

            catalog_thumbnail_match = CATALOG_THUMB_RE.fullmatch(path)
            if catalog_thumbnail_match:
                thumbnail_path = library.catalog_thumbnail_path(catalog_thumbnail_match.group(1))
                if thumbnail_path is None:
                    self._send_text("not found", status=HTTPStatus.NOT_FOUND)
                    return
                self._send_file(thumbnail_path, cache_control="private, max-age=3600")
                return

            media_match = MEDIA_RE.fullmatch(path)
            if media_match:
                gallery_id, filename = media_match.groups()
                media_path = library.media_path(gallery_id, unquote(filename))
                if media_path is None:
                    self._send_text("not found", status=HTTPStatus.NOT_FOUND)
                    return
                self._send_file(media_path, cache_control="private, max-age=3600")
                return

            preview_match = PREVIEW_MEDIA_RE.fullmatch(path)
            if preview_match:
                gallery_id, page = preview_match.groups()
                try:
                    preview_path = library.preview_media_path(gallery_id, page)
                except Exception as exc:  # noqa: BLE001 - report preview fetch failures to the browser.
                    self._send_text(f"preview fetch failed: {exc}", status=HTTPStatus.BAD_GATEWAY)
                    return
                if preview_path is None:
                    self._send_text("not found", status=HTTPStatus.NOT_FOUND)
                    return
                self._send_file(preview_path, cache_control="private, max-age=3600")
                return

            thumbnail_match = PREVIEW_THUMB_RE.fullmatch(path)
            if thumbnail_match:
                gallery_id, page = thumbnail_match.groups()
                try:
                    thumbnail_path = library.preview_thumbnail_path(gallery_id, page)
                except Exception as exc:  # noqa: BLE001 - report upstream thumbnail failures.
                    self._send_text(f"preview thumbnail fetch failed: {exc}", status=HTTPStatus.BAD_GATEWAY)
                    return
                if thumbnail_path is None:
                    self._send_text("not found", status=HTTPStatus.NOT_FOUND)
                    return
                self._send_file(thumbnail_path, cache_control="private, max-age=86400")
                return

            if path.startswith(("/api/", "/_nh-local/", "/media/", "/catalog-thumbnail/", "/preview-media/", "/preview-thumbnail/")):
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
            job, created = library.manager.submit(gallery_id)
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

        def _send_catalog(self, path: str, params: dict[str, list[str]]) -> None:
            try:
                match = re.fullmatch(r"/g/([0-9]{1,18})(?:/([0-9]{1,18}|related))?", path)
                if not path:
                    result = catalog.catalog(params)
                elif match and match[2] == "related":
                    result = catalog.related(match[1])
                elif match and match[2]:
                    result = catalog.reader(match[1], match[2])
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

        def _send_file(self, path: Path, *, cache_control: str | None = None) -> None:
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                self._send_text("not found", status=HTTPStatus.NOT_FOUND)
                return
            headers = {"Cache-Control": cache_control} if cache_control else None
            self._send_bytes(data, content_type, extra_headers=headers)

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
    parser.add_argument("--html-cache-ttl", type=int, help="HTML freshness lifetime in seconds")
    parser.add_argument("--api-cache-ttl", type=int, help="public read-only API freshness lifetime in seconds")
    parser.add_argument("--html-cache-max-age", type=int, help="remove HTML cache entries unused for this many seconds")
    parser.add_argument("--html-cache-max-bytes", type=int, help="maximum combined HTML and metadata cache size")
    parser.add_argument("--extract-cache-max-bytes", type=int, help="maximum extracted image cache size")
    parser.add_argument("--preview-cache-max-age", type=int, help="remove temporary preview files unused for this many seconds")
    parser.add_argument("--preview-cache-max-bytes", type=int, help="maximum temporary preview cache size")
    parser.add_argument("--cache-sweep-interval", type=int, help="background cache cleanup interval in seconds")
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
    cache_args = {
        "NH_HTML_CACHE_TTL_SECONDS": args.html_cache_ttl,
        "NH_API_CACHE_TTL_SECONDS": args.api_cache_ttl,
        "NH_HTML_CACHE_MAX_AGE_SECONDS": args.html_cache_max_age,
        "NH_HTML_CACHE_MAX_BYTES": args.html_cache_max_bytes,
        "NH_EXTRACT_CACHE_MAX_BYTES": args.extract_cache_max_bytes,
        "NH_PREVIEW_CACHE_MAX_AGE_SECONDS": args.preview_cache_max_age,
        "NH_PREVIEW_CACHE_MAX_BYTES": args.preview_cache_max_bytes,
        "NH_CACHE_SWEEP_INTERVAL_SECONDS": args.cache_sweep_interval,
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
        autostart=not maintenance_mode or restore_mode,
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
    try:
        httpd.serve_forever()
    finally:
        library_httpd.shutdown()
        library_httpd.server_close()


if __name__ == "__main__":
    main()
