import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from server.catalog_api import UpstreamListing
from server.nh_server import DownloadManager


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
