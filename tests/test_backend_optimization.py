import json
import sqlite3
import tempfile
import threading
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import httpx

from server.events import EventFeed
from server.library_db import LibraryDatabase, LibraryIndexer
from server.nh_server import DownloadManager, LocalLibrary, UpstreamResponse, make_library_handler, parse_networks
from server.search_index import literal_filter, parse_advanced
from server.upstream import Singleflight, UpstreamClient


def write_archive(storage, number, title):
    archive = storage / f"{number}.cbz"
    metadata = {"id": number, "title": {"english": title, "japanese": "森の地図", "pretty": "島嶼步道"},
                "tags": [{"id": 4, "type": "language", "name": "English", "slug": "english"}]}
    with zipfile.ZipFile(archive, "w") as target:
        target.writestr("cover_page.html", f"<script>window._gallery = JSON.parse({json.dumps(json.dumps(metadata))});</script>")
        for page in range(1, 5):
            target.writestr(f"{page}.jpg", b"test page")
    return archive


class IndexedSearchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.storage = Path(temp.name)
        self.db = LibraryDatabase(self.storage)
        for id_, title in ((1, "Ａｔｌａｓ"), (2, "Field Notes – Atlas"), (3, "Moss 100% Literal_Notes"), (4, "Field Notes Atlas")):
            self.db.index_archive(write_archive(self.storage, id_, title))

    def test_exact_ranking_fuzzy_unicode_and_punctuation(self):
        for query, expected in (("atlas", ["1", "4", "2"]), ("atals", ["4", "2", "1"]),
                                ('"field notes"', ["4", "2"]), ("森の地図", ["4", "3", "2", "1"]),
                                ("島嶼", ["4", "3", "2", "1"]), ("100%", ["3"]), ("l_", ["3"])):
            with self.subTest(query=query):
                self.assertEqual([row["id"] for row in self.db.search(query)[0]], expected)
        with self.db._connect() as db:
            condition, args = literal_filter({"atlas"})
            plan = db.execute("EXPLAIN QUERY PLAN SELECT s.gallery_id FROM gallery_search s WHERE " + condition,
                              args).fetchall()
            self.assertTrue(any("VIRTUAL TABLE INDEX" in row[3] for row in plan))
            self.assertEqual(db.execute("SELECT english FROM gallery_normalized_titles WHERE gallery_id=1").fetchone()[0], "atlas")

    def test_filters_boolean_and_literal_legacy_mode(self):
        text = '(atlas OR moss) AND language:english AND pages>=4 NOT "field notes"'
        self.assertEqual({row["id"] for row in self.db.search(text, advanced=True)[0]}, {"1", "3"})
        self.assertEqual(self.db.search(text)[1], 0)
        for query in ("atlas OR", "NOT (moss", "reading:other", "pages>=bad", "foo:bar"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.db.search(query, advanced=True)
        self.assertEqual(parse_advanced('NOT "AND"'), ("NOT", ("word", "AND", True)))

    def test_legacy_replace_keeps_index_and_downgrade_compatible(self):
        with sqlite3.connect(self.db.path) as old:
            old.execute("UPDATE galleries SET title_english='Updated' WHERE id=1")
            old.execute("INSERT OR REPLACE INTO gallery_search VALUES(1,'updated')")
        self.assertEqual([row["id"] for row in self.db.search("updated")[0]], ["1"])
        self.assertEqual(self.db.search("updated")[0][0]["relevance"], 100)
        with self.db._connect() as db:
            self.assertIsNone(db.execute("SELECT rowid FROM gallery_search_fts WHERE gallery_search_fts MATCH 'atlas' AND rowid=1").fetchone())
        self.db.delete_gallery("1")
        self.assertEqual(self.db.search("updated")[1], 0)
        self.assertEqual(LibraryDatabase(self.storage).search("atlas")[1], 2)


class WorkerAndTransportTests(unittest.TestCase):
    def test_polling_fallback_and_coalesced_notifications(self):
        with tempfile.TemporaryDirectory() as tmp, patch("server.library_db.ArchiveWatch", side_effect=OSError("unsupported")):
            root = Path(tmp)
            db = LibraryDatabase(root)
            indexer = LibraryIndexer(db, lambda _id: {}, poll_interval=.03, autostart=False)
            indexer.start()
            try:
                archive = write_archive(root, 18, "External archive")
                deadline = time.monotonic() + 4
                while db.gallery("18") is None and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertIsNotNone(db.gallery("18"))
                with patch.object(indexer, "wake"):
                    for _ in range(30):
                        indexer.notify("18")
                    with indexer.lock:
                        self.assertEqual(indexer.pending, {"18"})
                archive.unlink()
                deadline = time.monotonic() + 4
                while db.gallery("18") is not None and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertIsNone(db.gallery("18"))
            finally:
                indexer.close()

    def test_pooled_client_safely_handles_redirects_retries_and_limits(self):
        requests = []
        def mock(request):
            requests.append(request)
            if request.url.path == "/redirect":
                return httpx.Response(302, headers={"Location": "https://other.example/secret"}, content=b"")
            if request.url.path == "/retry" and len(requests) == 1:
                return httpx.Response(503, content=b"retry")
            return httpx.Response(200, headers={"Content-Type": "text/plain; charset=utf-8"}, content=b"payload")

        client = UpstreamClient(transport=httpx.MockTransport(mock))
        self.addCleanup(client.close)
        self.assertEqual(client.get("https://nhentai.net/retry", {"Cookie": "cookie"}).data, b"payload")
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0].headers["Cookie"], "cookie")
        with self.assertRaises(PermissionError):
            client.get("https://nhentai.net/redirect", {"Cookie": "cookie"})
        self.assertTrue(all(request.url.host == "nhentai.net" for request in requests))
        with self.assertRaisesRegex(ValueError, "size limit"):
            client.get("https://nhentai.net/large", {}, max_bytes=3)

    def test_concurrent_cache_miss_and_leader_error(self):
        with tempfile.TemporaryDirectory() as temp:
            class Stub(LocalLibrary):
                calls = 0

                def _fetch_nhentai(self, path):
                    self.calls += 1
                    time.sleep(.12)
                    return UpstreamResponse(b"{}", "application/json", "utf-8", 200, path)

            manager = DownloadManager(storage_dir=Path(temp), autostart=False)
            library = Stub(manager, cache_autostart=False)
            try:
                barrier = threading.Barrier(6)

                def call(_index):
                    barrier.wait(timeout=2)
                    return library.public_api_response("/api/v2/galleries/98765").data

                with ThreadPoolExecutor(6) as threads:
                    self.assertEqual(list(threads.map(call, range(6))), [b"{}"] * 6)
                self.assertEqual(library.calls, 1)
            finally:
                library.cache.close()
        flight = Singleflight()
        with self.assertRaises(TimeoutError):
            flight.call("test", lambda: (_ for _ in ()).throw(TimeoutError()))
        self.assertEqual(flight.call("test", lambda: "recovered"), "recovered")


