"""Persistent metadata index for downloaded nhentai galleries."""

from __future__ import annotations

import html
import json
import os
import select
import socket
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

try:
    from server.archive import archive_details, cover_html
    from server.watch import ArchiveWatch
    from server.search import normalize, words, load_aliases
    from server.search_index import SearchIndex, escaped, initialize as initialize_search
except ModuleNotFoundError:
    from archive import archive_details, cover_html
    from watch import ArchiveWatch
    from search import normalize, words, load_aliases
    from search_index import SearchIndex, escaped, initialize as initialize_search


GALLERY_TYPES = ("tag", "artist", "character", "parody", "group", "language", "category")
WINDOW_GALLERY_RE = re.compile(r"window\._gallery\s*=\s*JSON\.parse\((?P<value>\"(?:\\.|[^\"\\])*\")\)")
SVELTE_FETCHED_RE = re.compile(
    r"<script(?P<attrs>[^>]*)data-sveltekit-fetched(?P<attrs2>[^>]*)>(?P<body>.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
ARCHIVE_COVER_RE = re.compile(
    r'<meta\s+itemprop=["\']image["\']\s+content=["\'](?P<url>(?://|https://)[^"\']+)["\']',
    re.IGNORECASE,
)
ARCHIVE_TITLE_RE = re.compile(
    r'<meta\s+itemprop=["\']name["\']\s+content=["\'](?P<title>[^"\']+)["\']',
    re.IGNORECASE,
)


TAXONOMY_NAMES = """
WITH RECURSIVE parts(type,id,name,rest) AS (
    SELECT type,id,'',replace(name,'｜','|') || '|'
    FROM taxonomies WHERE type IN ('artist','group') AND instr(replace(name,'｜','|'),'|')>0
    UNION ALL
    SELECT type,id,trim(substr(rest,1,instr(rest,'|')-1)),substr(rest,instr(rest,'|')+1)
    FROM parts WHERE rest<>''
), taxonomy_names(type,id,name,slug,alias) AS (
    SELECT type,id,name,slug,0 FROM taxonomies
    UNION ALL
    SELECT type,id,name,nh_alias_slug(name),1 FROM parts WHERE nh_alias_slug(name)<>''
)
"""


def alias_slug(name: str) -> str:
    return re.sub(r"[^\w]+", "-", normalize(name)).strip("-")


class ClosingConnection(sqlite3.Connection):
    """sqlite3 context manager that also releases its file descriptor."""

    def __exit__(self, exc_type, exc_value, traceback):  # type: ignore[no-untyped-def]
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def parse_gallery_metadata(source: str, expected_id: str | None = None) -> dict[str, object] | None:
    """Extract a gallery API object from legacy or SvelteKit cover HTML."""

    match = WINDOW_GALLERY_RE.search(source)
    if match:
        try:
            value = json.loads(json.loads(match.group("value")))
            if isinstance(value, dict) and (expected_id is None or str(value.get("id")) == expected_id):
                return value
        except (json.JSONDecodeError, TypeError):
            pass

    for match in SVELTE_FETCHED_RE.finditer(source):
        attrs = f"{match.group('attrs')} {match.group('attrs2')}"
        if "/api/v2/galleries/" not in html.unescape(attrs):
            continue
        try:
            envelope = json.loads(html.unescape(match.group("body")))
            body = envelope.get("body") if isinstance(envelope, dict) else None
            value = json.loads(body) if isinstance(body, str) else body
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(value, dict) and (expected_id is None or str(value.get("id")) == expected_id):
            return value
    return None


def fallback_gallery_metadata(source: str, gallery_id: str) -> dict[str, object]:
    """Build a deliberately incomplete record when an archive has no API object."""

    title_match = ARCHIVE_TITLE_RE.search(source)
    cover_match = ARCHIVE_COVER_RE.search(source)
    cover_url = cover_match.group("url") if cover_match else ""
    if cover_url.startswith("//"):
        cover_url = f"https:{cover_url}"
    return {
        "id": int(gallery_id),
        "title": {"pretty": html.unescape(title_match.group("title")) if title_match else f"Gallery {gallery_id}"},
        "cover_url": cover_url,
        "tags": [],
    }


class LibraryDatabase:
    """SQLite-backed catalog containing only galleries with local CBZ files."""

    def __init__(self, storage_dir: Path, *, on_catalog_change: Callable[[], None] | None = None) -> None:
        self.storage_dir = storage_dir
        self.path = storage_dir / ".nh-local" / "library.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self.on_catalog_change = on_catalog_change
        alias_path = Path(os.environ.get("NH_SEARCH_ALIASES_FILE", str(storage_dir / ".nh-local" / "search-aliases.yaml")))
        self.search_aliases = load_aliases(alias_path)
        self.search_index = SearchIndex(self.search_aliases)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5, factory=ClosingConnection)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.create_function("nh_alias_slug", 1, alias_slug, deterministic=True)
        connection.create_function("nh_normalize", 1, normalize, deterministic=True)
        return connection

    def _initialize(self) -> None:
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS galleries (
                    id INTEGER PRIMARY KEY,
                    media_id INTEGER,
                    title_english TEXT NOT NULL DEFAULT '',
                    title_japanese TEXT NOT NULL DEFAULT '',
                    title_pretty TEXT NOT NULL DEFAULT '',
                    cover_url TEXT NOT NULL DEFAULT '',
                    cover_path TEXT NOT NULL DEFAULT '',
                    downloaded_at REAL NOT NULL,
                    archive_mtime_ns INTEGER NOT NULL,
                    archive_size INTEGER NOT NULL,
                    metadata_status TEXT NOT NULL CHECK(metadata_status IN ('complete','pending')),
                    metadata_source TEXT NOT NULL,
                    indexed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS taxonomies (
                    id INTEGER NOT NULL,
                    type TEXT NOT NULL,
                    name TEXT NOT NULL,
                    slug TEXT NOT NULL,
                    upstream_url TEXT NOT NULL DEFAULT '',
                    upstream_count INTEGER NOT NULL DEFAULT -1,
                    upstream_count_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (id, type),
                    UNIQUE (type, slug)
                );
                CREATE TABLE IF NOT EXISTS gallery_taxonomies (
                    gallery_id INTEGER NOT NULL REFERENCES galleries(id) ON DELETE CASCADE,
                    taxonomy_id INTEGER NOT NULL,
                    taxonomy_type TEXT NOT NULL,
                    source_taxonomy_id INTEGER,
                    position INTEGER NOT NULL,
                    PRIMARY KEY (gallery_id, taxonomy_id, taxonomy_type),
                    FOREIGN KEY (taxonomy_id, taxonomy_type) REFERENCES taxonomies(id, type) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS taxonomy_aliases (
                    taxonomy_type TEXT NOT NULL,
                    upstream_id INTEGER NOT NULL,
                    canonical_id INTEGER NOT NULL,
                    PRIMARY KEY (taxonomy_type, upstream_id),
                    FOREIGN KEY (canonical_id, taxonomy_type) REFERENCES taxonomies(id, type) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS gallery_download_order ON galleries(downloaded_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS gallery_taxonomy_lookup ON gallery_taxonomies(taxonomy_type, taxonomy_id, gallery_id DESC);
                CREATE VIRTUAL TABLE IF NOT EXISTS gallery_titles_fts USING fts5(
                    title_english, title_japanese, title_pretty,
                    content='galleries', content_rowid='id', tokenize='trigram'
                );
                CREATE TRIGGER IF NOT EXISTS gallery_titles_insert AFTER INSERT ON galleries BEGIN
                    INSERT INTO gallery_titles_fts(rowid,title_english,title_japanese,title_pretty)
                    VALUES(new.id,new.title_english,new.title_japanese,new.title_pretty);
                END;
                CREATE TRIGGER IF NOT EXISTS gallery_titles_delete AFTER DELETE ON galleries BEGIN
                    INSERT INTO gallery_titles_fts(gallery_titles_fts,rowid,title_english,title_japanese,title_pretty)
                    VALUES('delete',old.id,old.title_english,old.title_japanese,old.title_pretty);
                END;
                CREATE TRIGGER IF NOT EXISTS gallery_titles_update AFTER UPDATE OF title_english,title_japanese,title_pretty ON galleries BEGIN
                    INSERT INTO gallery_titles_fts(gallery_titles_fts,rowid,title_english,title_japanese,title_pretty)
                    VALUES('delete',old.id,old.title_english,old.title_japanese,old.title_pretty);
                    INSERT INTO gallery_titles_fts(rowid,title_english,title_japanese,title_pretty)
                    VALUES(new.id,new.title_english,new.title_japanese,new.title_pretty);
                END;
                """
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(gallery_taxonomies)")}
            if "source_taxonomy_id" not in columns:
                db.execute("ALTER TABLE gallery_taxonomies ADD COLUMN source_taxonomy_id INTEGER")
            db.execute("UPDATE gallery_taxonomies SET source_taxonomy_id=taxonomy_id WHERE source_taxonomy_id IS NULL")
            db.execute(
                """INSERT OR IGNORE INTO taxonomy_aliases(taxonomy_type,upstream_id,canonical_id)
                SELECT type,id,id FROM taxonomies"""
            )
            taxonomy_columns = {row[1] for row in db.execute("PRAGMA table_info(taxonomies)")}
            count_migration = False
            if "upstream_count" not in taxonomy_columns:
                db.execute("ALTER TABLE taxonomies ADD COLUMN upstream_count INTEGER NOT NULL DEFAULT -1")
                count_migration = True
            if "upstream_count_at" not in taxonomy_columns:
                db.execute("ALTER TABLE taxonomies ADD COLUMN upstream_count_at REAL NOT NULL DEFAULT 0")
                count_migration = True
            if count_migration:
                db.execute("UPDATE galleries SET archive_mtime_ns=-1")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS gallery_search (
                    gallery_id INTEGER PRIMARY KEY REFERENCES galleries(id) ON DELETE CASCADE,
                    document TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gallery_search_terms (
                    term TEXT NOT NULL,
                    gallery_id INTEGER NOT NULL REFERENCES galleries(id) ON DELETE CASCADE,
                    PRIMARY KEY(term,gallery_id)
                );
                CREATE INDEX IF NOT EXISTS search_terms_gallery ON gallery_search_terms(gallery_id);
            """)
            initialize_search(db)
            for row in db.execute("SELECT id FROM galleries WHERE id NOT IN (SELECT gallery_id FROM gallery_search)").fetchall():
                self._update_search(db, row[0])

    @staticmethod
    def _update_search(db: sqlite3.Connection, gallery_id: int) -> None:
        row = db.execute("SELECT title_english,title_japanese,title_pretty FROM galleries WHERE id=?", (gallery_id,)).fetchone()
        if row is None:
            return
        fields = list(row)
        for tag in db.execute("""SELECT t.name,t.slug FROM taxonomies t JOIN gallery_taxonomies gt
            ON t.id=gt.taxonomy_id AND t.type=gt.taxonomy_type WHERE gt.gallery_id=?""", (gallery_id,)):
            fields.extend(tag)
        # A newline separates fields so quoted phrases cannot span unrelated metadata.
        document = "\n".join(normalize(value) for value in fields)
        db.execute("INSERT OR REPLACE INTO gallery_search VALUES(?,?)", (gallery_id, document))
        db.execute("DELETE FROM gallery_search_terms WHERE gallery_id=?", (gallery_id,))
        db.executemany("INSERT INTO gallery_search_terms VALUES(?,?)", ((term, gallery_id) for term in words(document)))
        db.execute("""INSERT OR REPLACE INTO gallery_normalized_titles
                     SELECT id,nh_normalize(title_english),nh_normalize(title_japanese),nh_normalize(title_pretty)
                     FROM galleries WHERE id=?""", (gallery_id,))

    @staticmethod
    def archive_source(archive: Path) -> str:
        return cover_html(archive)

    def archive_needs_index(self, archive: Path) -> bool:
        try:
            stat = archive.stat()
        except FileNotFoundError:
            return False
        with self._connect() as db:
            row = db.execute("SELECT archive_mtime_ns,archive_size FROM galleries WHERE id=?", (int(archive.stem),)).fetchone()
        return row is None or row["archive_mtime_ns"] != stat.st_mtime_ns or row["archive_size"] != stat.st_size

    def archive_stamps(self) -> dict[int, tuple[int, int]]:
        with self._connect() as db:
            rows = db.execute("SELECT id,archive_mtime_ns,archive_size FROM galleries").fetchall()
        return {row["id"]: (row["archive_mtime_ns"], row["archive_size"]) for row in rows}

    def index_archive(
        self,
        archive: Path,
        *,
        metadata: dict[str, object] | None = None,
        source_name: str = "archive",
    ) -> str:
        gallery_id = archive.stem
        if not archive.is_file() or not gallery_id.isdigit():
            raise FileNotFoundError(archive)
        info = archive.stat()
        source, count = archive_details(archive, count_pages=True)
        parsed = metadata or parse_gallery_metadata(source, gallery_id)
        complete = parsed is not None
        if parsed is not None:
            parsed = dict(parsed)
            cover_match = ARCHIVE_COVER_RE.search(source)
            if cover_match and not parsed.get("cover_url"):
                cover_url = cover_match.group("url")
                parsed["cover_url"] = f"https:{cover_url}" if cover_url.startswith("//") else cover_url
        else:
            parsed = fallback_gallery_metadata(source, gallery_id)
        if (current := archive.stat()).st_mtime_ns != info.st_mtime_ns or current.st_size != info.st_size:
            raise OSError("archive changed while indexing")
        self.upsert_gallery(archive, parsed, complete=complete, source=source_name if complete else "fallback",
                           page_count=count)
        return "complete" if complete else "pending"

    def set_page_count(self, gallery_id, info, count):
        with self._write_lock, self._connect() as db:
            db.execute("""INSERT OR REPLACE INTO gallery_page_counts SELECT id,?,?,?
                       FROM galleries WHERE id=? AND archive_mtime_ns=? AND archive_size=?""",
                       (count, info.st_mtime_ns, info.st_size, int(gallery_id), info.st_mtime_ns, info.st_size))

    def missing_page_counts(self):
        with self._connect() as db:
            return {row[0] for row in db.execute("""SELECT g.id FROM galleries g
                LEFT JOIN gallery_page_counts p ON p.gallery_id=g.id
                WHERE p.gallery_id IS NULL OR p.archive_mtime_ns!=g.archive_mtime_ns OR p.archive_size!=g.archive_size""")}

    def archive_has_page_count(self, archive):
        with self._connect() as db:
            return db.execute("""SELECT 1 FROM gallery_page_counts p JOIN galleries g ON g.id=p.gallery_id
                              WHERE p.gallery_id=? AND p.archive_mtime_ns=g.archive_mtime_ns AND p.archive_size=g.archive_size""",
                              (int(archive.stem),)).fetchone() is not None

    def upsert_gallery(
        self,
        archive: Path,
        metadata: dict[str, object],
        *,
        complete: bool,
        source: str,
        page_count: int | None = None,
    ) -> None:
        gallery_id = int(archive.stem)
        if str(metadata.get("id")) != str(gallery_id):
            raise ValueError("metadata gallery id does not match archive")
        stat = archive.stat()
        title = metadata.get("title") if isinstance(metadata.get("title"), dict) else {}
        cover = metadata.get("cover") if isinstance(metadata.get("cover"), dict) else {}
        cover_url = str(metadata.get("cover_url") or "")
        cover_path = str(cover.get("path") or "")
        if not cover_url and cover_path:
            cover_url = f"https://t.nhentai.net/{cover_path}"
        tags = metadata.get("tags") if isinstance(metadata.get("tags"), list) else []
        with self._write_lock, self._connect() as db:
            db.execute(
                """INSERT INTO galleries(
                    id,media_id,title_english,title_japanese,title_pretty,cover_url,cover_path,
                    downloaded_at,archive_mtime_ns,archive_size,metadata_status,metadata_source,indexed_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    media_id=excluded.media_id,title_english=excluded.title_english,
                    title_japanese=excluded.title_japanese,title_pretty=excluded.title_pretty,
                    cover_url=excluded.cover_url,cover_path=excluded.cover_path,
                    archive_mtime_ns=excluded.archive_mtime_ns,
                    archive_size=excluded.archive_size,metadata_status=excluded.metadata_status,
                    metadata_source=excluded.metadata_source,indexed_at=excluded.indexed_at""",
                (
                    gallery_id,
                    int(metadata["media_id"]) if str(metadata.get("media_id", "")).isdigit() else None,
                    str(title.get("english") or ""),
                    str(title.get("japanese") or ""),
                    str(title.get("pretty") or title.get("english") or f"Gallery {gallery_id}"),
                    cover_url,
                    cover_path,
                    stat.st_mtime,
                    stat.st_mtime_ns,
                    stat.st_size,
                    "complete" if complete else "pending",
                    source,
                    time.time(),
                ),
            )
            db.execute("DELETE FROM gallery_taxonomies WHERE gallery_id=?", (gallery_id,))
            affected_ids = {gallery_id}
            for position, tag in enumerate(tags):
                if not isinstance(tag, dict) or str(tag.get("type")) not in GALLERY_TYPES:
                    continue
                if not str(tag.get("id", "")).isdigit() or not tag.get("name"):
                    continue
                taxonomy_id = int(tag["id"])
                taxonomy_type = str(tag["type"])
                upstream_url = str(tag.get("url") or "")
                slug = str(tag.get("slug") or "")
                if not slug and upstream_url:
                    parts = [part for part in upstream_url.split("/") if part]
                    slug = parts[1] if len(parts) > 1 else ""
                if not slug:
                    slug = re.sub(r"[^a-z0-9]+", "-", str(tag["name"]).lower()).strip("-")
                changed = db.execute("""SELECT id FROM taxonomies WHERE type=? AND (id=? OR slug=?)
                    AND (name<>? OR slug<>?)""", (taxonomy_type, taxonomy_id, slug, str(tag["name"]), slug)).fetchall()
                for changed_row in changed:
                    affected_ids.update(row[0] for row in db.execute(
                        "SELECT gallery_id FROM gallery_taxonomies WHERE taxonomy_type=? AND taxonomy_id=?",
                        (taxonomy_type, changed_row[0]),
                    ))
                canonical_id = self._resolve_taxonomy(
                    db,
                    taxonomy_id,
                    taxonomy_type,
                    str(tag["name"]),
                    slug,
                    upstream_url,
                    int(tag["count"]) if str(tag.get("count", "")).isdigit() else -1,
                    stat.st_mtime,
                )
                db.execute(
                    """INSERT INTO gallery_taxonomies(
                    gallery_id,taxonomy_id,taxonomy_type,source_taxonomy_id,position
                    ) VALUES(?,?,?,?,?)""",
                    (gallery_id, canonical_id, taxonomy_type, taxonomy_id, position),
                )
            db.execute(
                "DELETE FROM taxonomies WHERE NOT EXISTS (SELECT 1 FROM gallery_taxonomies gt WHERE gt.taxonomy_id=taxonomies.id AND gt.taxonomy_type=taxonomies.type)"
            )
            # Names can be updated on a shared taxonomy; refresh all affected records.
            for affected_id in affected_ids:
                self._update_search(db, affected_id)
            if page_count is not None:
                db.execute("INSERT OR REPLACE INTO gallery_page_counts VALUES(?,?,?,?)",
                           (gallery_id, page_count, stat.st_mtime_ns, stat.st_size))
        if self.on_catalog_change is not None:
            self.on_catalog_change()

    @staticmethod
    def _resolve_taxonomy(
        db: sqlite3.Connection,
        upstream_id: int,
        taxonomy_type: str,
        name: str,
        slug: str,
        upstream_url: str,
        upstream_count: int,
        observed_at: float,
    ) -> int:
        """Resolve unstable upstream IDs to one local category identified by type+slug."""

        slug_row = db.execute(
            "SELECT id FROM taxonomies WHERE type=? AND slug=?", (taxonomy_type, slug)
        ).fetchone()
        id_row = db.execute(
            "SELECT id FROM taxonomies WHERE type=? AND id=?", (taxonomy_type, upstream_id)
        ).fetchone()

        if slug_row is not None:
            canonical_id = int(slug_row["id"])
            if id_row is not None and int(id_row["id"]) != canonical_id:
                old_id = int(id_row["id"])
                db.execute(
                    """INSERT OR IGNORE INTO gallery_taxonomies(
                    gallery_id,taxonomy_id,taxonomy_type,source_taxonomy_id,position
                    ) SELECT gallery_id,?,taxonomy_type,source_taxonomy_id,position
                    FROM gallery_taxonomies WHERE taxonomy_id=? AND taxonomy_type=?""",
                    (canonical_id, old_id, taxonomy_type),
                )
                db.execute(
                    "DELETE FROM gallery_taxonomies WHERE taxonomy_id=? AND taxonomy_type=?",
                    (old_id, taxonomy_type),
                )
                db.execute(
                    "UPDATE taxonomy_aliases SET canonical_id=? WHERE canonical_id=? AND taxonomy_type=?",
                    (canonical_id, old_id, taxonomy_type),
                )
                db.execute("DELETE FROM taxonomies WHERE id=? AND type=?", (old_id, taxonomy_type))
            db.execute(
                """UPDATE taxonomies SET name=?,upstream_url=?,
                upstream_count=CASE WHEN ? >= 0 AND ? >= upstream_count_at THEN ? ELSE upstream_count END,
                upstream_count_at=CASE WHEN ? >= 0 THEN MAX(upstream_count_at,?) ELSE upstream_count_at END
                WHERE id=? AND type=?""",
                (
                    name, upstream_url, upstream_count, observed_at, upstream_count,
                    upstream_count, observed_at, canonical_id, taxonomy_type,
                ),
            )
        elif id_row is not None:
            canonical_id = upstream_id
            db.execute(
                """UPDATE taxonomies SET name=?,slug=?,upstream_url=?,
                upstream_count=CASE WHEN ? >= 0 AND ? >= upstream_count_at THEN ? ELSE upstream_count END,
                upstream_count_at=CASE WHEN ? >= 0 THEN MAX(upstream_count_at,?) ELSE upstream_count_at END
                WHERE id=? AND type=?""",
                (
                    name, slug, upstream_url, upstream_count, observed_at, upstream_count,
                    upstream_count, observed_at, canonical_id, taxonomy_type,
                ),
            )
        else:
            canonical_id = upstream_id
            db.execute(
                """INSERT INTO taxonomies(
                id,type,name,slug,upstream_url,upstream_count,upstream_count_at
                ) VALUES(?,?,?,?,?,?,?)""",
                (canonical_id, taxonomy_type, name, slug, upstream_url, upstream_count, observed_at),
            )

        db.execute(
            """INSERT INTO taxonomy_aliases(taxonomy_type,upstream_id,canonical_id) VALUES(?,?,?)
            ON CONFLICT(taxonomy_type,upstream_id) DO UPDATE SET canonical_id=excluded.canonical_id""",
            (taxonomy_type, upstream_id, canonical_id),
        )
        return canonical_id

    def delete_gallery(self, gallery_id: str) -> None:
        with self._write_lock, self._connect() as db:
            changed = db.execute("DELETE FROM galleries WHERE id=?", (int(gallery_id),)).rowcount
            db.execute(
                "DELETE FROM taxonomies WHERE NOT EXISTS (SELECT 1 FROM gallery_taxonomies gt WHERE gt.taxonomy_id=taxonomies.id AND gt.taxonomy_type=taxonomies.type)"
            )
        if changed and self.on_catalog_change is not None:
            self.on_catalog_change()

    def pending_ids(self) -> list[str]:
        with self._connect() as db:
            rows = db.execute("SELECT id FROM galleries WHERE metadata_status='pending' ORDER BY id DESC").fetchall()
        return [str(row["id"]) for row in rows]

    def reconcile_missing_archives(self) -> None:
        archive_ids = {int(path.stem) for path in self.storage_dir.glob("*.cbz") if path.stem.isdigit()}
        with self._write_lock, self._connect() as db:
            rows = db.execute("SELECT id FROM galleries").fetchall()
            for row in rows:
                if row["id"] not in archive_ids:
                    db.execute("DELETE FROM galleries WHERE id=?", (row["id"],))
            db.execute(
                "DELETE FROM taxonomies WHERE NOT EXISTS (SELECT 1 FROM gallery_taxonomies gt WHERE gt.taxonomy_id=taxonomies.id AND gt.taxonomy_type=taxonomies.type)"
            )

    def gallery(self, gallery_id: str) -> dict[str, object] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM galleries WHERE id=?", (int(gallery_id),)).fetchone()
            if row is None:
                return None
            record = dict(row)
            record["tags"] = [
                dict(item)
                for item in db.execute(
                    TAXONOMY_NAMES + """SELECT COALESCE(gt.source_taxonomy_id,t.id) AS id,t.type,t.name,t.slug,t.upstream_url,
                    t.upstream_count,
                    (SELECT count(DISTINCT totals.gallery_id) FROM taxonomy_names names
                     JOIN gallery_taxonomies totals ON totals.taxonomy_id=names.id AND totals.taxonomy_type=names.type
                     WHERE names.type=t.type AND names.slug=t.slug) AS local_count
                    FROM gallery_taxonomies gt JOIN taxonomies t
                    ON t.id=gt.taxonomy_id AND t.type=gt.taxonomy_type
                    WHERE gt.gallery_id=? ORDER BY gt.position""",
                    (int(gallery_id),),
                )
            ]
        record["id"] = str(record["id"])
        record["title"] = record["title_english"] or record["title_pretty"] or f"Gallery {gallery_id}"
        record["secondary_title"] = record["title_japanese"] or ""
        return record

    def set_downloaded_at(self, gallery_id: str, downloaded_at: float) -> None:
        with self._write_lock, self._connect() as db:
            db.execute("UPDATE galleries SET downloaded_at=? WHERE id=?", (downloaded_at, int(gallery_id)))

    @staticmethod
    def restore_records(source_path: Path) -> list[dict[str, object]]:
        """Read normalized gallery metadata from a previous library database."""

        if not source_path.is_file():
            raise FileNotFoundError(source_path)
        source = sqlite3.connect(f"file:{source_path.resolve()}?mode=ro", uri=True)
        source.row_factory = sqlite3.Row
        try:
            tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            required = {"galleries", "taxonomies", "gallery_taxonomies"}
            if not required.issubset(tables):
                raise ValueError("source database is not a compatible nh-project library.sqlite3")
            relation_columns = {row[1] for row in source.execute("PRAGMA table_info(gallery_taxonomies)")}
            source_id = "COALESCE(gt.source_taxonomy_id,t.id)" if "source_taxonomy_id" in relation_columns else "t.id"
            records: list[dict[str, object]] = []
            for row in source.execute("SELECT * FROM galleries ORDER BY downloaded_at DESC,id DESC"):
                metadata: dict[str, object] = {
                    "id": int(row["id"]),
                    "title": {
                        "english": row["title_english"],
                        "japanese": row["title_japanese"],
                        "pretty": row["title_pretty"],
                    },
                    "cover": {"path": row["cover_path"]},
                    "cover_url": row["cover_url"],
                    "tags": [],
                }
                if row["media_id"] is not None:
                    metadata["media_id"] = int(row["media_id"])
                tags = source.execute(
                    f"""SELECT {source_id} AS source_id,t.type,t.name,t.slug,t.upstream_url
                    FROM gallery_taxonomies gt JOIN taxonomies t
                    ON t.id=gt.taxonomy_id AND t.type=gt.taxonomy_type
                    WHERE gt.gallery_id=? ORDER BY gt.position""",
                    (row["id"],),
                ).fetchall()
                metadata["tags"] = [
                    {
                        "id": int(tag["source_id"]),
                        "type": tag["type"],
                        "name": tag["name"],
                        "slug": tag["slug"],
                        "url": tag["upstream_url"],
                    }
                    for tag in tags
                ]
                records.append(
                    {
                        "id": str(row["id"]),
                        "downloaded_at": float(row["downloaded_at"]),
                        "metadata_status": str(row["metadata_status"]),
                        "metadata": metadata,
                    }
                )
            return records
        finally:
            source.close()

    @staticmethod
    def sort_order(sort: str) -> str:
        return "g.downloaded_at DESC,g.id DESC" if sort == "downloaded" else "g.id DESC"

    def downloaded(self, *, page: int = 1, per_page: int = 25, sort: str = "downloaded") -> tuple[list[dict[str, object]], int]:
        return self._paged(f"SELECT g.* FROM galleries g ORDER BY {self.sort_order(sort)}", (), page, per_page)

    def random(self, limit: int = 5) -> list[dict[str, object]]:
        with self._connect() as db:
            return [self._record(row) for row in db.execute("SELECT * FROM galleries ORDER BY random() LIMIT ?", (limit,))]

    def search(self, query: str, *, page: int = 1, per_page: int = 25, sort: str = "relevance",
               advanced: bool = False) -> tuple[list[dict[str, object]], int]:
        query = query.strip()
        if not query:
            return self.downloaded(page=page, per_page=per_page, sort="id" if sort == "relevance" else sort)
        order = "relevance DESC,g.id DESC" if sort == "relevance" else self.sort_order(sort)
        with self._connect() as db:
            # Use one read snapshot for exact-first spelling, count and results.
            db.execute("BEGIN")
            conditions, args, score, score_args = self.search_index.query(db, query, advanced)
            base = "FROM galleries g JOIN gallery_search s ON s.gallery_id=g.id"
            total = int(db.execute(f"SELECT count(*) {base} WHERE {conditions}", args).fetchone()[0])
            rows = db.execute(
                f"""SELECT g.*,({score}) AS relevance {base}
                  LEFT JOIN gallery_normalized_titles n ON n.gallery_id=g.id
                  WHERE {conditions} ORDER BY {order} LIMIT ? OFFSET ?""",
                (*score_args, *args, per_page, (max(1, page) - 1) * per_page),
            ).fetchall()
        return [self._record(row) for row in rows], total

    _escape_like = staticmethod(escaped)

    def taxonomy(
        self, taxonomy_type: str, slug: str, *, page: int = 1, per_page: int = 25, sort: str = "id"
    ) -> tuple[str | None, list[dict[str, object]], int]:
        if taxonomy_type not in GALLERY_TYPES:
            return None, [], 0
        slugs = (slug, alias_slug(slug) if taxonomy_type in {"artist", "group"} else slug)
        params = (taxonomy_type, *slugs)
        with self._connect() as db:
            taxonomy = db.execute(TAXONOMY_NAMES + """
                SELECT name FROM taxonomy_names WHERE type=? AND slug IN (?,?)
                ORDER BY alias, name LIMIT 1""", params).fetchone()
        if taxonomy is None:
            return None, [], 0
        sql = TAXONOMY_NAMES + """SELECT g.* FROM galleries g WHERE g.id IN (
            SELECT gt.gallery_id FROM taxonomy_names t JOIN gallery_taxonomies gt
            ON gt.taxonomy_type=t.type AND gt.taxonomy_id=t.id WHERE t.type=? AND t.slug IN (?,?)
        )""" + f" ORDER BY {self.sort_order(sort)}"
        records, total = self._paged(sql, params, page, per_page)
        return str(taxonomy["name"]), records, total

    def taxonomy_counts(self, values: list[tuple[str, str]]) -> dict[str, int]:
        unique = list(dict.fromkeys(values))
        if not unique:
            return {}
        placeholders = ",".join("(?,?)" for _ in unique)
        with self._connect() as db:
            rows = db.execute(
                TAXONOMY_NAMES + f""", requested(type,slug) AS (VALUES {placeholders})
                    SELECT r.type,r.slug,count(DISTINCT gt.gallery_id)
                    FROM requested r LEFT JOIN taxonomy_names t ON t.type=r.type AND t.slug=r.slug
                    LEFT JOIN gallery_taxonomies gt ON gt.taxonomy_type=t.type AND gt.taxonomy_id=t.id
                    GROUP BY r.type,r.slug""",
                [value for pair in unique for value in pair],
            )
            return {f"{kind}/{slug}": count for kind, slug, count in rows if kind in GALLERY_TYPES}

    def languages(self, gallery_ids: list[str]) -> dict[str, list[str]]:
        """Fetch only language metadata for a complete catalog page in one query."""
        if not gallery_ids:
            return {}
        result: dict[str, list[str]] = {}
        with self._connect() as db:
            rows = db.execute(
                """SELECT gt.gallery_id,t.slug FROM gallery_taxonomies gt JOIN taxonomies t
                ON t.id=gt.taxonomy_id AND t.type=gt.taxonomy_type
                WHERE t.type='language' AND gt.gallery_id IN ("""
                + ",".join("?" for _ in gallery_ids) + ") ORDER BY gt.position,t.slug",
                gallery_ids,
            )
            for row in rows:
                result.setdefault(str(row["gallery_id"]), []).append(str(row["slug"]))
        return result

    def taxonomy_directory(
        self, taxonomy_type: str, *, query: str = "", sort: str = "count", page: int = 1, per_page: int = 100,
    ) -> tuple[list[dict[str, object]], int]:
        if taxonomy_type not in GALLERY_TYPES:
            return [], 0
        # Normalize with the same Unicode rules as catalog search, without fuzzy expansion.
        term = normalize(query)
        with self._connect() as db:
            db.create_function("nh_normalize", 1, normalize, deterministic=True)
            sql = TAXONOMY_NAMES + """SELECT coalesce(min(CASE WHEN t.alias=0 THEN t.name END),min(t.name)) AS name,
                t.slug,count(DISTINCT gt.gallery_id) AS count
                FROM taxonomy_names t JOIN gallery_taxonomies gt
                ON t.id=gt.taxonomy_id AND t.type=gt.taxonomy_type
                JOIN galleries g ON g.id=gt.gallery_id WHERE t.type=?
                AND (instr(nh_normalize(t.name),?)>0 OR instr(nh_normalize(t.slug),?)>0)
                GROUP BY t.slug"""
            params = (taxonomy_type, term, term)
            total = int(db.execute(f"SELECT count(*) FROM ({sql})", params).fetchone()[0])
            page = min(max(1, page), max(1, (total + per_page - 1) // per_page))
            order = "nh_normalize(name),slug" if sort == "name" else "count DESC,nh_normalize(name),slug"
            rows = db.execute(f"{sql} ORDER BY {order} LIMIT ? OFFSET ?", (*params, per_page, (page - 1) * per_page))
            return [dict(row) for row in rows], total

    def _paged(
        self, sql: str, params: tuple[object, ...], page: int, per_page: int
    ) -> tuple[list[dict[str, object]], int]:
        page = max(1, page)
        with self._connect() as db:
            total = db.execute(f"SELECT count(*) FROM ({sql})", params).fetchone()[0]
            rows = db.execute(f"{sql} LIMIT ? OFFSET ?", (*params, per_page, (page - 1) * per_page)).fetchall()
        return [self._record(row) for row in rows], int(total)

    @staticmethod
    def _record(row: sqlite3.Row) -> dict[str, object]:
        record = dict(row)
        record["id"] = str(record["id"])
        record["title"] = record["title_english"] or record["title_pretty"] or f"Gallery {record['id']}"
        record["secondary_title"] = record["title_japanese"] or ""
        return record


class LibraryIndexer:
    """A single event-driven indexer with bounded notifications and reconciliation."""

    def __init__(
        self,
        database: LibraryDatabase,
        fetch_metadata: Callable[[str], dict[str, object]],
        *,
        autostart: bool = True,
        request_interval: float = 1.0,
        scan_interval: float = 1800,
        poll_interval: float = 300,
        gallery_lock=None,
    ) -> None:
        self.database = database
        self.fetch_metadata = fetch_metadata
        self.request_interval = request_interval
        if scan_interval <= 0 or poll_interval <= 0:
            raise ValueError("archive indexing intervals must be positive")
        self.scan_interval = scan_interval
        self.poll_interval = poll_interval
        self.gallery_lock = gallery_lock
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.pending = set()
        self.full_scan = True
        self.worker = None
        self.reader = self.writer = None
        self.metrics = dict.fromkeys(("full_scans", "archive_stats", "event_ids", "overflows", "repaired"), 0)
        if autostart:
            self.start()

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        self.reader, self.writer = socket.socketpair()
        self.reader.setblocking(False)
        self.writer.setblocking(False)
        self.worker = threading.Thread(target=self._loop, name="nh-library-indexer", daemon=True)
        self.worker.start()

    def wake(self) -> None:
        if self.writer is not None:
            try:
                self.writer.send(b"x")
            except (BlockingIOError, OSError):
                pass

    def notify(self, gallery_id: str) -> None:
        with self.lock:
            if len(self.pending) >= 1024:
                self.metrics["overflows"] += 1
                self.full_scan = True
                self.pending.clear()
            self.pending.add(gallery_id)
        self.wake()

    def close(self):
        self.stop_event.set()
        self.wake()
        if self.worker:
            self.worker.join(timeout=5)
        for descriptor in (self.reader, self.writer):
            if descriptor is not None:
                descriptor.close()

    def _index(self, archive, known_stamp=None, needs_count=False):
        try:
            info = archive.lstat()
            self.metrics["archive_stats"] += 1
        except FileNotFoundError:
            if known_stamp is None:
                self.database.delete_gallery(archive.stem)
            return
        if not archive.is_file() or archive.is_symlink():
            return
        if known_stamp is None:
            changed = self.database.archive_needs_index(archive)
            needs_count = not changed and not self.database.archive_has_page_count(archive)
        else:
            changed = (known_stamp != (info.st_mtime_ns, info.st_size)
                       and self.database.archive_needs_index(archive))
        if changed:
            self.database.index_archive(archive)
        elif needs_count:
            _source, count = archive_details(archive, count_pages=True, read_cover=False)
            if count is not None:
                self.database.set_page_count(archive.stem, info, count)

    def _visit(self, archive, known_stamp=None, needs_count=False):
        try:
            if self.gallery_lock is not None:
                with self.gallery_lock(archive.stem):
                    self._index(archive, known_stamp, needs_count)
            else:
                self._index(archive, known_stamp, needs_count)
        except Exception as exc:
            print(f"library index failed for {archive.stem}: {type(exc).__name__}: {exc}", flush=True)

    def index_now(self, *, repair_remote: bool = True) -> None:
        self.metrics["full_scans"] += 1
        known = self.database.archive_stamps()
        unknown = self.database.missing_page_counts()
        with os.scandir(self.database.storage_dir) as entries:
            paths = [(int(entry.name[:-4]), Path(entry.path)) for entry in entries
                     if re.fullmatch(r"[0-9]{1,18}\.cbz", entry.name) and entry.is_file(follow_symlinks=False)]
        # Recover missing downloads before backfilling page counts for known books.
        for key, archive in sorted(paths, key=lambda item: (item[0] not in known, item[0]), reverse=True):
            if self.stop_event.is_set():
                return
            self._visit(archive, known.pop(key, (-1, -1)), key in unknown)
        for gallery_id in known:
            if self.stop_event.is_set():
                return
            self._visit(self.database.storage_dir / f"{gallery_id}.cbz")
        if repair_remote:
            # The foreground CLI explicitly requests a repair pass.
            while self._repair_batch(limit=32):
                if self.stop_event.is_set():
                    break

    def _repair_batch(self, limit=8):
        with self.database._connect() as db:
            rows = db.execute("""SELECT g.id FROM galleries g LEFT JOIN metadata_repair m ON m.gallery_id=g.id
                WHERE g.metadata_status='pending' AND coalesce(m.retry_at,0)<=? ORDER BY g.id DESC LIMIT ?""",
                              (time.time(), limit)).fetchall()
        for (key,) in rows:
            if self.stop_event.is_set():
                return False
            gallery_id = str(key)
            archive = self.database.storage_dir / f"{gallery_id}.cbz"
            try:
                if not archive.is_file():
                    raise FileNotFoundError(gallery_id)
                metadata = self.fetch_metadata(gallery_id)
                if self.stop_event.is_set():
                    return False
                if self.gallery_lock is not None:
                    with self.gallery_lock(gallery_id):
                        self.database.index_archive(archive, metadata=metadata, source_name="upstream")
                else:
                    self.database.index_archive(archive, metadata=metadata, source_name="upstream")
                with self.database._connect() as db:
                    db.execute("DELETE FROM metadata_repair WHERE gallery_id=?", (key,))
                self.metrics["repaired"] += 1
            except Exception as exc:
                # Record the failure type without request headers or exception bodies.
                with self.database._connect() as db:
                    row = db.execute("SELECT attempts FROM metadata_repair WHERE gallery_id=?", (key,)).fetchone()
                    attempts = min(row[0] + 1 if row else 1, 12)
                    db.execute("INSERT OR REPLACE INTO metadata_repair VALUES(?,?,?,?)",
                               (key, attempts, time.time() + min(3600, 2**attempts * 10), type(exc).__name__))
            if self.stop_event.wait(self.request_interval):
                return False
        return len(rows) == limit

    def _loop(self) -> None:
        watch = None
        next_scan = next_repair = 0
        try:
            while not self.stop_event.is_set():
                now = time.monotonic()
                with self.lock:
                    scan, self.full_scan = self.full_scan or now >= next_scan, False
                    events, self.pending = self.pending, set()
                if scan:
                    if watch is None:
                        try:
                            watch = ArchiveWatch(self.database.storage_dir)
                        except OSError:
                            pass
                    try:
                        self.index_now(repair_remote=False)
                        next_scan = time.monotonic() + (self.scan_interval if watch else self.poll_interval)
                    except (OSError, sqlite3.Error) as exc:
                        print(f"library reconciliation failed: {type(exc).__name__}", flush=True)
                        next_scan = time.monotonic() + 10
                for gallery_id in events:
                    if self.stop_event.is_set():
                        return
                    self.metrics["event_ids"] += 1
                    self._visit(self.database.storage_dir / f"{gallery_id}.cbz")
                if events or now >= next_repair:
                    try:
                        more = self._repair_batch()
                    except (OSError, sqlite3.Error):
                        more = False
                    next_repair = time.monotonic() + (2 if more else 60)
                descriptors = [self.reader]
                if watch is not None:
                    descriptors.append(watch.fd)
                ready, *_ = select.select(descriptors, [], [], max(0, min(next_scan, next_repair) - time.monotonic()))
                if self.reader in ready:
                    try:
                        self.reader.recv(4096)
                    except BlockingIOError:
                        pass
                if watch is not None and watch.fd in ready:
                    try:
                        ids, overflow = watch.read()
                    except OSError:
                        ids, overflow = set(), True
                    if overflow:
                        self.metrics["overflows"] += 1
                        watch.close()
                        watch = None
                        next_scan = 0
                    with self.lock:
                        self.pending.update(ids)
                        if len(self.pending) > 1024:
                            self.pending.clear()
                            self.full_scan = True
        finally:
            if watch is not None:
                watch.close()
