import html
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from server.catalog_api import CatalogAPI
from server.library_db import LibraryDatabase, LibraryIndexer, parse_gallery_metadata
from server.nh_server import DownloadManager, LocalLibrary, restore_library_from_database


def legacy_html(metadata):
    return f'<script>window._gallery = JSON.parse({json.dumps(json.dumps(metadata))});</script>'


def write_gallery(storage: Path, gallery_id: int, metadata=None, *, stamp=None):
    archive = storage / f"{gallery_id}.cbz"
    source = legacy_html(metadata) if metadata is not None else '<meta itemprop="name" content="Fallback title">'
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("cover_page.html", source)
        zf.writestr("1.jpg", b"image")
    if stamp is not None:
        os.utime(archive, (stamp, stamp))
    return archive


class MetadataParserTests(unittest.TestCase):
    def test_parses_legacy_and_sveltekit_gallery_payloads(self):
        metadata = {"id": 123456, "title": {"pretty": "Example"}, "tags": []}
        self.assertEqual(parse_gallery_metadata(legacy_html(metadata), "123456"), metadata)

        envelope = html.escape(json.dumps({"body": json.dumps(metadata)}), quote=False)
        source = (
            '<script type="application/json" data-sveltekit-fetched '
            'data-url="/api/v2/galleries/123456?include=tags">'
            f"{envelope}</script>"
        )
        self.assertEqual(parse_gallery_metadata(source, "123456"), metadata)

    def test_rejects_wrong_gallery_id(self):
        self.assertIsNone(parse_gallery_metadata(legacy_html({"id": 1}), "2"))


