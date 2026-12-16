"""Isolated gallery server for Playwright, with synthetic archives and upstream responses."""

import argparse
import functools
import json
import math
import os
import re
import signal
import struct
import sys
import tempfile
import time
import zipfile
import zlib
from html import escape
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from server.catalog_api import DIRECTORIES
from server.nh_server import DownloadManager, LocalLibrary, UpstreamResponse, make_library_handler, parse_networks

TITLES = (
    "Moss Atlas", "Night Ferry", "Field Notes from the Pacific", "Glass Mountain", "The Long Way North",
    "Morning at the Observatory", "島嶼步道・Island Trails", "まちの記憶・A City Remembered",
    "Cabin in the Cloud Forest", "Wild Geometries", "Coastline Sketches", "Blue Hour",
    "The Archive of Quiet Places", "Beyond the Ridge", "A Study in Copper", "A Map of Unmarked Roads",
)
COLORS = (
    (28, 64, 73), (56, 54, 102), (18, 84, 105), (70, 43, 76),
    (30, 68, 61), (42, 66, 115), (113, 66, 56), (52, 62, 100),
    (87, 55, 84), (29, 78, 94), (104, 64, 47), (42, 57, 104),
)


def chunk(kind, data):
    return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))


@functools.lru_cache(maxsize=64)
def artwork(variant, width=180, height=252):
    color = COLORS[variant % len(COLORS)]
    rows = bytearray()
    shade = 1 + (variant % 5) / 3
    for y in range(height):
        rows.append(0)
        yy = y / height
        for x in range(width):
            xx = x / width
            sun = ((xx - .34 - (variant % 4) * .08) ** 2 + ((yy - .32) * 1.4) ** 2) < .012
            ridge = yy > .58 + .13 * math.sin((xx * 6 + variant) * shade)
            foreground = yy > .75 + .09 * math.cos(xx * 9 + variant)
            border = (x in {8, width - 9} and 8 <= y <= height-9) or (y in {8, height-9} and 8 <= x <= width-9)
            value = (x * 19 + y * 31 + x * y) % 11
            if sun:
                pixel = (224 - value, 185 - value, 139 - value)
            elif border:
                pixel = (167, 178, 183)
            else:
                gain = .70 if foreground else 1.28 if ridge else .85 + yy
                pixel = tuple(min(255, int(channel * gain) + value) for channel in color)
            rows.extend(pixel)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def title(gallery_id):
    if gallery_id == 9:
        return "Moss Atlas"
    if gallery_id == 100:
        return "Coastline Sketches [Uncensored]"
    if gallery_id == 101:
        return "An Almanac of Weather and Other Observations from the Island Coast " * 3
    if gallery_id == 1000:
        return "Cloud Forest Study [無修]"
    return f"{TITLES[gallery_id % len(TITLES)]} · {gallery_id}"


def metadata(gallery_id):
    return {
        "id": gallery_id,
        "title": {"english": title(gallery_id), "japanese": "森の地図" if gallery_id == 9 else ""},
        "cover_url": f"/fixture/{gallery_id}.png",
        "tags": [
            {"id": index, "type": kind, "name": name, "slug": slug, "count": 782,
             "url": f"/{kind}/{slug}/"}
            for index, (kind, name, slug) in enumerate((
                ("artist", "Alice", "alice"), ("language", "Chinese", "chinese"), ("language", "English", "english"),
                ("tag", "Field notes", "field-notes"), ("category", "Illustration", "illustration"),
                ("group", "Studio North", "studio-north"), ("parody", "Moss Atlas", "moss-atlas"),
                ("character", "The naturalist", "the-naturalist"),
            ), 1)
        ],
        "pages": [{"number": n, "path": f"galleries/{gallery_id}/{n}.png",
                   "thumbnail": f"galleries/{gallery_id}/{n}t.png"} for n in range(1, 9)],
    }


def archive_source(gallery_id):
    return f'<script>window._gallery = JSON.parse({json.dumps(json.dumps(metadata(gallery_id)))});</script>'


def page_art(page):
    return artwork(page % 2, 1180 if page % 2 else 1500, 1640 if page % 2 else 910)


class FixtureManager(DownloadManager):
    def _run_downloader(self, job):
        time.sleep(.28)
        if job.gallery_id == "1008":
            return 1
        folder = self.folder_path(job.gallery_id)
        folder.mkdir(exist_ok=True)
        (folder / "cover_page.html").write_text(archive_source(int(job.gallery_id)), encoding="utf-8")
        for page in range(1, 9):
            (folder / f"{page}.png").write_bytes(artwork(int(job.gallery_id) % len(COLORS)))
        return 0

    def delete_gallery(self, gallery_id):
        if gallery_id == "101":
            raise OSError("synthetic delete failure")
        return super().delete_gallery(gallery_id)


