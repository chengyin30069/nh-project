import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from server.catalog_api import CatalogAPI, UpstreamListing
from server.nh_server import DownloadManager, LocalLibrary, ProxyResponse, make_library_handler, parse_networks


class StructuredCatalogTests(unittest.TestCase):
    def test_remote_cards_use_structured_fields_and_counted_taxonomies(self):
        listing = UpstreamListing(
            '<script>readSecret()</script><h2>Popular Now</h2>'
            '<div class="gallery lang-cn"><a class="cover" href="https://nhentai.net/g/9/">'
            '<img data-src="//t1.nhentai.net/cover.png"><div class="caption">🇨🇳 A &amp; B</div></a></div>'
            '<h2>New Uploads</h2><div class="gallery lang-ja"><a class="cover" href="/g/9/">'
            '<img src="https://other.test/bad.jpg" alt="Book"></a></div>'
            '<a href="/tag/field-notes/">Field notes <span class="count" title="1,250 galleries">1.3K</span></a>'
            '<a href="/?page=20">Last</a>', '/',
        )
        self.assertEqual(list(listing.cards), [("popular", "9"), ("", "9")])
        self.assertEqual(listing.cards["popular", "9"]["title"], "A & B")
        self.assertEqual(listing.cards["popular", "9"]["languages"], ["chinese"])
        self.assertEqual(listing.cards["popular", "9"]["thumbnail"], "https://t1.nhentai.net/cover.png")
        self.assertEqual(listing.cards["", "9"]["thumbnail"], "")
        self.assertEqual(listing.taxonomies["tag", "field-notes"]["count"], 1250)
        self.assertEqual(listing.pages, 20)

    def test_real_upstream_language_classes_include_english_and_japanese(self):
        listing = UpstreamListing(
            '<div class="gallery lang-gb"><a href="/g/1/" class="cover">One</a></div>'
            '<a href="/g/2/" class="cover lang-jp">Two</a>', '/'
        )
        self.assertEqual(listing.cards["", "1"]["languages"], ["english"])
        self.assertEqual(listing.cards["", "2"]["languages"], ["japanese"])

    def test_upstream_settings_reject_cross_origin_and_update_runtime_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), env={"NH_COOKIE": "old=1"}, autostart=False)
            library = LocalLibrary(manager, env=manager.env, cache_autostart=False)
            handler = make_library_handler(library, parse_networks(["127.0.0.1/32"]), base_path="/nh")
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                worker = threading.Thread(target=server.serve_forever)
                worker.start()
                try:
                    def update(origin, cookie):
                        with_headers = {"Content-Type": "application/json", "Origin": origin}
                        connection = HTTPConnection("127.0.0.1", server.server_port)
                        try:
                            connection.request("POST", "/nh/_nh-local/api/settings/upstream",
                                               json.dumps({"cookie": cookie, "user_agent": "Fixture Browser"}), with_headers)
                            response = connection.getresponse()
                            return response.status, response.read()
                        finally:
                            connection.close()

                    origin = f"http://127.0.0.1:{server.server_port}"
                    self.assertEqual(update("http://untrusted.test", "synthetic=1")[0], 403)
                    self.assertEqual(update(origin, "bad=1\r\nOther: value")[0], 400)
                    self.assertEqual(library._upstream_headers(include_cookie=True), {"Cookie": "old=1"})
                    self.assertEqual(update(origin, "synthetic=1"), (200, b'{"ok": true}'))
                    self.assertEqual(library._upstream_headers(include_cookie=True),
                                     {"User-Agent": "Fixture Browser", "Cookie": "synthetic=1"})
                    self.assertEqual(manager.upstream_auth,
                                     {"NH_COOKIE": "synthetic=1", "NH_USER_AGENT": "Fixture Browser"})
                    library.update_upstream_auth({"cookie": "synthetic=2"})
                    self.assertEqual(library._upstream_headers(include_cookie=False), {"User-Agent": "Fixture Browser"})
                    self.assertEqual(manager.upstream_auth["NH_COOKIE"], "synthetic=2")
                finally:
                    server.shutdown()
                    worker.join()

    def test_upstream_directory_uses_api_sort_keys_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = LocalLibrary(DownloadManager(storage_dir=Path(tmp), autostart=False), cache_autostart=False)
            data = json.dumps({"result": [{"type": "tag", "name": "Field notes", "slug": "field-notes", "count": 123}],
                               "num_pages": 12, "total": 1400}).encode()
            with patch.object(library, "public_api_response", return_value=ProxyResponse(data, "application/json")) as api:
                catalog = CatalogAPI(library)
                directory = catalog.catalog({"path": ["/tags/"], "page": ["2"], "sort": ["count"]})
                self.assertEqual(directory["entries"], [{"name": "Field notes", "slug": "field-notes", "count": 123}])
                self.assertEqual((directory["page"], directory["pages"], directory["total"]), (2, 12, 1400))
                api.assert_called_once_with("/api/v2/tags/tag?sort=popular&page=2")
                result = catalog.catalog({"path": ["/tags/"], "sort": ["name"], "q": ["missing"]})
                self.assertEqual(result["entries"], [])
                self.assertIsNone(result["total"])

    def test_related_cards_read_upstream_titles_and_relative_cdn_thumbnails(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = LocalLibrary(DownloadManager(storage_dir=Path(tmp), autostart=False), cache_autostart=False)
            data = json.dumps({"result": [
                {"id": 10, "media_id": "100", "english_title": "Atlas", "japanese_title": "地図",
                 "thumbnail": "galleries/100/thumb.webp"},
                {"id": 11, "english_title": "", "japanese_title": "山の本", "thumbnail": "galleries/101/thumb.jpg"},
            ]}).encode()
            with patch.object(library, "public_api_response", return_value=ProxyResponse(data, "application/json")):
                first, second = CatalogAPI(library).related("9")["items"]
            self.assertEqual((first["title"], first["secondaryTitle"]), ("Atlas", "地図"))
            self.assertEqual(first["thumbnail"], "https://t1.nhentai.net/galleries/100/thumb.webp")
            self.assertFalse(first["state"]["downloaded"])
            self.assertEqual(second["title"], "山の本")

    def test_concurrent_batch_download_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            (Path(tmp) / "1.cbz").write_bytes(b"fixture")
            barrier = threading.Barrier(2)

            def submit():
                barrier.wait(timeout=2)
                return manager.batch("download", ["1", "2", "2"])["counts"]

            with ThreadPoolExecutor(max_workers=2) as pool:
                first, second = list(pool.map(lambda _: submit(), range(2)))
            self.assertEqual(first["succeeded"] + second["succeeded"], 1)
            self.assertEqual(first["skipped"] + second["skipped"], 3)
            self.assertEqual(manager.queue_snapshot()["counts"]["queued"], 1)

    def test_batch_delete_revalidates_and_keeps_partial_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            manager = DownloadManager(storage_dir=storage, autostart=False)
            for gallery_id in ("1", "2"):
                (storage / f"{gallery_id}.cbz").write_bytes(b"fixture")
            delete = manager.delete_gallery

            def sometimes_fails(gallery_id):
                if gallery_id == "1":
                    raise OSError("fixture error")
                return delete(gallery_id)

            with patch.object(manager, "delete_gallery", side_effect=sometimes_fails):
                result = manager.batch("delete", ["1", "2", "3"])
            self.assertEqual(result["counts"], {"failed": 1, "succeeded": 1, "skipped": 1})
            self.assertEqual(result["results"][0]["id"], "1")
            self.assertTrue(result["results"][0]["state"]["downloaded"])
            self.assertFalse((storage / "2.cbz").exists())
            self.assertTrue((storage / "1.cbz").exists())