class LibraryDatabaseTests(unittest.TestCase):
    def metadata(self, gallery_id, title, artist="alice"):
        types = ("tag", "artist", "character", "parody", "group", "language", "category")
        return {
            "id": gallery_id,
            "media_id": gallery_id + 10,
            "title": {"english": title, "japanese": "猫本", "pretty": f"Pretty {title}"},
            "cover": {"path": f"galleries/{gallery_id}/cover.jpg"},
            "pages": [
                {
                    "number": 1,
                    "path": f"galleries/{gallery_id}/1.jpg",
                    "thumbnail": f"galleries/{gallery_id}/1t.jpg",
                }
            ],
            "tags": [
                {
                    "id": position + 1,
                    "type": kind,
                    "name": artist if kind == "artist" else f"{kind}-name",
                    "slug": artist if kind == "artist" else f"{kind}-slug",
                    "url": f"/{kind}/{artist if kind == 'artist' else f'{kind}-slug'}/",
                    "count": 1000 + position,
                }
                for position, kind in enumerate(types)
            ],
        }

    def test_indexes_all_taxonomy_types_and_partial_titles(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            archive = write_gallery(storage, 123456, self.metadata(123456, "Alpha Beta"))
            database = LibraryDatabase(storage)

            self.assertEqual(database.index_archive(archive), "complete")
            record = database.gallery("123456")
            self.assertEqual({tag["type"] for tag in record["tags"]}, {
                "tag", "artist", "character", "parody", "group", "language", "category"
            })
            self.assertEqual(database.search("pha")[0][0]["id"], "123456")
            self.assertEqual(database.search("猫")[0][0]["id"], "123456")
            self.assertEqual(record["title"], "Alpha Beta")
            self.assertEqual(record["secondary_title"], "猫本")
            self.assertEqual(record["tags"][1]["upstream_count"], 1001)

    def test_search_and_taxonomy_are_id_descending_but_downloads_use_mtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            database = LibraryDatabase(storage)
            newer_download = write_gallery(storage, 100001, self.metadata(100001, "Shared", "alice"), stamp=200)
            higher_id = write_gallery(storage, 200002, self.metadata(200002, "Shared", "alice"), stamp=100)
            database.index_archive(newer_download)
            database.index_archive(higher_id)

            self.assertEqual([item["id"] for item in database.downloaded()[0]], ["100001", "200002"])
            self.assertEqual([item["id"] for item in database.search("Shared")[0]], ["200002", "100001"])
            self.assertEqual([item["id"] for item in database.taxonomy("artist", "alice")[1]], ["200002", "100001"])
            self.assertEqual(database.gallery("200002")["tags"][1]["local_count"], 2)
            self.assertEqual(database.taxonomy_counts([("artist", "alice"), ("tag", "missing")]), {
                "artist/alice": 2,
                "tag/missing": 0,
            })

    def test_newer_metadata_without_upstream_count_does_not_erase_known_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            database = LibraryDatabase(storage)
            counted = self.metadata(100001, "Counted")
            counted["tags"][1]["count"] = 54321
            first = write_gallery(storage, 100001, counted, stamp=100)
            unknown = self.metadata(200002, "Unknown")
            unknown["tags"][1].pop("count")
            second = write_gallery(storage, 200002, unknown, stamp=200)

            database.index_archive(first)
            database.index_archive(second)

            artist = next(tag for tag in database.gallery("200002")["tags"] if tag["type"] == "artist")
            self.assertEqual(artist["upstream_count"], 54321)

    def test_fallback_is_pending_and_delete_cascades(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            archive = write_gallery(storage, 123456)
            database = LibraryDatabase(storage)
            self.assertEqual(database.index_archive(archive), "pending")
            self.assertEqual(database.pending_ids(), ["123456"])
            database.delete_gallery("123456")
            self.assertIsNone(database.gallery("123456"))

    def test_same_taxonomy_slug_with_changed_upstream_id_is_merged_but_source_ids_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            first_metadata = self.metadata(100001, "First")
            second_metadata = self.metadata(200002, "Second")
            second_metadata["tags"][1]["id"] = 999999
            first = write_gallery(storage, 100001, first_metadata)
            second = write_gallery(storage, 200002, second_metadata)
            database = LibraryDatabase(storage)

            database.index_archive(first)
            database.index_archive(second)

            name, records, total = database.taxonomy("artist", "alice")
            self.assertEqual(name, "alice")
            self.assertEqual(total, 2)
            self.assertEqual([item["id"] for item in records], ["200002", "100001"])
            self.assertEqual(
                [tag["id"] for tag in database.gallery("100001")["tags"] if tag["type"] == "artist"],
                [2],
            )
            self.assertEqual(
                [tag["id"] for tag in database.gallery("200002")["tags"] if tag["type"] == "artist"],
                [999999],
            )
            db = sqlite3.connect(database.path)
            try:
                aliases = db.execute(
                    "SELECT upstream_id,canonical_id FROM taxonomy_aliases WHERE taxonomy_type='artist' ORDER BY upstream_id"
                ).fetchall()
            finally:
                db.close()
            self.assertEqual(aliases, [(2, 2), (999999, 2)])

    def test_indexer_continues_after_one_archive_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            first = write_gallery(storage, 200002, self.metadata(200002, "First"))
            second = write_gallery(storage, 100001, self.metadata(100001, "Second"))
            database = LibraryDatabase(storage)
            original = database.index_archive
            attempted = []

            def sometimes_fails(archive, **kwargs):
                attempted.append(archive.stem)
                if archive == first:
                    raise ValueError("fixture failure")
                return original(archive, **kwargs)

            database.index_archive = sometimes_fails
            indexer = LibraryIndexer(database, lambda _gallery_id: {}, autostart=False, request_interval=0)
            indexer.index_now(repair_remote=False)

            self.assertEqual(attempted, ["200002", "100001"])
            self.assertIsNone(database.gallery("200002"))
            self.assertIsNotNone(database.gallery("100001"))

    def test_indexer_recovers_missing_gallery_before_backfilling_existing_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            database = LibraryDatabase(storage)
            existing = write_gallery(storage, 200002, self.metadata(200002, "Existing archive"))
            database.index_archive(existing)
            with database._connect() as db:
                db.execute("DELETE FROM gallery_page_counts")
            missed = write_gallery(storage, 100001, self.metadata(100001, "Missed download"))
            indexer = LibraryIndexer(database, lambda _gallery_id: {}, autostart=False)

            with patch.object(indexer, "_visit", wraps=indexer._visit) as visit:
                indexer.index_now(repair_remote=False)

            self.assertEqual([call.args[0] for call in visit.call_args_list], [missed, existing])
            self.assertEqual(database.gallery("100001")["metadata_status"], "complete")

    def test_local_pages_use_unified_routes_and_no_upstream_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            write_gallery(storage, 123456, self.metadata(123456, "[Alice] Local title [Digital]"))
            manager = DownloadManager(storage_dir=storage, autostart=False)
            library = LocalLibrary(manager, cache_autostart=False)

            api = CatalogAPI(library)
            catalog = api.catalog({"path": ["/downloads/search"], "q": ["Local"]})
            detail = api.detail("123456")
            reader = api.reader("123456", "1")

            self.assertEqual([item["id"] for item in catalog["items"]], ["123456"])
            self.assertEqual(detail["title"], "[Alice] Local title [Digital]")
            self.assertEqual(detail["secondaryTitle"], "猫本")
            artist = next(tag for tag in detail["tags"] if tag["type"] == "artist")
            self.assertEqual((artist["slug"], artist["count"], artist["localCount"]), ("alice", 1001, 1))
            self.assertTrue(detail["pages"][0]["thumbnail"].startswith("/local-thumbnail/123456/1.jpg?v="))
            self.assertEqual(detail["thumbnail"], detail["pages"][0]["thumbnail"])
            self.assertEqual(reader["image"], "/media/123456/1.jpg")
            self.assertTrue(detail["state"]["downloaded"])

    def test_content_thumbnail_is_fetched_from_cdn_once_then_cached(self):
        class ThumbnailLibrary(LocalLibrary):
            def __init__(self, manager):
                super().__init__(manager, cache_autostart=False)
                self.thumbnail_fetches = []

            def _fetch_cdn_thumbnail(self, remote_path, page_number):
                self.thumbnail_fetches.append((remote_path, page_number))
                return b"thumbnail"

        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            write_gallery(storage, 123456, self.metadata(123456, "Preview"))
            manager = DownloadManager(storage_dir=storage, autostart=False)
            library = ThumbnailLibrary(manager)

            first = library.preview_thumbnail_path("123456", "1")
            second = library.preview_thumbnail_path("123456", "1")

            self.assertEqual(first.read_bytes(), b"thumbnail")
            self.assertEqual(second, first)
            self.assertEqual(library.thumbnail_fetches, [("galleries/123456/1t.jpg", 1)])


class DownloadMetadataToleranceTests(unittest.TestCase):
    def test_batch_download_indexes_artist_even_while_background_scan_is_busy(self):
        started = threading.Event()
        release = threading.Event()

        def slow_scan(_indexer, **_kwargs):
            started.set()
            release.wait(timeout=10)

        class FixtureManager(DownloadManager):
            def _run_downloader(self, job):
                folder = self.folder_path(job.gallery_id)
                folder.mkdir()
                metadata = {"id": int(job.gallery_id), "title": {"pretty": "Downloaded metadata"}, "tags": [
                    {"id": 12, "type": "artist", "name": "Alice", "slug": "alice"},
                ]}
                (folder / "cover_page.html").write_text(legacy_html(metadata), encoding="utf-8")
                (folder / "1.jpg").write_bytes(b"image")
                return 0

        with tempfile.TemporaryDirectory() as tmp, patch.object(LibraryIndexer, "index_now", slow_scan):
            manager = FixtureManager(storage_dir=Path(tmp))
            library = LocalLibrary(manager, cache_autostart=False, index_autostart=True)
            try:
                self.assertTrue(started.wait(timeout=3))
                ids = ["123456", "123457"]
                self.assertEqual(manager.batch("download", ids)["counts"]["succeeded"], 2)
                manager.queue.join()
                self.assertFalse(release.is_set())
                self.assertTrue(all(manager.gallery_status(key)["status"] == "succeeded" for key in ids))
                api = CatalogAPI(library)
                for route in ("/downloads/", "/downloads/artist/alice/"):
                    result = api.catalog({"path": [route]})
                    self.assertCountEqual([item["id"] for item in result["items"]], ids)
            finally:
                release.set()
                library.indexer.close()
                manager.close()
                library.cache.close()

    def test_existing_archive_without_metadata_gets_artist_before_success(self):
        class FixtureLibrary(LocalLibrary):
            def _fetch_index_metadata(self, gallery_id):
                return {"id": int(gallery_id), "tags": [
                    {"id": 12, "type": "artist", "name": "Alice", "slug": "alice"},
                ]}

        with tempfile.TemporaryDirectory() as tmp, patch.object(LibraryIndexer, "_loop"):
            storage = Path(tmp)
            write_gallery(storage, 123456)
            manager = DownloadManager(storage_dir=storage, autostart=False)
            library = FixtureLibrary(manager, cache_autostart=False, index_autostart=True)
            try:
                archive = storage / "123456.cbz"
                self.assertEqual(library.database.index_archive(archive), "pending")
                job, _ = manager.submit("123456")
                self.assertEqual(job.status, "succeeded")
                self.assertEqual(library.database.taxonomy("artist", "alice")[2], 1)
                library.indexer._visit(archive, (-1, -1))
                self.assertEqual(library.database.taxonomy("artist", "alice")[2], 1)
            finally:
                library.indexer.close()
                manager.close()
                library.cache.close()

    def test_successful_download_is_immediately_written_to_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "nh"
            fixture = root / "cover_page.html"
            fixture.write_text(
                legacy_html({
                    "id": 123456,
                    "media_id": 999,
                    "title": {"pretty": "Downloaded metadata"},
                    "tags": [{
                        "id": 12, "type": "artist", "name": "Alice", "slug": "alice",
                        "url": "/artist/alice/",
                    }],
                }),
                encoding="utf-8",
            )
            script = root / "downloader.sh"
            script.write_text(
                '#!/bin/sh\nmkdir -p "$NH_FOLDER_PATH/$1"\n'
                'cp "$NH_METADATA_FIXTURE" "$NH_FOLDER_PATH/$1/cover_page.html"\n'
                'printf image > "$NH_FOLDER_PATH/$1/1.jpg"\n',
                encoding="utf-8",
            )
            script.chmod(0o755)
            manager = DownloadManager(
                project_root=root,
                storage_dir=storage,
                env={
                    **os.environ,
                    "NH_FOLDER_PATH": str(storage),
                    "NH_METADATA_FIXTURE": str(fixture),
                },
                downloader_command=[str(script)],
            )
            library = LocalLibrary(manager, cache_autostart=False)

            job, _ = manager.submit("123456")
            manager.queue.join()

            self.assertEqual(manager.get_job(job.job_id).status, "succeeded")
            self.assertEqual(library.database.gallery("123456")["title"], "Downloaded metadata")
            self.assertEqual(library.database.gallery("123456")["metadata_status"], "complete")

    def test_catalog_failure_keeps_archive_and_retry_indexes_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "nh"
            script = root / "downloader.sh"
            script.write_text(
                '#!/bin/sh\nmkdir -p "$NH_FOLDER_PATH/$1"\nprintf image > "$NH_FOLDER_PATH/$1/1.jpg"\n',
                encoding="utf-8",
            )
            script.chmod(0o755)
            manager = DownloadManager(
                project_root=root,
                storage_dir=storage,
                env={**os.environ, "NH_FOLDER_PATH": str(storage)},
                downloader_command=[str(script)],
            )
            manager.archive_ready_callback = lambda _archive: (_ for _ in ()).throw(RuntimeError("metadata failed"))
            job, _ = manager.submit("123456")
            manager.queue.join()

            self.assertEqual(manager.get_job(job.job_id).status, "failed")
            self.assertIn("CBZ saved, but library indexing failed", job.error)
            archive = storage / "123456.cbz"
            stamp = archive.stat().st_mtime_ns

            library = LocalLibrary(manager, cache_autostart=False)
            self.addCleanup(library.cache.close)
            self.addCleanup(manager.close)
            retry, _ = manager.submit("123456")
            self.assertEqual(retry.status, "succeeded")
            self.assertIsNotNone(library.database.gallery("123456"))
            self.assertEqual(archive.stat().st_mtime_ns, stamp)

    def test_restart_finishes_published_archive_index_before_marking_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp)
            with_manager = DownloadManager(storage_dir=storage, persistent=True, autostart=False)
            job, _ = with_manager.submit("123456")
            with_manager._set_status(job, "running")
            write_gallery(storage, 123456, {"id": 123456, "tags": [
                {"id": 12, "type": "artist", "name": "Alice", "slug": "alice"},
            ]})
            with_manager.close()

            manager = DownloadManager(storage_dir=storage, persistent=True, autostart=False)
            library = LocalLibrary(manager, cache_autostart=False)
            try:
                self.assertEqual(manager.get_job(job.job_id).status, "queued")
                self.assertIsNone(library.database.gallery("123456"))
                manager.start()
                manager.queue.join()
                self.assertEqual(manager.get_job(job.job_id).status, "succeeded")
                self.assertEqual(library.database.taxonomy("artist", "alice")[2], 1)
            finally:
                manager.close()
                library.cache.close()


class LibraryRestoreTests(unittest.TestCase):
    def test_restore_redownloads_available_galleries_and_preserves_old_download_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_storage = root / "source"
            target_storage = root / "target"
            source_storage.mkdir()
            old_metadata = {
                "id": 123456,
                "media_id": 111,
                "title": {"pretty": "Old metadata"},
                "tags": [{"id": 2, "type": "artist", "name": "Old", "slug": "old", "url": "/artist/old/"}],
            }
            source_archive = write_gallery(source_storage, 123456, old_metadata, stamp=1234)
            source_database = LibraryDatabase(source_storage)
            source_database.index_archive(source_archive)
            source_database.set_downloaded_at("123456", 4321.0)

            new_metadata = {
                "id": 123456,
                "media_id": 222,
                "title": {"pretty": "Fresh metadata"},
                "tags": [{"id": 3, "type": "artist", "name": "Fresh", "slug": "fresh", "url": "/artist/fresh/"}],
            }
            fixture = root / "fresh.html"
            fixture.write_text(legacy_html(new_metadata), encoding="utf-8")
            script = root / "downloader.sh"
            script.write_text(
                '#!/bin/sh\nmkdir -p "$NH_FOLDER_PATH/$1"\n'
                'cp "$NH_METADATA_FIXTURE" "$NH_FOLDER_PATH/$1/cover_page.html"\n'
                'printf image > "$NH_FOLDER_PATH/$1/1.jpg"\n',
                encoding="utf-8",
            )
            script.chmod(0o755)
            manager = DownloadManager(
                project_root=root,
                storage_dir=target_storage,
                env={
                    **os.environ,
                    "NH_FOLDER_PATH": str(target_storage),
                    "NH_METADATA_FIXTURE": str(fixture),
                },
                downloader_command=[str(script)],
            )
            library = LocalLibrary(manager, cache_autostart=False)
            report_path = root / "report.json"

            report = restore_library_from_database(
                source_database.path, manager, library, report_path=report_path
            )

            restored = library.database.gallery("123456")
            self.assertEqual(report["downloaded"], ["123456"])
            self.assertEqual(report["failed"], [])
            self.assertEqual(restored["title"], "Fresh metadata")
            self.assertEqual(restored["downloaded_at"], 4321.0)
            self.assertEqual(
                [tag["name"] for tag in restored["tags"] if tag["type"] == "artist"], ["Fresh"]
            )
            self.assertTrue((target_storage / "123456.cbz").exists())
            self.assertEqual(json.loads(report_path.read_text())["downloaded"], ["123456"])


if __name__ == "__main__":
    unittest.main()