class EventTests(unittest.TestCase):
    def test_overflow_requires_resync(self):
        feed = EventFeed(backlog=2)
        for gallery in ("1", "2", "3"):
            feed.publish("queue", gallery)
        self.assertEqual(feed.wait(0, 0), (3, None))
        self.assertEqual(feed.wait(2, 0), (3, (("queue", "3"),)))
        feed.close()
        self.assertEqual(feed.wait(3, 0), (None, ()))

    def test_prefixed_stream_mutation_capacity_and_reconnect_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DownloadManager(storage_dir=Path(tmp), autostart=False)
            library = LocalLibrary(manager, cache_autostart=False)
            library.events.clients = threading.BoundedSemaphore(1)
            handler = make_library_handler(library, parse_networks(["127.0.0.1/32"]), base_path="/nh")
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            port = server.server_port
            path = "/nh/_nh-local/api/events"

            def read_event(response):
                fields = {}
                while True:
                    line = response.readline().decode().strip()
                    if not line:
                        if "event" in fields:
                            return fields
                        if not line and response.isclosed():
                            self.fail("unexpected stream EOF")
                    elif ":" in line:
                        key, value = line.split(":", 1)
                        fields[key] = value.strip()

            connection = HTTPConnection("127.0.0.1", port, timeout=3)
            limited = HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                self.assertEqual(response.getheader("X-Accel-Buffering"), "no")
                self.assertEqual(read_event(response)["event"], "snapshot")
                limited.request("GET", path)
                self.assertEqual(limited.getresponse().status, 503)
                manager.submit("9")
                update = read_event(response)
                self.assertEqual(update["event"], "delta")
                self.assertEqual(json.loads(update["data"])["galleries"]["9"]["status"], "queued")
                library.events.close()
                response.close()
                connection.close()
                library.events = EventFeed()
                manager.change_callback = library.events.publish
                connection.request("GET", path, headers={"Last-Event-ID": update["id"]})
                response = connection.getresponse()
                snapshot = read_event(response)
                self.assertEqual(snapshot["event"], "snapshot")
                self.assertEqual(json.loads(snapshot["data"])["queue"]["counts"]["queued"], 1)
            finally:
                library.events.close()
                connection.close()
                limited.close()
                server.shutdown()
                server.server_close()
                library.cache.close()
