import json
import os
import re
import tempfile
import threading
import time
import unittest
import zipfile
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from server.catalog_api import CatalogAPI
from server.nh_server import (
    CacheSettings,
    DownloadManager,
    DEFAULT_ALLOWED_NETWORKS,
    DEFAULT_LOGO_PATH,
    LocalRedirect,
    LocalLibrary,
    UpstreamHeaderError,
    UpstreamResponse,
    is_ip_allowed,
    is_valid_gallery_id,
    make_library_handler,
    make_handler,
    normalize_base_path,
    parse_networks,
    prefix_html_paths,
    resolve_client_ip,
)


class ValidationTests(unittest.TestCase):
    def test_gallery_id_must_be_digits(self):
        self.assertTrue(is_valid_gallery_id("123456"))
        self.assertFalse(is_valid_gallery_id("abc"))
        self.assertFalse(is_valid_gallery_id("123/456"))
        self.assertFalse(is_valid_gallery_id(123456))

    def test_base_path_is_normalized_and_html_paths_are_prefixed(self):
        self.assertEqual(normalize_base_path("/nh/"), "/nh")
        self.assertEqual(normalize_base_path("/"), "")
        with self.assertRaises(ValueError):
            normalize_base_path("nh")
        rendered = prefix_html_paths(
            '<a href="/g/1/"><img src="/media/1/1.jpg" '
            'data-nh-fallback-src="/catalog-thumbnail/1"></a>'
            '<a href="https://example.com/">external</a>',
            "/nh",
        )
        self.assertIn('href="/nh/g/1/"', rendered)
        self.assertIn('src="/nh/media/1/1.jpg"', rendered)
        self.assertIn('data-nh-fallback-src="/nh/catalog-thumbnail/1"', rendered)
        self.assertIn('href="https://example.com/"', rendered)

    def test_allowed_networks(self):
        networks = parse_networks(DEFAULT_ALLOWED_NETWORKS)
        self.assertTrue(is_ip_allowed("192.168.50.144", networks))
        self.assertFalse(is_ip_allowed("192.168.193.144", networks))
        self.assertTrue(is_ip_allowed("172.17.0.1", networks))
        self.assertTrue(is_ip_allowed("127.0.0.1", networks))
        self.assertTrue(is_ip_allowed("100.109.167.26", networks))
        self.assertFalse(is_ip_allowed("100.1.2.3", networks))
        self.assertFalse(is_ip_allowed("192.168.51.144", networks))

    def test_forwarded_client_ip_uses_rightmost_untrusted_hop(self):
        trusted = parse_networks(["127.0.0.1/32", "172.16.0.0/12"])
        self.assertEqual(
            resolve_client_ip("172.20.0.1", "192.168.50.25, 127.0.0.1", trusted),
            "192.168.50.25",
        )

    def test_forwarded_header_from_untrusted_peer_is_ignored(self):
        trusted = parse_networks(["172.16.0.0/12"])
        self.assertEqual(resolve_client_ip("192.168.50.25", "127.0.0.1", trusted), "192.168.50.25")

    def test_invalid_forwarded_chain_falls_back_to_peer(self):
        trusted = parse_networks(["172.16.0.0/12"])
        self.assertEqual(resolve_client_ip("172.20.0.1", "unknown", trusted), "172.20.0.1")


