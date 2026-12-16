import os
import tempfile
import threading
import time
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from server.cache import CacheSettings, LocalCache
from server.catalog_api import CatalogAPI
from server.nh_server import DownloadManager, LocalLibrary


class CacheStorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.storage = Path(tmp.name)
        self.manager = DownloadManager(storage_dir=self.storage, autostart=False)
        self.cache = LocalCache(self.manager, CacheSettings(html_max_bytes=20, preview_max_bytes=20),
                                autostart=False)
        self.addCleanup(self.cache.close)

    def test_overwrite_and_active_lease_until_low(self):
        older = self.cache.root / "preview" / "older"
        newer = older.with_name("newer")
        with patch.object(self.cache, "_walk", side_effect=AssertionError("unexpected scan")):
            self.cache.write_bytes(older, b"x" * 15)
            self.cache.write_bytes(older, b"x" * 13)
            self.assertEqual(self.cache.snapshot()["pools"]["preview"]["bytes"], 13)
            with self.cache.open(older) as (source, *_):
                thread = threading.Thread(target=self.cache.write_bytes, args=(newer, b"y" * 12))
                thread.start()
                thread.join()
                self.cache._pending()
                self.assertTrue(self.cache.snapshot()["pools"]["preview"]["blocked"])
                self.assertEqual(source.read(), b"x" * 13)
                self.assertFalse(newer.exists())
            with patch("server.cache.time.monotonic", return_value=time.monotonic() + 6):
                self.cache._pending()
            self.assertEqual(self.cache.snapshot()["pools"]["preview"]["bytes"], 0)

    def test_eviction_uses_unflushed_lru_and_pool_isolation(self):
        html = self.cache.root / "proxy"
        old, active, new = (html / key for key in ("old", "active", "new"))
        preview = self.cache.root / "preview" / "stay"
        self.cache.write_bytes(preview, b"preview")
        self.cache.write_bytes(active, b"x" * 7)
        self.cache.write_bytes(old, b"x" * 7)
        self.cache.read_bytes(active, 60)
        # Make the write newer than old but older than the in-memory touch.
        with patch("server.cache.time.time", return_value=self.cache.dirty["proxy/active"] - .000001):
            self.cache.write_bytes(new, b"x" * 7)
        self.cache._pending()
        self.assertTrue(active.exists())
        self.assertFalse(old.exists())
        self.assertFalse(new.exists())
        self.assertTrue(preview.exists())

    def test_oversize_orphan_and_no_symlink_traversal(self):
        proxy = self.cache.root / "proxy"
        proxy.mkdir()
        permanent = self.storage / "123.cbz"
        permanent.write_bytes(b"permanent")
        (proxy / "outside").symlink_to(permanent)
        (self.cache.root / "preview").symlink_to(self.storage, target_is_directory=True)
        orphan = proxy / (".ab." + "a" * 32 + ".tmp")
        orphan.write_text("orphan")
        old = time.time() - 90000
        os.utime(orphan, (old, old))
        self.assertFalse(self.cache.write_bytes(proxy / "oversize", b"x" * 21))
        self.assertFalse(self.cache.write_bytes(self.cache.root / "preview" / "123.cbz", b"bad"))
        self.cache.cleanup()
        self.assertFalse(orphan.exists())
        self.assertIsNone(self.cache.read_html(proxy / "outside"))
        self.assertEqual(permanent.read_bytes(), b"permanent")

    def test_reconciles_after_opening_corrupt_index(self):
        proxy = self.cache.root / "proxy"
        proxy.mkdir()
        old = proxy / "old"
        old.write_bytes(b"legacy")
        second = self.storage / "isolated" / ".nh-local"
        second.mkdir(parents=True)
        (second / "proxy").mkdir()
        (second / "proxy" / "legacy").write_bytes(old.read_bytes())
        (second / "cache.sqlite3").write_bytes(b"corrupt")
        cache = LocalCache(DownloadManager(storage_dir=second.parent, autostart=False),
                           CacheSettings(), autostart=False)
        self.addCleanup(cache.close)
        cache.cleanup()
        self.assertEqual(cache.snapshot()["pools"]["html"]["bytes"], 6)
        (second / "proxy" / "legacy").unlink()
        cache.cleanup()
        self.assertEqual(cache.snapshot()["pools"]["html"]["entries"], 0)

    def test_failed_unlink_retains_capacity_until_retry(self):
        path = self.cache.root / "proxy" / "old"
        self.cache.write_bytes(path, b"keep")
        self.cache.request_cleanup("html", clear=True)
        with patch("server.cache.os.unlink", side_effect=PermissionError("test")):
            self.cache._pending()
        self.assertEqual(self.cache.snapshot()["pools"]["html"]["bytes"], 4)
        self.assertTrue(self.cache.snapshot()["pools"]["html"]["blocked"])
        with patch("server.cache.time.monotonic", return_value=time.monotonic() + 6):
            self.cache._pending()
        self.assertFalse(path.exists())

    def test_stored_and_deflated_members_and_revision(self):
        library = LocalLibrary(self.manager, cache_autostart=False)
        self.addCleanup(library.cache.close)
        archive = self.manager.archive_path("9")
        version = None
        for method in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
            next_archive = archive.with_suffix(".tmp")
            with zipfile.ZipFile(next_archive, "w", compression=method) as output:
                output.writestr("z/1.jpg", b"z")
                output.writestr("a/1.jpg", b"a")
                output.writestr("10.png", b"ten")
                output.writestr("../2.jpg", b"unsafe")
            next_archive.replace(archive)
            manifest = library.archives.manifest("9")
            self.assertEqual(manifest.pages, ("1", "1", "10"))
            self.assertEqual(library.media_path("9", "1.jpg").read_bytes(), b"a")
            self.assertEqual(library.media_path("9", "z/1.jpg").read_bytes(), b"z")
            reader = CatalogAPI(library).reader("9", "1", "1")
            self.assertEqual(reader["image"], "/media/9/z%2F1.jpg")
            self.assertEqual(reader["nextImage"], "/media/9/10.png")
            self.assertNotEqual(manifest.images[0].version, version)
            version = manifest.images[0].version
        self.assertFalse(self.manager.local_extract_dir("9").exists())

    def test_local_thumbnail_is_cached_and_invalidated_after_archive_replacement(self):
        library = LocalLibrary(self.manager, cache_autostart=False)
        self.addCleanup(library.cache.close)
        archive = self.manager.archive_path("9")
        previous_url = None
        for method, color in ((zipfile.ZIP_STORED, "red"), (zipfile.ZIP_DEFLATED, "blue")):
            with BytesIO() as png:
                Image.new("RGB", (1320, 880), color).save(png, "PNG")
                page = png.getvalue()
            replacement = archive.with_suffix(".tmp")
            with zipfile.ZipFile(replacement, "w", compression=method) as output:
                output.writestr("a/03.png", page)
            replacement.replace(archive)
            image = library.media_path("9", "03.png")
            self.assertNotEqual(image.thumbnail_url, previous_url)
            previous_url = image.thumbnail_url
            thumbnail = library.local_thumbnail_path("9", "03.png")
            data = thumbnail.read_bytes()
            with Image.open(BytesIO(data)) as rendered:
                self.assertEqual(rendered.format, "WEBP")
                self.assertEqual(rendered.size, (440, 293))
                red, _, blue = rendered.getpixel((10, 10))
                self.assertEqual(red > blue, color == "red")
            with patch.object(library.archives, "open_image", side_effect=AssertionError("cache hit reopened CBZ")):
                self.assertEqual(thumbnail.read_bytes(), data)
            self.assertEqual(image.read_bytes(), page)
        self.assertIsNone(library.local_thumbnail_path("9", "../03.png"))
        self.assertFalse(self.manager.local_extract_dir("9").exists())
