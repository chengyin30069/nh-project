"""Bounded queue persistence and exclusive ownership of a storage directory."""

import fcntl
import json
import os
import sqlite3
from contextlib import closing


class JobStore:
    def __init__(self, root):
        root.mkdir(parents=True, exist_ok=True)
        if root.is_symlink():
            raise ValueError("queue storage root must not be a symlink")
        self.fd = os.open(root / "jobs.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        self.path = root / "jobs.sqlite3"
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if any((root / ("jobs.sqlite3" + suffix)).is_symlink() for suffix in ("", "-wal", "-shm", "-journal")):
                raise ValueError("queue database must not be a symlink")
            with closing(self._connect()) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS jobs (
                        id TEXT PRIMARY KEY, gallery_id TEXT NOT NULL, status TEXT NOT NULL,
                        created_at REAL NOT NULL, finished_at REAL, payload TEXT NOT NULL
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS only_active_job ON jobs(gallery_id)
                    WHERE status IN ('queued','running');
                    CREATE INDEX IF NOT EXISTS job_history ON jobs(finished_at DESC,id DESC);
                    PRAGMA user_version=1;
                """)
        except BaseException:
            self.close()
            raise

    def _connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def close(self):
        os.close(self.fd)

    def records(self):
        with closing(self._connect()) as db:
            return [json.loads(row[0]) for row in db.execute("""
                SELECT payload FROM jobs ORDER BY coalesce(finished_at,created_at),created_at,id
            """)]

    def save(self, job):
        with closing(self._connect()) as db, db:
            db.execute("""INSERT INTO jobs VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                       status=excluded.status, finished_at=excluded.finished_at, payload=excluded.payload""",
                       (job.job_id, job.gallery_id, job.status, job.created_at, job.finished_at, json.dumps(job.to_dict())))
            if job.finished_at is not None:
                db.execute("""DELETE FROM jobs WHERE id IN (
                    SELECT id FROM jobs WHERE finished_at IS NOT NULL ORDER BY finished_at DESC,id DESC LIMIT -1 OFFSET 30
                )""")
