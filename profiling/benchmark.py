#!/usr/bin/env python3
"""Use the same synthetic workload against each revision's Python application image."""

import argparse
import csv
import json
import math
import os
import platform
import random
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

WORK = Path("/work")
SEED = WORK / "seed"
PORT = 18766
MOCK_PORT = 18767
PREFIX = "/nh"
API = "/_nh-local/api"
IDS = list(range(2000, 2050))
PAGES = 36
HTML_HIGH = 16 * 1024 * 1024
PREVIEW_HIGH = 14 * 1024 * 1024

sys.path.insert(0, "/app")


def server_modules():
    from server.library_db import LibraryDatabase
    from server.nh_server import DownloadManager, LocalLibrary, UpstreamResponse, make_library_handler, parse_networks
    return LibraryDatabase, DownloadManager, LocalLibrary, UpstreamResponse, make_library_handler, parse_networks


def png(data, width=320, height=240):
    def chunk(kind, value):
        return struct.pack("!I", len(value)) + kind + value + struct.pack("!I", zlib.crc32(kind + value))
    rows = b"".join(b"\0" + data[y * width * 3:(y + 1) * width * 3] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))


def metadata(number, pages=PAGES):
    return {"id": number, "title": {"english": f"Atlas Field Notes {number}", "japanese": "森の地図",
                                     "pretty": "島嶼步道"}, "tags": [],
            "pages": [{"number": page, "path": f"galleries/{number}/{page}.png"}
                      for page in range(1, pages + 1)]}


def archive_html(number):
    return f'<script>window._gallery = JSON.parse({json.dumps(json.dumps(metadata(number)))});</script>'


def prepare():
    Database, *_ = server_modules()
    if SEED.exists():
        raise SystemExit(f"{SEED} already exists. Use a fresh profiling workspace.")
    library = SEED / "library"
    library.mkdir(parents=True)
    art = SEED / "art"
    art.mkdir()
    rng = random.Random(837426)
    for page in range(1, PAGES + 1):
        (art / f"{page}.png").write_bytes(png(rng.randbytes(320 * 240 * 3)))
    db = Database(library)
    for number in IDS:
        path = library / f"{number}.cbz"
        # Existing archives in every stage use the baseline compression method.
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("cover_page.html", archive_html(number))
            for page in range(1, PAGES + 1):
                archive.write(art / f"{page}.png", f"{page}.png")
        os.utime(path, (1_700_000_000 + number,) * 2)
        db.index_archive(path)
    template = library / f"{IDS[-1]}.cbz"
    template_stat = template.stat()
    for number in range(30000, 59950):
        (library / f"{number}.cbz").hardlink_to(template)
    with db._connect() as connection:
        rows = ((number, f"Atlas Field Notes {number}", "森の地図", "島嶼步道")
                for number in range(30000, 59950))
        connection.executemany("""INSERT INTO galleries(id,title_english,title_japanese,title_pretty,
            downloaded_at,archive_mtime_ns,archive_size,metadata_status,metadata_source,indexed_at)
            VALUES(?,?,?,?,100,?,?,'complete','fixture',0)""",
            ((*row, template_stat.st_mtime_ns, template_stat.st_size) for row in rows))
        connection.execute("""INSERT INTO gallery_search(gallery_id,document)
            SELECT id,lower(title_english)||' '||title_japanese||' '||title_pretty FROM galleries WHERE id>=30000""")
        connection.executemany("INSERT INTO gallery_search_terms VALUES(?,?)",
                               ((term, number) for term in ("atlas", "field", "notes", "森の地図", "島嶼步道")
                                for number in range(30000, 59950)))
    with db._connect() as connection:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for root, count, size in (("proxy", 1000, 4096), ("html", 350, 1024),
                              ("metadata", 500, 512), ("preview", 1800, 4096),
                              ("extract", 350, 4096)):
        target = library / ".nh-local" / root
        target.mkdir()
        for index in range(count):
            base = target / str(700000 + index)
            if root in ("html", "extract"):
                base.mkdir()
                if root == "extract":
                    (base / ".complete").write_text("ok")
                path = base / ("cover_page.html" if root == "html" else "1.png")
            else:
                path = base.with_suffix(".png" if root == "preview" else ".json")
            path.write_bytes(rng.randbytes(size))
    (SEED / "manifest.json").write_text(json.dumps({"physical_archives": len(IDS), "pages_per_archive": PAGES,
        "metadata_counts": [15000, 30000], "cache_seed_entries": 4000, "seed": 837426,
        "png_dimensions": [320, 240], "archive_compression": "deflated"}, indent=2) + "\n")