class FixtureLibrary(LocalLibrary):
    def _index_for_synchronous_use(self):
        # The fixture pre-builds its snapshot instead of scanning the fixture on every request.
        pass

    def _fetch_nhentai(self, path):
        url = urlsplit(path)
        params = parse_qs(url.query)
        route = url.path.strip("/")
        if match := re.fullmatch(r"fixture/([0-9]+)\.png", route):
            return UpstreamResponse(artwork(int(match[1]) % len(COLORS)), "image/png", "utf-8", 200, path)
        if re.fullmatch(r"api/v2/galleries/[0-9]+/related", route):
            cards = [{"id": number, "english_title": title(number), "japanese_title": "",
                      "thumbnail": f"/fixture/{number}.png", "tag_ids": [3]} for number in (1080, 1081, 1082)]
            data = json.dumps({"result": cards}).encode()
            return UpstreamResponse(data, "application/json", "utf-8", 200, path)
        if match := re.fullmatch(r"api/v2/tags/([^/]+)", route):
            if params.get("sort", [""])[0] not in {"name", "popular"}:
                return UpstreamResponse(b"", "text/html", "utf-8", 400, path)
            tags = [item for item in metadata(9)["tags"] if item["type"] == match[1]]
            data = json.dumps({"result": tags, "num_pages": 1, "total": len(tags)}).encode()
            return UpstreamResponse(data, "application/json", "utf-8", 200, path)
        if match := re.fullmatch(r"api/v2/galleries/([0-9]+)", route):
            data = json.dumps(metadata(int(match[1]))).encode()
            return UpstreamResponse(data, "application/json", "utf-8", 200, path)
        if route == "random":
            return UpstreamResponse(b"", "text/html", "utf-8", 200, "/g/9/")
        if route in DIRECTORIES:
            return UpstreamResponse(b"", "text/html", "utf-8", 400, path)
        else:
            query = params.get("q", [""])[0]
            if query == "error":
                return UpstreamResponse(b"", "text/html", "utf-8", 503, path)
            page = int(params.get("page", ["1"])[0])
            first = 1000 + (page - 1) * 36
            ids = [9, 100, 101, *range(first, first + 33)] if page == 1 else list(range(first, first + 36))
            if query:
                if query == "slow":
                    time.sleep(.8)
                ids = [gallery_id for gallery_id in ids if query.casefold() in title(gallery_id).casefold()]
            def tile(gallery_id):
                language = {9: "gb", 100: "jp"}.get(gallery_id, "cn")
                return (f'<div class="gallery lang-{language}"><a class="cover" href="/g/{gallery_id}/">'
                        f'<img data-src="/fixture/{gallery_id}.png" alt="">'
                        f'<div class="caption">{escape(title(gallery_id))}</div></a></div>')
            cards = "".join(map(tile, ids))
            popular = ''
            if not route and not query and page == 1 and params.get("sort", ["recent"])[0] == "recent":
                popular = '<h2>Popular Now</h2>' + ''.join(map(tile, range(1078, 1084))) + '<h2>New Uploads</h2>'
            links = '' if query else '<nav class="pagination">' + ''.join(
                f'<a href="/{route + "/" if route else ""}?page={number}">{number}</a>' for number in range(1, 4)
            ) + '</nav>'
            source = f'<html><body><main class="index-container">{popular}{cards or "No results found"}{links}</main></body></html>'
        return UpstreamResponse(source.encode(), "text/html", "utf-8", 200, path)

    def _fetch_cdn_image(self, remote_path, page_number):
        return page_art(page_number)

    def _fetch_cdn_thumbnail(self, remote_path, page_number):
        return artwork((page_number + 6) % len(COLORS))


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--base-path", default="/nh")
    parser.add_argument("--large", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        storage = Path(tmp)
        manager = FixtureManager(storage_dir=storage, persistent=True)
        library = FixtureLibrary(manager, cache_autostart=False)
        for gallery_id in (9, 100, 101, *range(2000, 2060)):
            archive = storage / f"{gallery_id}.cbz"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("cover_page.html", archive_source(gallery_id))
                pages = range(1, 9) if gallery_id == 9 else (1,)
                for page in pages:
                    output.writestr(f"{page}.png", page_art(page) if gallery_id == 9 else artwork(gallery_id % len(COLORS)))
            stamp = 4000 - gallery_id if gallery_id < 1000 else gallery_id
            os.utime(archive, (stamp, stamp))
            library.database.index_archive(archive)
        if args.large:
            # Reuse one synthetic archive on disk for each index row while preserving is_file status checks.
            source = storage / "2000.cbz"
            entries = [(n, f"Atlas specimen {n}", "/fixture/2000.png") for n in range(30000, 60000)]
            for number, _, _ in entries:
                (storage / f"{number}.cbz").hardlink_to(source)
            with library.database._connect() as db:
                db.executemany("""INSERT INTO galleries(id,title_english,cover_url,downloaded_at,archive_mtime_ns,
                        archive_size,metadata_status,metadata_source,indexed_at)
                        VALUES(?,?,?,100,0,0,'pending','fixture',0)""", entries)
                db.executemany("INSERT INTO gallery_search(gallery_id,document) VALUES(?,?)",
                               [(number, label.casefold()) for number, label, _ in entries])
        handler = make_library_handler(library, parse_networks(["127.0.0.1/32", "172.16.0.0/12"]), base_path=args.base_path)
        handler.log_message = lambda *_args: None
        with ThreadingHTTPServer((args.host, args.port), handler) as server:
            signal.signal(signal.SIGTERM, lambda *_args: sys.exit(0))
            print(server.server_port, flush=True)
            server.serve_forever()


if __name__ == "__main__":
    run()