class DownloadManagerTests(unittest.TestCase):
    def make_stub(self, directory: Path, body: str, exit_code: int = 0) -> Path:
        stub = directory / "stub_downloader.sh"
        stub.write_text(
            "#!/bin/bash\n"
            "set -e\n"
            "mkdir -p \"$NH_FOLDER_PATH/$1\"\n"
            f"{body}\n"
            f"exit {exit_code}\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return stub

    def wait_for_job(self, manager: DownloadManager, job_id: str):
        deadline = time.time() + 5
        while time.time() < deadline:
            job = manager.get_job(job_id)
            if job and job.status in {"succeeded", "failed"}:
                return job
            time.sleep(0.05)
        self.fail("job did not finish")

    def test_successful_download_is_packaged_as_cbz_and_folder_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "nh"
            stub = self.make_stub(root, 'echo "page" > "$NH_FOLDER_PATH/$1/1.jpg"')
            manager = DownloadManager(
                project_root=root,
                storage_dir=storage,
                env={**os.environ, "NH_FOLDER_PATH": str(storage)},
                downloader_command=[str(stub)],
            )

            job, created = manager.submit("123456")
            self.assertTrue(created)
            job = self.wait_for_job(manager, job.job_id)

            self.assertEqual(job.status, "succeeded")
            self.assertTrue((storage / "123456.cbz").exists())
            with zipfile.ZipFile(storage / "123456.cbz") as archive:
                self.assertEqual(archive.getinfo("1.jpg").compress_type, zipfile.ZIP_STORED)
                self.assertIsNone(archive.testzip())
            self.assertFalse((storage / "123456").exists())

    def test_downloader_failure_keeps_job_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "nh"
            stub = self.make_stub(root, 'echo "fail"', exit_code=3)
            manager = DownloadManager(
                project_root=root,
                storage_dir=storage,
                env={**os.environ, "NH_FOLDER_PATH": str(storage)},
                downloader_command=[str(stub)],
            )

            job, _ = manager.submit("123456")
            job = self.wait_for_job(manager, job.job_id)

            self.assertEqual(job.status, "failed")
            self.assertEqual(job.return_code, 3)
            self.assertFalse((storage / "123456.cbz").exists())

    def test_existing_cbz_completes_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "nh"
            storage.mkdir()
            (storage / "123456.cbz").write_bytes(b"ready")
            manager = DownloadManager(storage_dir=storage, autostart=False)

            job, created = manager.submit("123456")

            self.assertTrue(created)
            self.assertEqual(job.status, "succeeded")

    def test_gallery_status_reports_existing_cbz(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "nh"
            storage.mkdir()
            (storage / "123456.cbz").write_bytes(b"ready")
            manager = DownloadManager(storage_dir=storage, autostart=False)

            status = manager.gallery_status("123456")

            self.assertEqual(status["id"], "123456")
            self.assertTrue(status["downloaded"])
            self.assertIsNone(status["status"])

    def test_duplicate_running_id_returns_existing_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "nh"
            stub = self.make_stub(root, 'sleep 0.5; echo "page" > "$NH_FOLDER_PATH/$1/1.jpg"')
            manager = DownloadManager(
                project_root=root,
                storage_dir=storage,
                env={**os.environ, "NH_FOLDER_PATH": str(storage)},
                downloader_command=[str(stub)],
            )

            first, first_created = manager.submit("123456")
            second, second_created = manager.submit("123456")

            self.assertTrue(first_created)
            self.assertFalse(second_created)
            self.assertEqual(first.job_id, second.job_id)
            self.wait_for_job(manager, first.job_id)

    def test_different_ids_are_processed_one_at_a_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "nh"
            events = root / "events.log"
            stub = self.make_stub(
                root,
                'echo "start:$1" >> "$NH_EVENTS_LOG"; '
                'sleep 0.25; '
                'echo "page" > "$NH_FOLDER_PATH/$1/1.jpg"; '
                'echo "end:$1" >> "$NH_EVENTS_LOG"',
            )
            manager = DownloadManager(
                project_root=root,
                storage_dir=storage,
                env={**os.environ, "NH_FOLDER_PATH": str(storage), "NH_EVENTS_LOG": str(events)},
                downloader_command=[str(stub)],
            )

            first, _ = manager.submit("111111")
            second, _ = manager.submit("222222")
            self.wait_for_job(manager, first.job_id)
            self.wait_for_job(manager, second.job_id)

            self.assertEqual(
                events.read_text(encoding="utf-8").splitlines(),
                ["start:111111", "end:111111", "start:222222", "end:222222"],
            )

    def test_queue_snapshot_tracks_running_queued_and_recent_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "nh"
            stub = self.make_stub(root, 'sleep 0.25; echo "page" > "$NH_FOLDER_PATH/$1/1.jpg"')
            manager = DownloadManager(
                project_root=root,
                storage_dir=storage,
                env={**os.environ, "NH_FOLDER_PATH": str(storage)},
                downloader_command=[str(stub)],
            )

            first, _ = manager.submit("111111")
            second, _ = manager.submit("222222")
            deadline = time.time() + 2
            snapshot = {}
            while time.time() < deadline:
                snapshot = manager.queue_snapshot()
                if snapshot["running"] and snapshot["queued"]:
                    break
                time.sleep(0.02)

            self.assertEqual(snapshot["running"][0]["id"], "111111")
            self.assertEqual(snapshot["queued"][0]["id"], "222222")
            self.wait_for_job(manager, first.job_id)
            self.wait_for_job(manager, second.job_id)
            recent_ids = [job["id"] for job in manager.queue_snapshot()["recent"]]
            self.assertIn("111111", recent_ids)
            self.assertIn("222222", recent_ids)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage = self.root / "nh"
        self.stub = self.root / "stub_downloader.sh"
        self.stub.write_text(
            "#!/bin/bash\n"
            "set -e\n"
            "mkdir -p \"$NH_FOLDER_PATH/$1\"\n"
            "echo page > \"$NH_FOLDER_PATH/$1/1.jpg\"\n",
            encoding="utf-8",
        )
        self.stub.chmod(0o755)
        self.manager = DownloadManager(
            project_root=self.root,
            storage_dir=self.storage,
            env={**os.environ, "NH_FOLDER_PATH": str(self.storage)},
            downloader_command=[str(self.stub)],
        )
        handler = make_handler(
            self.manager,
            parse_networks(["127.0.0.1/32", "192.168.50.0/24"]),
            parse_networks(["127.0.0.1/32"]),
        )
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def request(self, method, path, body=None, extra_headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        payload = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"} if payload else {}
        headers.update(extra_headers or {})
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        data = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, data

    def test_download_request_and_job_status(self):
        status, data = self.request("POST", "/api/download", {"id": "123456"})
        self.assertEqual(status, 202)
        self.assertEqual(data["id"], "123456")
        self.assertIn(data["status"], {"queued", "running", "succeeded"})

        deadline = time.time() + 5
        while time.time() < deadline:
            status, job = self.request("GET", f"/api/jobs/{data['job_id']}")
            self.assertEqual(status, 200)
            if job["status"] == "succeeded":
                break
            time.sleep(0.05)
        self.assertEqual(job["status"], "succeeded")

    def test_invalid_id_is_rejected(self):
        status, data = self.request("POST", "/api/download", {"id": "../123"})
        self.assertEqual(status, 400)
        self.assertIn("error", data)

    def test_gallery_status_request(self):
        self.storage.mkdir(parents=True)
        (self.storage / "123456.cbz").write_bytes(b"ready")

        status, data = self.request("POST", "/api/galleries/status", {"ids": ["123456", "654321"]})

        self.assertEqual(status, 200)
        self.assertTrue(data["galleries"]["123456"]["downloaded"])
        self.assertFalse(data["galleries"]["654321"]["downloaded"])

    def test_gallery_status_rejects_invalid_ids(self):
        status, data = self.request("POST", "/api/galleries/status", {"ids": ["123456", "../bad"]})
        self.assertEqual(status, 400)
        self.assertIn("error", data)

    def test_queue_endpoint_returns_snapshot(self):
        self.manager.submit("123456")

        status, data = self.request("GET", "/api/queue")

        self.assertEqual(status, 200)
        self.assertIn("running", data)
        self.assertIn("queued", data)
        self.assertIn("recent", data)
        self.assertIn("counts", data)

    def test_delete_gallery_removes_archive_and_local_cache(self):
        self.storage.mkdir(parents=True)
        (self.storage / "123456.cbz").write_bytes(b"ready")
        cache_file = self.storage / ".nh-local" / "html" / "123456" / "cover_page.html"
        cache_file.parent.mkdir(parents=True)
        cache_file.write_text("cached", encoding="utf-8")
        metadata_file = self.storage / ".nh-local" / "metadata" / "123456.json"
        metadata_file.parent.mkdir(parents=True)
        metadata_file.write_text("{}", encoding="utf-8")
        extract_file = self.storage / ".nh-local" / "extract" / "123456" / "1.jpg"
        extract_file.parent.mkdir(parents=True)
        extract_file.write_bytes(b"image")

        status, data = self.request("DELETE", "/api/galleries/123456")

        self.assertEqual(status, 200)
        self.assertTrue(data["deleted"])
        self.assertFalse((self.storage / "123456.cbz").exists())
        self.assertFalse(cache_file.exists())
        self.assertFalse(metadata_file.exists())
        self.assertFalse(extract_file.exists())

    def test_delete_gallery_rejects_invalid_id(self):
        status, data = self.request("DELETE", "/api/galleries/../bad")
        self.assertEqual(status, 400)
        self.assertIn("error", data)

    def test_browser_origin_is_rejected_but_extension_origin_is_allowed(self):
        status, _ = self.request("GET", "/health", extra_headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)

        status, data = self.request("GET", "/health", extra_headers={"Origin": "moz-extension://test"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

    def test_trusted_proxy_header_is_checked_against_allowed_networks(self):
        status, data = self.request("GET", "/health", extra_headers={"X-Forwarded-For": "192.168.50.25"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

        status, _ = self.request("GET", "/health", extra_headers={"X-Forwarded-For": "203.0.113.25"})
        self.assertEqual(status, 403)


class StubLibrary(LocalLibrary):
    def __init__(self, manager, responses, cache_settings=None):
        super().__init__(manager, cache_settings=cache_settings, cache_autostart=False)
        self.responses = responses
        self.fetches = []

    def _fetch_nhentai(self, path_with_query: str) -> UpstreamResponse:
        self.fetches.append(path_with_query)
        if path_with_query not in self.responses:
            raise RuntimeError(f"unexpected fetch: {path_with_query}")
        value = self.responses[path_with_query]
        if isinstance(value, UpstreamResponse):
            return value
        if isinstance(value, tuple):
            source, final_path = value
        else:
            source, final_path = value, path_with_query
        return UpstreamResponse(source.encode(), "text/html; charset=utf-8", "utf-8", 200, final_path)


class PreviewStubLibrary(StubLibrary):
    def __init__(self, manager, responses, settings=None):
        super().__init__(manager, responses, settings)
        self.preview_fetches = []

    def _fetch_cdn_image(self, remote_path: str, page_number: int) -> bytes:
        self.preview_fetches.append((remote_path, page_number))
        return f"image-{page_number}".encode()


class LocalLibraryTests(unittest.TestCase):
    def small_settings(self, **overrides):
        values = {
            "html_ttl_seconds": 60,
            "html_max_age_seconds": 100,
            "html_max_bytes": 10_000,
            "extract_max_bytes": 10_000,
            "sweep_interval_seconds": 100,
        }
        values.update(overrides)
        return CacheSettings(**values)

    def test_invalid_upstream_headers_identify_the_setting_without_sending_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, patch("server.upstream.UpstreamClient.get") as fetch:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            cookie = "synthetic=" + "x" * 502 + "…"
            library = LocalLibrary(manager, env={"NH_COOKIE": cookie}, cache_autostart=False)
            with self.assertRaisesRegex(UpstreamHeaderError, r"auth\.cookie .*U\+2026 at character 513") as caught:
                library._fetch_nhentai("/")
            self.assertNotIn("synthetic=", str(caught.exception))

            library.env["NH_USER_AGENT"] = "Browser …"
            with self.assertRaisesRegex(UpstreamHeaderError, r"auth\.user_agent .*U\+2026 at character 9"):
                library._fetch_cdn_image("galleries/1/1.png", 1)
            fetch.assert_not_called()

    def test_rewrite_links_preserves_cdn_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = LocalLibrary(manager, cache_autostart=False)

            html = (
                "<html><head></head><body>"
                '<a href="/g/123456/">gallery</a>'
                '<a href="https://nhentai.net/artist/example/">artist</a>'
                '<img src="https://t1.nhentai.net/galleries/999/cover.jpg">'
                "</body></html>"
            )

            rewritten = library.rewrite_html(html)

            self.assertIn('href="/g/123456/"', rewritten)
            self.assertIn('href="/artist/example/"', rewritten)
            self.assertIn('src="https://t1.nhentai.net/galleries/999/cover.jpg"', rewritten)
            self.assertIn('href="/downloads/"', rewritten)
            self.assertNotIn("/_nh-local/assets/local.js", rewritten)

    def test_rewrite_makes_svelte_assets_root_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = LocalLibrary(manager, cache_autostart=False)
            source = (
                '<html><head><link href="./_app/immutable/app.css">'
                '<script>import("../../_app/immutable/app.js")</script></head></html>'
            )

            rendered = library.rewrite_html(source)

            self.assertIn('href="/_app/immutable/app.css"', rendered)
            self.assertIn('import("/_app/immutable/app.js")', rendered)

    def test_proxy_surfaces_upstream_canonical_redirect(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(
                manager,
                {"/search/?q=test": ("<html></html>", "/search?q=test")},
            )

            with self.assertRaises(LocalRedirect) as caught:
                library.proxy_html("/search/?q=test")

            self.assertEqual(caught.exception.location, "/search?q=test")

    def test_random_redirect_is_never_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(manager, {"/random/": ("<html></html>", "/g/123456/")})

            for _ in range(2):
                with self.assertRaises(LocalRedirect) as caught:
                    library.proxy_html("/random/")
                self.assertTrue(caught.exception.no_store)

            self.assertEqual(library.fetches, ["/random/", "/random/"])

    def test_public_api_allowlist_blocks_write_and_account_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(manager, {})

            self.assertTrue(library.is_public_api_path("/api/v2/search"))
            self.assertTrue(library.is_public_api_path("/api/v2/galleries/123456/comments"))
            self.assertTrue(library.is_public_api_path("/api/v2/taxonomy/12/edits"))
            self.assertFalse(library.is_public_api_path("/api/v2/favorites"))
            self.assertFalse(library.is_public_api_path("/api/v2/galleries/123456/favorite"))
            self.assertFalse(library.is_public_api_path("/api/v2/moderation/users/1"))

    def test_public_api_cache_and_stale_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            settings = self.small_settings(api_ttl_seconds=1)
            path = "/api/v2/search?query=test"
            response = UpstreamResponse(b'{"result":[]}', "application/json", "utf-8", 200, path)
            library = StubLibrary(manager, {path: response}, settings)

            first = library.public_api_response(path)
            second = library.public_api_response(path)
            cache_path = library.cache.api_path(path)
            old = time.time() - 5
            os.utime(cache_path, (old, old))
            library.responses.clear()
            stale = library.public_api_response(path)

            self.assertEqual(first.data, b'{"result":[]}')
            self.assertEqual(second.data, first.data)
            self.assertEqual(library.fetches, [path, path])
            self.assertTrue(stale.stale)

    def test_zones_api_is_empty_without_upstream_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(manager, {})

            response = library.public_api_response("/api/v2/zones")
            nested_response = library.public_api_response("/api/v2/zones/i")

            self.assertEqual(json.loads(response.data), {"zones": {}})
            self.assertEqual(json.loads(nested_response.data), {"zones": {}})
            self.assertEqual(library.fetches, [])

    def test_rewrite_removes_tracking_script_and_iframe(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = LocalLibrary(manager, cache_autostart=False)
            source = (
                '<html><head><meta http-equiv="delegate-ch" content="https://tsyndicate.com">'
                '<script src="https://static.cloudflareinsights.com/beacon.js"></script></head>'
                '<body><iframe src="https://ads.example"></iframe>'
                '<a href="//tsyndicate.com/ad">Ad</a>'
                '<li class="menu-sign-in"><a href="/login/">Login</a></li></body></html>'
            )

            rendered = library.rewrite_html(source)

            self.assertNotIn("cloudflareinsights", rendered)
            self.assertNotIn("tsyndicate", rendered)
            self.assertNotIn("<iframe", rendered)
            self.assertNotIn('href="/login/"', rendered)

    def test_fresh_html_cache_avoids_second_upstream_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(manager, {"/": "<html><head></head><body>home</body></html>"})

            library.proxy_html("/")
            library.proxy_html("/")

            self.assertEqual(library.fetches, ["/"])

    def test_expired_html_uses_stale_copy_when_refresh_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            settings = CacheSettings(html_ttl_seconds=1, html_max_age_seconds=100, html_max_bytes=10000, extract_max_bytes=10000, sweep_interval_seconds=100)
            library = StubLibrary(manager, {"/": "<html><head></head><body>home</body></html>"}, settings)
            library.proxy_html("/")
            cache_path = library.cache.proxy_path("/")
            old = time.time() - 5
            os.utime(cache_path, (old, old))
            library.responses.clear()

            rendered = library.proxy_html("/")

            self.assertIn("showing cached content", rendered)

    def test_non_public_account_route_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(manager, {})

            with self.assertRaises(PermissionError):
                library.proxy_html("/login/")

    def test_html_cache_enforces_size_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(manager, {}, self.small_settings(html_max_bytes=25))
            first, second, third = [manager.local_cache_root() / "proxy" / f"{name}.html"
                                    for name in ("first", "second", "third")]
            library.cache.write_html(first, "a" * 10)
            library.cache.write_html(second, "b" * 10)
            library.cache.read_html(first)
            library.cache.write_html(third, "c" * 10)
            self.assertTrue(second.exists())
            library.cache.cleanup()

            self.assertFalse(first.exists())
            self.assertFalse(second.exists())
            self.assertTrue(third.exists())

    def test_extract_cache_evicts_oldest_complete_gallery(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(manager, {}, self.small_settings(extract_max_bytes=23, eviction_target_percent=60))
            old_dir = manager.local_extract_dir("111111")
            new_dir = manager.local_extract_dir("222222")
            for directory in (old_dir, new_dir):
                directory.mkdir(parents=True)
                (directory / "1.jpg").write_bytes(b"1234567890")
                (directory / ".complete").write_text("ok")
            old = time.time() - 10
            os.utime(old_dir / ".complete", (old, old))

            library.cache.cleanup()

            self.assertFalse(old_dir.exists())
            self.assertTrue(new_dir.exists())

    def test_preview_cache_removes_expired_files_and_enforces_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(
                manager,
                {},
                self.small_settings(preview_max_age_seconds=2, preview_max_bytes=15),
            )
            expired = manager.local_preview_dir("111111") / "1.jpg"
            current = manager.local_preview_dir("222222") / "1.jpg"
            expired.parent.mkdir(parents=True)
            current.parent.mkdir(parents=True)
            expired.write_bytes(b"old")
            current.write_bytes(b"1234567890")
            old = time.time() - 10
            os.utime(expired, (old, old))

            library.cache.cleanup()

            self.assertFalse(expired.exists())
            self.assertTrue(current.exists())

    def test_gallery_api_reuses_old_cached_html_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            metadata = {"id": 123456, "title": {"pretty": "Cached Title"},
                        "media_id": "999", "images": {"pages": [{"t": "j"}]}}
            source = f"<script>window._gallery = JSON.parse({json.dumps(json.dumps(metadata))});</script>"
            library = StubLibrary(manager, {})
            cache = manager.local_html_dir("123456") / "cover_page.html"
            library.cache.write_html(cache, source)
            catalog = CatalogAPI(library)

            rendered = catalog.detail("123456")
            self.assertEqual(rendered["title"], "Cached Title")
            self.assertEqual(rendered["pages"][0]["image"], "/preview-media/123456/1")
            self.assertEqual(library._preview_metadata("123456")["pages"][0]["path"], "galleries/999/1.jpg")
            self.assertEqual(library.fetches, ["/api/v2/galleries/123456"])

    def test_reader_uses_local_cbz_image_when_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            manager = DownloadManager(storage_dir=storage, autostart=False)
            with zipfile.ZipFile(storage / "123456.cbz", "w") as zf:
                zf.writestr("1.jpg", b"image")
                zf.writestr("2.jpg", b"next")
            library = StubLibrary(manager, {"/g/123456/1/": "remote reader must not be fetched"})

            rendered = CatalogAPI(library).reader("123456", "1")
            media_path = library.media_path("123456", "1.jpg")

            self.assertEqual(rendered["image"], "/media/123456/1.jpg")
            self.assertEqual(rendered["nextImage"], "/media/123456/2.jpg")
            self.assertEqual(rendered["pages"], ["1", "2"])
            self.assertFalse(rendered["preview"])
            self.assertEqual(library.fetches, [])
            self.assertIsNotNone(media_path)
            self.assertEqual(media_path.read_bytes(), b"image")
            self.assertFalse(manager.local_extract_dir("123456").exists())

    def test_local_reader_returns_to_gallery_after_last_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            manager = DownloadManager(storage_dir=storage, autostart=False)
            with zipfile.ZipFile(storage / "123456.cbz", "w") as zf:
                zf.writestr("1.jpg", b"first")
                zf.writestr("2.jpg", b"last")
            library = StubLibrary(manager, {})

            rendered = CatalogAPI(library).reader("123456", "2")

            self.assertEqual(rendered["image"], "/media/123456/2.jpg")
            self.assertEqual(rendered["nextImage"], "")

    def test_reader_without_cbz_never_fetches_per_page_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(manager, {"/g/123456/1/": "remote"})

            with self.assertRaises((OSError, RuntimeError, ValueError)):
                CatalogAPI(library).reader("123456", "1")
            self.assertEqual(library.fetches, ["/api/v2/galleries/123456"])

    def test_undownloaded_reader_uses_cached_metadata_and_preview_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            manager = DownloadManager(storage_dir=storage, autostart=False)
            metadata = {
                "id": 123456,
                "pages": [
                    {"number": 1, "path": "galleries/999/1.webp"},
                    {"number": 2, "path": "galleries/999/2.webp"},
                ],
            }
            response = UpstreamResponse(json.dumps(metadata).encode(), "application/json", "utf-8", 200, "/api/v2/galleries/123456")
            library = PreviewStubLibrary(manager, {"/api/v2/galleries/123456": response})

            rendered = CatalogAPI(library).reader("123456", "1")
            first = library.preview_media_path("123456", "1")
            second = library.preview_media_path("123456", "1")

            self.assertTrue(rendered["preview"])
            self.assertEqual(rendered["image"], "/preview-media/123456/1")
            self.assertEqual(rendered["nextImage"], "/preview-media/123456/2")
            self.assertEqual(first.read_bytes(), b"image-1")
            self.assertEqual(second, first)
            self.assertEqual(library.fetches, ["/api/v2/galleries/123456"])
            self.assertEqual(library.preview_fetches, [("galleries/999/1.webp", 1)])
            self.assertFalse((storage / "123456.cbz").exists())

    def test_reader_preserves_sparse_archive_page_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            with zipfile.ZipFile(storage / "123456.cbz", "w") as zf:
                zf.writestr("01.jpg", b"first")
                zf.writestr("10.jpg", b"last")
            catalog = CatalogAPI(StubLibrary(DownloadManager(storage_dir=storage, autostart=False), {}))
            reader = catalog.reader("123456", "01")
            self.assertEqual(reader["pages"], ["01", "10"])
            self.assertEqual(reader["nextImage"], "/media/123456/10.jpg")
            self.assertEqual(catalog.reader("123456", "5")["image"], "")

    def test_download_catalog_is_newest_first_and_paginated(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            manager = DownloadManager(storage_dir=storage, autostart=False)
            for gallery_id in range(100001, 100053):
                title = f"Title {gallery_id}"
                metadata = {"id": gallery_id, "title": {"pretty": title}}
                source = (
                    '<meta itemprop="name" content="Title 100027">'
                    '<meta itemprop="image" content="https://t1.nhentai.net/galleries/999/cover.webp">'
                    if gallery_id == 100027 else
                    '<meta itemprop="image" content="//t1.nhentai.net/galleries/999/cover.jpg">'
                    f'<script>window._gallery = JSON.parse({json.dumps(json.dumps(metadata))});</script>'
                )
                archive = storage / f"{gallery_id}.cbz"
                with zipfile.ZipFile(archive, "w") as zf:
                    zf.writestr(f"{gallery_id}/cover_page.html", source)
                os.utime(archive, (gallery_id, gallery_id))
            library = StubLibrary(manager, {})

            catalog = CatalogAPI(library)
            first = catalog.catalog({"path": ["/downloads"], "page": ["1"]})
            second = catalog.catalog({"path": ["/downloads"], "page": ["2"]})
            self.assertEqual(len(first["items"]), 50)
            self.assertEqual(first["items"][0]["title"], "Title 100052")
            self.assertEqual(first["items"][0]["thumbnail"], "https://t1.nhentai.net/galleries/999/cover.jpg")
            self.assertEqual(first["pages"], 2)
            self.assertEqual(first["total"], 52)
            self.assertEqual(len(second["items"]), 2)
            self.assertEqual(second["items"][-1]["title"], "Title 100001")
            self.assertEqual(second["page"], 2)

    def test_random_download_catalog_contains_five_unique_galleries(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            manager = DownloadManager(storage_dir=storage, autostart=False)
            for gallery_id in range(200001, 200008):
                with zipfile.ZipFile(storage / f"{gallery_id}.cbz", "w") as zf:
                    zf.writestr(f"{gallery_id}/cover_page.html", "<html></html>")
            library = StubLibrary(manager, {})

            catalog = CatalogAPI(library)
            rendered = catalog.catalog({"path": ["/downloads/random"]})
            self.assertEqual(len({item["id"] for item in rendered["items"]}), 5)
            self.assertEqual(rendered["pages"], 1)
            self.assertTrue(all(item["state"]["downloaded"] for item in rendered["items"]))
            count = lambda limit: len(catalog.catalog({"path": ["/downloads/random"], "limit": [limit]})["items"])
            self.assertEqual(count("3"), 3)
            self.assertEqual(count("0"), 1)
            self.assertEqual(count("invalid"), 5)
            self.assertEqual(count("100"), 7)

    def test_nested_cbz_is_read_without_extracting_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            archive = storage / "123456.cbz"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("123456/1.jpg", b"one")
                zf.writestr("../escape.jpg", b"escape")
                zf.writestr("123456/readme.txt", b"ignored")
            manager = DownloadManager(storage_dir=storage, autostart=False)
            library = StubLibrary(manager, {})

            image = library.page_image_path("123456", "1")

            self.assertEqual(image.read_bytes(), b"one")
            self.assertTrue(archive.exists())
            self.assertFalse((storage / ".nh-local" / "extract").exists())

    def test_library_media_route_streams_cbz_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            manager = DownloadManager(storage_dir=storage, autostart=False)
            with zipfile.ZipFile(storage / "123456.cbz", "w") as zf:
                zf.writestr("1.jpg", b"image")
            library = StubLibrary(manager, {})
            handler = make_library_handler(library, parse_networks(["127.0.0.1/32"]))
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()

            try:
                conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                conn.request("GET", "/media/123456/1.jpg")
                response = conn.getresponse()
                body = response.read()
                conn.close()

                thumbnail_conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                thumbnail_conn.request("GET", "/catalog-thumbnail/123456")
                thumbnail_response = thumbnail_conn.getresponse()
                thumbnail_body = thumbnail_response.read()
                thumbnail_conn.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)

            self.assertEqual(response.status, 200)
            self.assertEqual(body, b"image")
            self.assertEqual(response.getheader("Cache-Control"), "private, max-age=3600")
            self.assertEqual(thumbnail_response.status, 200)
            self.assertEqual(thumbnail_body, b"image")
            self.assertEqual(thumbnail_response.getheader("Cache-Control"), "private, max-age=3600")

    def test_library_same_origin_status_api_and_unknown_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            (storage / "123456.cbz").write_bytes(b"ready")
            manager = DownloadManager(storage_dir=storage, autostart=False)
            library = StubLibrary(manager, {})
            handler = make_library_handler(library, parse_networks(["127.0.0.1/32"]))
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                payload = json.dumps({"ids": ["123456", "654321"]}).encode()
                conn.request(
                    "POST",
                    "/_nh-local/api/galleries/status",
                    body=payload,
                    headers={"Content-Type": "application/json"},
                )
                response = conn.getresponse()
                body = json.loads(response.read())
                conn.close()
                conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                taxonomy_payload = json.dumps({
                    "taxonomies": [{"type": "artist", "slug": "alice"}],
                }).encode()
                conn.request(
                    "POST",
                    "/_nh-local/api/taxonomies/counts",
                    body=taxonomy_payload,
                    headers={"Content-Type": "application/json"},
                )
                taxonomy_response = conn.getresponse()
                taxonomy_body = json.loads(taxonomy_response.read())
                conn.close()
                conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                conn.request("GET", "/_nh-local/app/assets/missing.js")
                asset_response = conn.getresponse()
                asset = asset_response.read()
                conn.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)

            self.assertEqual(response.status, 200)
            self.assertTrue(body["galleries"]["123456"]["downloaded"])
            self.assertEqual(taxonomy_response.status, 200)
            self.assertEqual(taxonomy_body["counts"], {"artist/alice": 0})
            self.assertEqual(asset_response.status, 404)
            self.assertIn(b"not found", asset)

    def test_library_download_catalog_routes_and_random_no_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            manager = DownloadManager(storage_dir=storage, autostart=False)
            for gallery_id in range(300001, 300008):
                with zipfile.ZipFile(storage / f"{gallery_id}.cbz", "w") as zf:
                    zf.writestr(f"{gallery_id}/cover_page.html", "<html></html>")
            library = StubLibrary(manager, {})
            handler = make_library_handler(library, parse_networks(["127.0.0.1/32"]))
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                conn.request("GET", "/_nh-local/api/catalog?path=/downloads/&page=1")
                downloads = conn.getresponse()
                downloads_body = downloads.read().decode()
                conn.close()
                conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                conn.request("GET", "/_nh-local/api/catalog?path=/downloads/random/")
                random_response = conn.getresponse()
                random_body = random_response.read().decode()
                conn.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)

            self.assertEqual(downloads.status, 200)
            self.assertEqual(downloads.getheader("Cache-Control"), "no-store")
            self.assertEqual(len(json.loads(downloads_body)["items"]), 7)
            self.assertEqual(random_response.status, 200)
            self.assertEqual(random_response.getheader("Cache-Control"), "no-store")
            self.assertEqual(len(json.loads(random_body)["items"]), 5)

    def test_library_base_path_routes_assets_html_api_and_redirects(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = StubLibrary(manager, {})
            dist = Path(tmp) / "dist"
            (dist / "assets").mkdir(parents=True)
            (dist / "index.html").write_text(
                '<meta name="nh-base-path" content="__NH_BASE_PATH__">'
                '<link rel="icon" href="__NH_BASE_PATH__/logo.png">'
                '<script type="module" src="./assets/test-123.js"></script>'
            )
            (dist / "assets/test-123.js").write_bytes(b"export default 123")
            custom_logo = Path(tmp) / "logo.png"
            handler = make_library_handler(library, parse_networks(["127.0.0.1/32"]), base_path="/nh",
                                           frontend_dist=dist, brand_logo=custom_logo)
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()

            def request(method, path, body=None, headers=None):
                conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                conn.request(method, path, body=body, headers=headers or {})
                response = conn.getresponse()
                payload = response.read()
                conn.close()
                return response, payload

            try:
                outside, _ = request("GET", "/")
                home, home_body = request("GET", "/nh/")
                asset, asset_body = request("GET", "/nh/_nh-local/app/assets/test-123.js")
                default_logo, default_logo_body = request("GET", "/nh/logo.png")
                custom_logo.write_bytes(b"synthetic custom logo")
                brand_logo, brand_logo_body = request("GET", "/nh/logo.png")
                legacy_logo, legacy_logo_body = request("GET", "/nh/logo.svg")
                legacy_favicon, legacy_favicon_body = request("GET", "/nh/favicon.ico")
                api_payload = json.dumps({"ids": ["123456"]}).encode()
                api, _ = request(
                    "POST",
                    "/nh/_nh-local/api/galleries/status",
                    body=api_payload,
                    headers={"Content-Type": "application/json"},
                )
                redirect, _ = request("GET", "/nh/downloads/g/123456/2/?q=test")
                unknown, _ = request("GET", "/nh/_nh-local/api/unknown")
                missing, _ = request("GET", "/nh/media/123456/no.jpg")
                info, _ = request("GET", "/nh/info/")
                community, _ = request("GET", "/nh/community/")
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)

            rendered = home_body.decode()
            self.assertEqual(outside.status, 404)
            self.assertEqual(home.status, 200)
            self.assertIn('content="/nh"', rendered)
            self.assertIn('href="/nh/logo.png"', rendered)
            self.assertIn('src="/nh/_nh-local/app/assets/test-123.js"', rendered)
            self.assertEqual(home.getheader("Cache-Control"), "no-cache")
            self.assertEqual(asset.status, 200)
            self.assertIn("javascript", asset.getheader("Content-Type"))
            self.assertIn("immutable", asset.getheader("Cache-Control"))
            self.assertEqual(asset_body, b"export default 123")
            self.assertEqual(unknown.status, 404)
            self.assertEqual(missing.status, 404)
            self.assertEqual(info.status, 404)
            self.assertEqual(community.status, 404)
            self.assertEqual(default_logo.status, 200)
            self.assertEqual(default_logo.getheader("Content-Type"), "image/svg+xml")
            self.assertEqual(default_logo_body, DEFAULT_LOGO_PATH.read_bytes())
            expected_logo = b"synthetic custom logo"
            for response, body in (
                (brand_logo, brand_logo_body),
                (legacy_logo, legacy_logo_body),
                (legacy_favicon, legacy_favicon_body),
            ):
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type"), "image/png")
                self.assertEqual(response.getheader("Cache-Control"), "public, max-age=3600")
                self.assertEqual(body, expected_logo)
            self.assertEqual(api.status, 200)
            self.assertEqual(redirect.status, 302)
            self.assertEqual(redirect.getheader("Location"), "/nh/g/123456/2/?q=test")


if __name__ == "__main__":
    unittest.main()