def serve_mock():
    class MockHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if image := re.fullmatch(r"/blob/([0-9]+)", path):
                data = (SEED / "art" / f"{image[1]}.png").read_bytes()
                content_type = "image/png"
            elif gallery := re.fullmatch(r"/api/v2/galleries/([0-9]+)", path):
                data = json.dumps(metadata(int(gallery[1]))).encode()
                content_type = "application/json; charset=utf-8"
            else:
                data = b"<html><body><p>Synthetic upstream</p></body></html>"
                content_type = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler) as server:
        print("ready", flush=True)
        server.serve_forever()


def serve(storage, instrument=False):
    _db, Manager, Library, Response, handler, networks = server_modules()
    if instrument:
        # Logical calls provide comparable diagnostics without altering the measured trials.
        counts = dict.fromkeys(("stat", "lstat", "scandir", "rglob"), 0)
        def tracked(name, callback):
            def wrapped(*args, **kwargs):
                counts[name] += 1
                return callback(*args, **kwargs)
            return wrapped
        os.stat = tracked("stat", os.stat)
        os.lstat = tracked("lstat", os.lstat)
        os.scandir = tracked("scandir", os.scandir)
        Path.rglob = tracked("rglob", Path.rglob)
    else:
        counts = None

    class FixtureManager(Manager):
        def _run_downloader(self, job):
            folder = self.folder_path(job.gallery_id)
            shutil.copytree(SEED / "art", folder, dirs_exist_ok=True)
            (folder / "cover_page.html").write_text(archive_html(int(job.gallery_id)))
            return 0

    class FixtureLibrary(Library):
        def _index_for_synchronous_use(self):
            pass

        def _fetch_nhentai(self, path):
            url = f"http://127.0.0.1:{MOCK_PORT}{path}"
            if hasattr(self, "upstream"):
                return self.upstream.get(url, {})
            with urlopen(url, timeout=10) as response:
                return Response(response.read(), response.headers["Content-Type"], "utf-8", response.status, path)

        def _fetch_cdn_image(self, remote_path, page_number):
            return self._fetch_nhentai(f"/blob/{page_number}").data

    env = {**os.environ, "NH_HTML_CACHE_MAX_BYTES": str(HTML_HIGH), "NH_PREVIEW_CACHE_MAX_BYTES": str(PREVIEW_HIGH)}
    manager = FixtureManager(storage_dir=storage, env=env, autostart=False)
    library = FixtureLibrary(manager, env=env, cache_autostart=True, index_autostart=False)
    if hasattr(library, "upstream"):
        def mock_host(url, _kind):
            parsed = urlsplit(url)
            if parsed.hostname != "127.0.0.1" or parsed.port != MOCK_PORT:
                raise PermissionError("profiling uses the local mock only")
            return "nhentai.net"
        library.upstream._host = mock_host
    library.indexer.start()
    manager.start()
    request_handler = handler(library, networks(["127.0.0.1/32"]), base_path=PREFIX)

    class ProfileHandler(request_handler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == "/profile-snapshot":
                snapshot = getattr(library.cache, "snapshot", None)
                self._send_json({"cache": snapshot() if snapshot else None, "logical_io_calls": counts,
                                 "indexer": getattr(library.indexer, "metrics", None)})
            else:
                super().do_GET()

    with ThreadingHTTPServer(("127.0.0.1", PORT), ProfileHandler) as server:
        print("ready", flush=True)
        server.serve_forever()


def fetch(path, payload=None):
    clock = time.perf_counter_ns()
    connection = HTTPConnection("127.0.0.1", PORT, timeout=30)
    try:
        connection.request("GET" if payload is None else "POST", path,
                           body=None if payload is None else json.dumps(payload),
                           headers={"Content-Type": "application/json"} if payload is not None else {})
        response = connection.getresponse()
        data = response.read()
        return (time.perf_counter_ns() - clock) / 1e6, response.status, len(data), data
    except (OSError, ValueError, HTTPException) as exc:
        return (time.perf_counter_ns() - clock) / 1e6, 0, 0, str(exc).encode()
    finally:
        connection.close()


def proc(pid):
    path = Path(f"/proc/{pid}")
    stat = (path / "stat").read_text().rsplit(")", 1)[1].split()
    hz = os.sysconf("SC_CLK_TCK")
    counters = dict(line.split(": ", 1) for line in (path / "io").read_text().splitlines())
    values = {"cpu_user_s": int(stat[11]) / hz, "cpu_system_s": int(stat[12]) / hz}
    for key in ("read_bytes", "write_bytes", "syscr", "syscw"):
        values[key] = int(counters[key])
    for line in (path / "status").read_text().splitlines():
        name = line.split(":", 1)[0]
        if name in ("VmRSS", "VmHWM", "Threads"):
            values[name] = int(line.split()[1])
    return values


def cgroup():
    root = Path("/sys/fs/cgroup")
    result = {}
    files = ("cpu.stat", "memory.current", "memory.peak", "io.stat", "cpu.max", "memory.max",
             "cpuacct/cpuacct.usage", "cpu,cpuacct/cpuacct.usage", "memory/memory.usage_in_bytes",
             "memory/memory.max_usage_in_bytes", "blkio/blkio.throttle.io_service_bytes")
    for name in files:
        try:
            result[name] = (root / name).read_text().strip()
        except OSError:
            result[name] = None
    return result


def percentile(values, p):
    return round(sorted(values)[max(0, math.ceil(len(values) * p) - 1)], 3) if values else None


def run_trial(args):
    storage = WORK / f"{args.label}-{args.records}-{args.trial}"

    def copy_seed(source, target):
        # Share the immutable archive inode across trials. SQLite and cache files
        # receive their own copies. Package/delete workloads only touch new data.
        if source.endswith(".cbz"):
            return os.link(source, target)
        return shutil.copy2(source, target)

    shutil.copytree(SEED / "library", storage, copy_function=copy_seed)
    database = storage / ".nh-local" / "library.sqlite3"
    if args.records == 15000:
        with sqlite3.connect(database) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("DELETE FROM galleries WHERE id>=44950")
        for number in range(44950, 59950):
            (storage / f"{number}.cbz").unlink()
    command = [sys.executable, __file__, "serve", "--storage", str(storage)]
    if args.instrument:
        command.append("--instrument")
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    log = output / f"{args.label}-{args.records}-{args.trial}.log"
    started_at = time.perf_counter()
    mock_command = [sys.executable, __file__, "mock"]
    with log.open("w") as errors, subprocess.Popen(mock_command, stdout=subprocess.PIPE, stderr=errors, text=True) as mock, \
            subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, text=True) as server:
        try:
            if mock.stdout.readline().strip() != "ready":
                raise RuntimeError(f"mock upstream failed; see {log}")
            # Indexer diagnostics can be emitted before the listener is ready.
            for line in server.stdout:
                if line.strip() == "ready":
                    break
                errors.write(line)
            else:
                raise RuntimeError(f"fixture server failed; see {log}")
            startup_seconds = time.perf_counter() - started_at
            drain = threading.Thread(target=shutil.copyfileobj, args=(server.stdout, errors), daemon=True)
            drain.start()
            # Each trial starts with a new app/seed cache. No OS page cache reset.
            report = {"label": args.label, "records": args.records, "trial": args.trial, "concurrency": args.concurrency,
                      "instrumented": args.instrument, "os_cache_reset": False,
                      "clock_ticks_per_second": os.sysconf("SC_CLK_TCK"), "platform": platform.platform(),
                      "fixture": json.loads((SEED / "manifest.json").read_text()),
                      "storage_root": str(storage), "startup_seconds": startup_seconds, "scenarios": {}}

            def scenario(name, requests, concurrency=1, idle=0):
                before = proc(server.pid)
                container_before = cgroup()
                started = time.perf_counter()
                if idle:
                    time.sleep(idle)
                with ThreadPoolExecutor(max_workers=concurrency) as pool:
                    samples = list(pool.map(fetch, requests))
                duration = time.perf_counter() - started
                after = proc(server.pid)
                latency = [row[0] for row in samples if row[1] == 200]
                report["scenarios"][name] = {
                    "seconds": duration, "requests": len(samples), "success": len(latency),
                    "failures": len(samples) - len(latency),
                    "latency_ms": {q: percentile(latency, p) for q, p in (("p50", .50), ("p95", .95), ("p99", .99))},
                    "samples": [[round(ms, 3), status, size] for ms, status, size, _ in samples],
                    "process_delta": {key: round(after[key] - before[key], 6) for key in (
                        "cpu_user_s", "cpu_system_s", "read_bytes", "write_bytes", "syscr", "syscw")},
                    "process_after": after, "container_before": container_before, "container_after": cgroup(),
                }

            galleries = [f"{PREFIX}/catalog-thumbnail/{number}" for number in IDS]
            sequential = [f"{PREFIX}/media/{IDS[0]}/{page}.png" for page in range(1, PAGES + 1)]
            parallel = [f"{PREFIX}/media/{number}/{page}.png" for page in range(1, 9) for number in IDS[:8]]
            previews = [f"{PREFIX}/preview-media/{number}/{page}" for number in range(610000, 610005)
                        for page in range(1, 13)]
            searches = [PREFIX + API + "/catalog?" + urlencode({"path": "/downloads/search/", "q": q, "page": page})
                        for _ in range(5) for q in ("Atlas", "森の地図", "島嶼", "Atals", '"field notes"', "%", "no hits")
                        for page in (1, 200)]
            scenario("startup_window", [], idle=args.idle_seconds)
            scenario("first_cover", galleries[:1])
            scenario("cover_fallback_cold_50", galleries, args.concurrency)
            scenario("cover_fallback_warm_50", galleries, args.concurrency)
            scenario("detail", [f"{PREFIX}{API}/catalog/g/{number}" for number in IDS], args.concurrency)
            scenario("sequential_read", sequential)
            scenario("parallel_read", parallel, args.concurrency)
            scenario("preview_cross_watermark", previews, args.concurrency)
            scenario("preview_warm", previews[-12:], args.concurrency)
            same_preview = [f"{PREFIX}/preview-media/620001/1"] * 24
            scenario("parallel_same_resource", same_preview, args.concurrency)
            scenario("search", searches)
            before = proc(server.pid)
            started = time.perf_counter()
            submitted = fetch(PREFIX + API + "/download", {"id": "620000"})
            finished = {}
            if submitted[1] in (200, 202):
                job = json.loads(submitted[3])["job_id"]
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    job_response = fetch(f"{PREFIX}{API}/jobs/{job}")
                    if job_response[1] != 200:
                        break
                    finished = json.loads(job_response[3])
                    if finished["status"] in ("succeeded", "failed", "cancelled"):
                        break
                    time.sleep(.05)
            after = proc(server.pid)
            archive = storage / "620000.cbz"
            report["package"] = {"seconds": time.perf_counter() - started, "status": finished.get("status"),
                                 "archive_bytes": archive.stat().st_size if archive.exists() else None,
                                 "cpu_s": round(after["cpu_user_s"] + after["cpu_system_s"]
                                                - before["cpu_user_s"] - before["cpu_system_s"], 6)}
            if archive.exists():
                scenario("new_archive_random_read", [f"{PREFIX}/media/620000/{page}.png"
                                                     for page in random.Random(265).sample(range(1, PAGES + 1), 24)])
            scenario("idle_after_workload", [], idle=args.idle_seconds)
            stats = fetch("/profile-snapshot")
            report["observability"] = json.loads(stats[3]) if stats[1] == 200 else {}
            report["end_cgroup"] = cgroup()
            report["failed"] = any(item["failures"] for item in report["scenarios"].values()) or finished.get("status") != "succeeded"
            (output / log.with_suffix(".json").name).write_text(json.dumps(report, indent=2) + "\n")
            if report["failed"]:
                raise SystemExit(f"workload failures; see {log.with_suffix('.json')}")
        finally:
            server.terminate()
            server.wait(timeout=30)
            mock.terminate()
            mock.wait(timeout=10)
            if "drain" in locals():
                drain.join(timeout=1)
            shutil.rmtree(storage)


