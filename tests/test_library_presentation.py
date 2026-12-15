import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from server.catalog_api import CatalogAPI, DIRECTORIES
from server.library_db import GALLERY_TYPES, LibraryDatabase
from server.nh_server import DownloadManager, LocalLibrary, make_library_handler, parse_networks
from test_library_db import write_gallery


def tag(kind, name, number=1):
    return {"id": number, "type": kind, "name": name, "slug": name.lower().replace(" ", "-")}


def metadata(number, tags):
    return {"id": number, "title": {"english": "A <safe> title"}, "tags": tags}


class LibraryPresentationTests(unittest.TestCase):
    def test_directory_counts_aliases_search_paging_and_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            db = LibraryDatabase(storage)
            for number in (1, 2):
                # Different upstream IDs for the same slug must count books, not IDs.
                db.index_archive(write_gallery(storage, number, metadata(number, [tag(kind, "Shared", number) for kind in GALLERY_TYPES])))
            db.index_archive(write_gallery(storage, 3, metadata(3, [tag("tag", "Ａlpha Example", 3), tag("tag", "100%_literal", 4)])))
            for kind in GALLERY_TYPES:
                rows, total = db.taxonomy_directory(kind)
                self.assertEqual(rows[0], {"name": "Shared", "slug": "shared", "count": 2})
                self.assertEqual(total, 3 if kind == "tag" else 1)
            self.assertEqual(db.taxonomy_directory("tag", query="ALPHA-example")[1], 1)
            self.assertEqual(db.taxonomy_directory("tag", query="%_")[1], 1)
            self.assertEqual(db.taxonomy_directory("tag", query="missing"), ([], 0))
            self.assertEqual(db.taxonomy_directory("invalid"), ([], 0))
            rows, total = db.taxonomy_directory("tag", sort="name", per_page=1, page=999)
            self.assertEqual(total, 3)
            self.assertEqual(rows[0]["slug"], "shared")
            db.delete_gallery("1")
            self.assertEqual(db.taxonomy_directory("artist")[0][0]["count"], 1)
            db.delete_gallery("2")
            self.assertEqual(db.taxonomy_directory("artist"), ([], 0))

    def test_piped_artist_and_group_names_are_local_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            db = LibraryDatabase(storage)
            first = [tag("artist", "Alice | Ｂob", 1), tag("artist", "Alice", 2),
                     tag("group", "Studio One｜星組", 1), tag("tag", "Left|Right", 1)]
            db.index_archive(write_gallery(storage, 1, metadata(1, first)))
            db.index_archive(write_gallery(storage, 2, metadata(2, [tag("artist", "Bob", 3), tag("group", "星組", 2)])))
            # Existing canonical slugs and archive metadata are still usable after reopening.
            db = LibraryDatabase(storage)
            for kind, slug, expected in (
                ("artist", "alice", ["1"]), ("artist", "bob", ["2", "1"]),
                ("group", "studio-one", ["1"]), ("group", "星組", ["2", "1"]),
            ):
                _, records, total = db.taxonomy(kind, slug)
                self.assertEqual([item["id"] for item in records], expected)
                self.assertEqual(total, len(expected))
                self.assertEqual(db.taxonomy_counts([(kind, slug)])[f"{kind}/{slug}"], len(expected))
            self.assertEqual(db.taxonomy("tag", "left")[2], 0)
            rows, _ = db.taxonomy_directory("artist")
            self.assertEqual({row["slug"]: row["count"] for row in rows}["bob"], 2)
            rows, _ = db.taxonomy_directory("group")
            self.assertEqual({row["slug"]: row["count"] for row in rows}["星組"], 2)
            alice = next(tag for tag in db.gallery("1")["tags"] if tag["slug"] == "alice")
            self.assertEqual(alice["local_count"], 1)

    def test_language_prefixes_in_every_local_catalog_and_missing_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            tags = [tag("language", name, i) for i, name in enumerate(("chinese", "english", "japanese", "translated", "unknown"), 1)]
            write_gallery(storage, 1, metadata(1, tags))
            write_gallery(storage, 2, metadata(2, []))
            library = LocalLibrary(DownloadManager(storage_dir=storage, autostart=False), cache_autostart=False)
            api = CatalogAPI(library)
            for path in ("/downloads", "/downloads/random", "/downloads/search", "/downloads/language/chinese"):
                page = api.catalog({"path": [path], "q": ["safe"]})
                item = next(item for item in page["items"] if item["id"] == "1")
                self.assertEqual(item["languages"], ["chinese", "english", "japanese", "translated", "unknown"])
                self.assertEqual(item["title"], "A <safe> title")
            self.assertEqual(library.database.languages([]), {})
            self.assertNotIn("2", library.database.languages(["1", "2"]))

    def test_directory_http_routes_prefix_empty_and_query_escaping(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            write_gallery(storage, 1, metadata(1, [tag(kind, "Shared") for kind in GALLERY_TYPES]))
            library = LocalLibrary(DownloadManager(storage_dir=storage, autostart=False), cache_autostart=False)
            handler = make_library_handler(library, parse_networks(["127.0.0.1/32"]), base_path="/nh")
            handler.log_message = lambda *_args: None
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                worker = threading.Thread(target=server.serve_forever)
                worker.start()
                try:
                    for directory in DIRECTORIES:
                        address = f"http://127.0.0.1:{server.server_port}/nh/_nh-local/api/catalog"
                        with urlopen(f"{address}?path=/downloads/{directory}/&page=invalid&sort=invalid") as response:
                            data = json.load(response)
                            self.assertEqual(response.headers["Cache-Control"], "no-store")
                        self.assertEqual(data["entries"], [{"name": "Shared", "slug": "shared", "count": 1}])
                        self.assertEqual(data["page"], 1)
                    data = CatalogAPI(library).catalog({"path": ["/downloads/tags"], "q": ["<script>bad</script>"]})
                    self.assertEqual(data["entries"], [])
                    self.assertEqual(data["pages"], 1)
                finally:
                    server.shutdown()
                    worker.join()


if __name__ == "__main__":
    unittest.main()
