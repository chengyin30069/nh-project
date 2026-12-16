import os
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from server.nh_server import DownloadManager, LocalLibrary


class LibraryStateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.manager = DownloadManager(storage_dir=self.root, autostart=False)
        self.library = LocalLibrary(self.manager, cache_autostart=False)
        self.addCleanup(self.library.cache.close)
        self.state = self.library.state
        with zipfile.ZipFile(self.manager.archive_path("9"), "w") as archive:
            archive.writestr("1.png", b"first")
            archive.writestr("3.png", b"third")
        self.library.database.index_archive(self.manager.archive_path("9"))

    def test_progress_orders_versions_and_survives_archive_deletion(self):
        newer = time.time_ns()
        for version, page in ((newer, "3"), (newer - 1, "1")):
            self.state.update_reading("9", {"page": page, "version": str(version), "title": "Example"})
        self.assertEqual(self.state.reading("9")["progress"]["last_page"], "3")
        self.assertTrue(self.state.reading("9")["progress"]["completed"])
        collection = self.state.update_collection({"action": "create", "name": "Favorites"})["id"]
        self.state.update_collection({"action": "add", "collection": collection, "ids": ["9", "9"]})
        self.assertEqual(self.state.collections({})["items"][0]["count"], 1)
        self.manager.delete_gallery("9")
        self.assertFalse(self.state.history({})["items"][0]["available"])
        self.assertFalse(self.state.collections({}, collection)["items"][0]["available"])
        with self.assertRaises(ValueError):
            self.state.update_collection({"action": "create", "name": "favorites"})

    def test_clear_history_blocks_old_requests_and_keeps_bookmarks(self):
        version = str(time.time_ns())
        self.state.update_reading("9", {"action": "bookmark", "page": "1"})
        self.state.update_reading("9", {"page": "1", "version": version})
        self.state.clear_history({"confirm": True})
        self.state.update_reading("9", {"page": "3", "version": version})
        self.assertEqual(self.state.reading("9"), {"progress": None, "bookmarks": ["1"]})

    def test_migration_is_idempotent_and_backup_restores(self):
        other = LocalLibrary(self.manager, cache_autostart=False)
        self.addCleanup(other.cache.close)
        self.assertEqual(other.state.storage()["books"], 1)
        self.state.update_collection({"action": "create", "name": "Backup test"})
        self.state.maintenance._backup()
        backup, = self.state.backup_dir.glob("*.sqlite3")
        with sqlite3.connect(backup) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT name FROM collections").fetchone()[0], "Backup test")
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual(self.manager.archive_path("9").stat().st_size, self.state.storage()["library_bytes"])

    def test_integrity_is_resumable_and_reports_bad_archives(self):
        archive = self.manager.archive_path("10")
        archive.write_bytes(b"bad zip")
        self.library.database.index_archive(archive)
        run = self.state.maintenance.start({"action": "crc"})["id"]
        self.state.maintenance.worker.join(timeout=5)
        self.assertFalse(self.state.maintenance.worker.is_alive())
        report = self.state.maintenance.list({"run": str(run)})
        self.assertEqual([row["id"] for row in report["items"]], ["9", "10"])
        self.assertIn("missing pages", report["items"][0]["reason"])
        self.assertTrue(archive.exists())


class PersistentQueueTests(unittest.TestCase):
    def test_queued_recovery_interrupted_running_and_cancel_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = DownloadManager(storage_dir=root, persistent=True, autostart=False)
            queued, _ = manager.submit("1")
            running, _ = manager.submit("2")
            manager._set_status(running, "running")
            manager.queued_job_ids.remove(running.job_id)
            self.assertFalse(manager.submit("1")[1])
            manager.close()

            restored = DownloadManager(storage_dir=root, persistent=True, autostart=False)
            try:
                self.assertEqual(restored.get_job(queued.job_id).status, "queued")
                self.assertEqual(restored.get_job(running.job_id).status, "failed")
                self.assertEqual(restored.control(queued.job_id, "cancel")["status"], "cancelled")
                retry = restored.control(queued.job_id, "retry")
                self.assertEqual(retry["status"], "queued")
                self.assertNotEqual(retry["job_id"], queued.job_id)
            finally:
                restored.close()

    def test_cancel_signals_downloader_process_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = DownloadManager(storage_dir=root, persistent=True,
                                      downloader_command=["sh", "-c", "sleep 30 & wait"])
            try:
                job, _ = manager.submit("17")
                end = time.monotonic() + 5
                while manager.process is None and time.monotonic() < end:
                    time.sleep(.01)
                self.assertIsNotNone(manager.process)
                manager.control(job.job_id, "cancel")
                while job.status == "running" and time.monotonic() < end:
                    time.sleep(.01)
                self.assertEqual(job.status, "cancelled")
                self.assertFalse(manager.archive_path("17").exists())
            finally:
                manager.close()