def summarize(args):
    paths = sorted(Path(args.output).glob("*.json"))
    reports = [json.loads(path.read_text()) for path in paths]
    fields = ("label", "records", "scenario", "trials", "seconds", "p50_ms", "p95_ms", "p99_ms", "failures",
              "cpu_s", "rss_kib", "archive_bytes")
    groups = {}
    for report in reports:
        if report.get("instrumented") or "scenarios" not in report:
            continue
        for name, scenario in report["scenarios"].items():
            groups.setdefault((report["label"], report["records"], name), []).append(scenario)
        groups.setdefault((report["label"], report["records"], "package"), []).append(report["package"])
    with (Path(args.output) / "summary.csv").open("w", newline="") as destination:
        writer = csv.DictWriter(destination, fields)
        writer.writeheader()
        for (label, records, name), scenarios in sorted(groups.items()):
            row = dict(label=label, records=records, scenario=name, trials=len(scenarios),
                       seconds=median(item["seconds"] for item in scenarios))
            if name == "package":
                sizes = [item["archive_bytes"] for item in scenarios if item["archive_bytes"] is not None]
                row.update(cpu_s=median(item["cpu_s"] for item in scenarios),
                           archive_bytes=median(sizes) if sizes else None,
                           failures=sum(item["status"] != "succeeded" for item in scenarios))
            else:
                for q in ("p50", "p95", "p99"):
                    values = [item["latency_ms"][q] for item in scenarios if item["latency_ms"][q] is not None]
                    row[q + "_ms"] = median(values) if values else None
                row.update(failures=sum(item["failures"] for item in scenarios),
                           cpu_s=median(item["process_delta"]["cpu_user_s"] + item["process_delta"]["cpu_system_s"]
                                        for item in scenarios), rss_kib=median(item["process_after"]["VmRSS"]
                                                                              for item in scenarios))
            writer.writerow(row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "mock", "serve", "trial", "summarize"])
    parser.add_argument("--storage", type=Path)
    parser.add_argument("--output", default="/results")
    parser.add_argument("--label", default="baseline")
    parser.add_argument("--records", type=int, choices=[15000, 30000], default=30000)
    parser.add_argument("--trial", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--idle-seconds", type=float, default=10)
    parser.add_argument("--instrument", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9_-]+", args.label):
        parser.error("label must contain lower-case letters, digits, underscore, or hyphen")
    if args.concurrency < 1 or args.trial < 1 or args.idle_seconds < 0:
        parser.error("invalid concurrency, trial, or idle duration")
    if args.action == "prepare":
        prepare()
    elif args.action == "mock":
        serve_mock()
    elif args.action == "serve":
        serve(args.storage, args.instrument)
    elif args.action == "trial":
        run_trial(args)
    else:
        summarize(args)


if __name__ == "__main__":
    main()
