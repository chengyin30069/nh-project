"""Structured catalog data for the browser. Upstream markup is parsed as data."""

from __future__ import annotations

from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

try:
    from server.library_db import GALLERY_TYPES
except ModuleNotFoundError:
    from library_db import GALLERY_TYPES

if TYPE_CHECKING:
    from server.nh_server import LocalLibrary

DIRECTORIES = {
    "tags": "tag", "artists": "artist", "characters": "character", "parodies": "parody",
    "groups": "group", "languages": "language", "categories": "category",
}
PAGE_SIZE = 50
DEFAULT_RANDOM_LIMIT = 5
GALLERY = re.compile(r"/g/([0-9]+)/?")
TAXONOMY = re.compile(r"/(" + "|".join(DIRECTORIES.values()) + r")/([^/]+)/?")
LANGUAGES = {
    "lang-cn": "chinese", "lang-gb": "english", "lang-jp": "japanese",
    "lang-en": "english", "lang-ja": "japanese",
}
FLAG = re.compile(r"^[🇨🇳🇹🇼🇬🇧🇯🇵\s]+")


def page_number(value: str) -> int:
    try:
        return min(1_000_000_000, max(1, int(value)))
    except ValueError:
        return 1


def upstream_path(value: str) -> str:
    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    if url.hostname not in {None, "nhentai.net", "www.nhentai.net"} or url.scheme not in {"", "https", "http"}:
        return ""
    return url.path if url.path.startswith("/") and not url.path.startswith("//") else ""


def cover_url(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("path")
    if not isinstance(value, str):
        return ""
    if relative := re.fullmatch(r"/?(galleries/[0-9]+/[a-zA-Z0-9_.-]+\.(?:jpe?g|png|gif|webp|avif))", value):
        return f"https://t1.nhentai.net/{relative[1]}"
    value = "https:" + value if value.startswith("//") else value
    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    if url.scheme == "https" and url.hostname and url.hostname.endswith(".nhentai.net"):
        return value
    if not url.netloc and not url.scheme and url.path.startswith("/") and not url.path.startswith("//"):
        if Path(url.path).suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"}:
            return value
    return ""


def parse_count(value: str) -> int | None:
    match = re.search(r"([0-9][0-9,.]*)\s*([KkMmBb])?", value)
    if not match:
        return None
    numeral, suffix = match.groups()
    try:
        return int(float(numeral.replace(",", "")) * {None: 1, "k": 1000, "m": 1_000_000, "b": 1_000_000_000}[suffix.lower() if suffix else None])
    except (ValueError, OverflowError):
        return None


class UpstreamListing(HTMLParser):
    """Read gallery covers, taxonomy links, and pagination from server-rendered upstream pages."""

    def __init__(self, source: str, path: str):
        super().__init__()
        self.path = path.rstrip("/") or "/"
        self.cards: dict[tuple[str, str], dict] = {}
        self.taxonomies: dict[tuple[str, str], dict] = {}
        self.pages = 1
        self.anchor: dict | None = None
        self.context = set()
        self.popular = False
        self.in_heading = False
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").split())
        if tag == "div" and "gallery" in classes:
            self.context = classes
        if tag in {"h1", "h2", "h3"}:
            self.in_heading = True
        if tag == "a":
            href = attrs.get("href") or ""
            path = upstream_path(href)
            if path.rstrip("/") == self.path.rstrip("/"):
                params = parse_qs(urlsplit(href).query)
                self.pages = max(self.pages, page_number(params.get("page", ["1"])[0]))
            gallery = GALLERY.fullmatch(path)
            taxonomy = TAXONOMY.fullmatch(path)
            gallery_id = gallery[1] if gallery and ("cover" in classes or "gallery" in self.context) else ""
            self.anchor = {
                "id": gallery_id, "taxonomy": taxonomy.groups() if taxonomy else None,
                "thumb": "", "alt": "", "text": [], "count": None, "in_count": False, "classes": self.context | classes,
            }
        if self.anchor is not None:
            if tag == "img":
                self.anchor["thumb"] = cover_url(attrs.get("data-src") or attrs.get("src"))
                self.anchor["alt"] = attrs.get("alt") or ""
            if "count" in classes or tag == "small":
                self.anchor["in_count"] = True
                self.anchor["count"] = parse_count(attrs.get("title") or "")

    def handle_endtag(self, tag):
        if tag in {"h1", "h2", "h3"}:
            self.in_heading = False
        if tag in {"span", "small"} and self.anchor is not None:
            self.anchor["in_count"] = False
        if tag != "a" or self.anchor is None:
            return
        item, self.anchor = self.anchor, None
        title = " ".join(" ".join(item["text"]).split())
        gallery_id = item["id"]
        if gallery_id:
            section = "popular" if self.popular and self.path == "/" else ""
            self.cards.setdefault((section, gallery_id), {
                "id": gallery_id, "title": FLAG.sub("", title or item["alt"]) or f"Gallery {gallery_id}",
                "thumbnail": item["thumb"], "languages": list(dict.fromkeys(
                    value for key, value in LANGUAGES.items() if key in item["classes"]
                )),
                "section": section,
            })
            self.context = set()
        if item["taxonomy"] and title:
            kind, slug = item["taxonomy"]
            slug = unquote(slug)
            self.taxonomies.setdefault((kind, slug), {
                "type": kind, "slug": slug, "name": title, "count": item["count"],
            })

    def handle_data(self, data):
        if self.in_heading:
            heading = data.strip().casefold()
            if "popular" in heading:
                self.popular = True
            elif any(word in heading for word in ("all galleries", "newest", "latest", "new uploads")):
                self.popular = False
        if self.anchor is not None:
            if self.anchor["in_count"]:
                if self.anchor["count"] is None:
                    self.anchor["count"] = parse_count(data)
            elif data.strip():
                self.anchor["text"].append(data)


def total_pages(total: int, size: int = PAGE_SIZE) -> int:
    return max(1, (total + size - 1) // size)


def selected_sort(sort: str, allowed: set[str], default: str) -> str:
    return sort if sort in allowed else default


class CatalogAPI:
    def __init__(self, library: LocalLibrary):
        self.library = library
        self.manager = library.manager
        self.db = library.database

    def catalog(self, params: dict[str, list[str]]) -> dict:
        path = params.get("path", ["/"])[0].rstrip("/") or "/"
        query = params.get("q", [""])[0].strip()
        sort = params.get("sort", [""])[0]
        page = page_number(params.get("page", ["1"])[0])
        if len(query) > 300 or len(path) > 500 or any(marker in path for marker in "?#\\"):
            raise ValueError("Invalid catalog path or query")
        local = path == "/downloads" or path.startswith("/downloads/")
        advanced = params.get("advanced", ["0"])[0] == "1"
        route = (path.removeprefix("/downloads") or "/") if local else path
        kind = DIRECTORIES.get(route.removeprefix("/"))
        taxonomy = TAXONOMY.fullmatch(route)
        if not (route in {"/", "/search"} or kind or taxonomy or local and route == "/random"):
            raise ValueError("Unknown catalog route")
        if not local:
            if kind:
                return self.remote_directory(kind, query, sort, page)
            return self.remote_catalog(route, query, sort, page)
        self.library._index_for_synchronous_use()
        if kind:
            sort = selected_sort(sort, {"name", "count"}, "count")
            entries, total = self.db.taxonomy_directory(kind, query=query, sort=sort, page=page)
            pages = total_pages(total, 100)
            return {"entries": entries, "items": [], "page": min(page, pages), "pages": pages, "total": total}

        def read(number):
            if route == "/search":
                return self.db.search(query, page=number, per_page=PAGE_SIZE, advanced=advanced,
                                      sort=selected_sort(sort, {"relevance", "downloaded", "id"}, "relevance"))
            if taxonomy:
                _name, records, total = self.db.taxonomy(
                    taxonomy[1], unquote(taxonomy[2]), page=number, per_page=PAGE_SIZE,
                    sort=selected_sort(sort, {"downloaded", "id"}, "id"),
                )
                return records, total
            return self.db.downloaded(page=number, per_page=PAGE_SIZE,
                                      sort=selected_sort(sort, {"downloaded", "id"}, "downloaded"))

        if route == "/random":
            try:
                limit = min(PAGE_SIZE, max(1, int(params.get("limit", [str(DEFAULT_RANDOM_LIMIT)])[0])))
            except ValueError:
                limit = DEFAULT_RANDOM_LIMIT
            records = self.library.random_records(limit)
            total = len(records)
        else:
            records, total = read(page)
        pages = total_pages(total)
        if page > pages and route != "/random":
            records, total = read(pages)
        languages = self.db.languages([record["id"] for record in records])
        cards = [{
            "id": record["id"], "title": record["title"], "secondaryTitle": record["secondary_title"],
            "thumbnail": cover_url(record.get("cover_url")), "languages": languages.get(record["id"], []),
        } for record in records]
        return {"items": self.with_status(cards), "entries": [], "page": min(page, pages), "pages": pages, "total": total}

    def remote_directory(self, kind: str, query: str, sort: str, page: int) -> dict:
        order = "name" if sort == "name" else "popular"

        def read(number: int):
            response = self.library.public_api_response(f"/api/v2/tags/{kind}?sort={order}&page={number}")
            if not 200 <= response.status < 300:
                raise RuntimeError(f"upstream {kind} directory returned HTTP {response.status}")
            payload = json.loads(response.data)
            if not isinstance(payload, dict) or not isinstance(payload.get("result"), list):
                raise RuntimeError(f"upstream {kind} directory response is invalid")
            return payload, response.stale

        payload, stale = read(page)
        pages = max(1, payload["num_pages"])
        if page > pages:
            page = pages
            payload, stale = read(page)
        term = query.casefold()
        entries = [
            {"slug": item["slug"], "name": item["name"], "count": item.get("count")}
            for item in payload["result"]
            if isinstance(item, dict) and isinstance(item.get("slug"), str) and isinstance(item.get("name"), str)
            and (term in item["name"].casefold() or term in item["slug"].casefold())
        ]
        return {"items": [], "entries": entries, "page": page, "pages": pages,
                "total": payload.get("total") if not term else None, "stale": stale}

    def remote_catalog(self, route: str, query: str, sort: str, page: int) -> dict:
        params = {}
        if page > 1:
            params["page"] = page
        if query:
            params["q"] = query
        if sort and sort != "recent":
            params["sort"] = sort
        request = route + ("/" if route != "/" else "")
        if params:
            request += "?" + urlencode(params)
        source, stale = self.library.catalog_source(request)
        listing = UpstreamListing(source, route)
        if re.search(r"no (?:results|galleries|tags)|0 results", source, re.I) is None:
            if not listing.cards and not listing.taxonomies and not re.search(r'pagination|index-container|gallery-container', source, re.I):
                raise RuntimeError("Upstream listing could not be read")
        return {"items": self.with_status(list(listing.cards.values())), "entries": [],
                "page": page, "pages": max(page, listing.pages), "total": None, "stale": stale}

    def with_status(self, cards: list[dict]) -> list[dict]:
        status = self.manager.galleries_status(dict.fromkeys(card["id"] for card in cards))
        return [{**card, "state": status[card["id"]]} for card in cards]

    def detail(self, gallery_id: str) -> dict:
        status = self.manager.gallery_status(gallery_id)
        if status["downloaded"]:
            manifest = self.library.archives.manifest(gallery_id)
            images = manifest.images
            record = self.db.gallery(gallery_id)
            if record is None:
                self.db.index_archive(self.manager.archive_path(gallery_id))
                record = self.db.gallery(gallery_id)
            record = record or {}
            title = record.get("title") or f"Gallery {gallery_id}"
            subtitle = record.get("secondary_title")
            tags = [{**tag, "count": tag.get("upstream_count"), "localCount": tag.get("local_count")}
                    for tag in record.get("tags", [])]
            preview = self.library._detail_preview_metadata(gallery_id, fetch_remote=False)
            available_thumbnails = {str(page.get("number") or index) for index, page in enumerate(preview.get("pages", []), 1)
                                    if isinstance(page, dict)}
            pages = [{
                "number": image.stem,
                "image": image.url,
                "thumbnail": f"/preview-thumbnail/{gallery_id}/{image.stem}" if image.stem in available_thumbnails else "",
                **({"entry": index} if manifest.by_page[image.stem] != index else {}),
            } for index, image in enumerate(images)]
            return {"id": gallery_id, "title": title, "secondaryTitle": subtitle, "tags": tags,
                    "pages": pages, "thumbnail": pages[0]["image"] if pages else "",
                    "pending": record.get("metadata_status") == "pending", "state": status}

        metadata = self.library._preview_metadata(gallery_id)
        titles = metadata.get("title")
        titles = titles if isinstance(titles, dict) else {}
        title = titles.get("english") or titles.get("pretty") or titles.get("japanese") or f"Gallery {gallery_id}"
        tags = {}
        for tag in metadata.get("tags") or []:
            if not isinstance(tag, dict) or tag.get("type") not in GALLERY_TYPES:
                continue
            slug = tag.get("slug") or unquote(str(tag.get("url", "")).rstrip("/").rsplit("/", 1)[-1])
            if slug:
                tags.setdefault((tag["type"], slug), {
                    "type": tag["type"], "slug": slug, "name": tag.get("name") or slug,
                    "count": parse_count(str(tag.get("count", ""))),
                })
        counts = self.db.taxonomy_counts(list(tags))
        for tag in tags.values():
            tag["localCount"] = counts.get(f'{tag["type"]}/{tag["slug"]}', 0)
        pages = [{
            "number": str(index), "image": f"/preview-media/{gallery_id}/{index}",
            "thumbnail": f"/preview-thumbnail/{gallery_id}/{index}",
        } for index in range(1, len(metadata["pages"]) + 1)]
        thumbnail = cover_url(metadata.get("cover") or metadata.get("cover_url"))
        return {"id": gallery_id, "title": title, "secondaryTitle": titles.get("japanese"), "tags": list(tags.values()),
                "pages": pages, "thumbnail": thumbnail or (pages[0]["thumbnail"] if pages else ""), "state": status}

    def related(self, gallery_id: str) -> dict:
        response = self.library.public_api_response(f"/api/v2/galleries/{gallery_id}/related")
        if response.status == 404:
            return {"items": []}
        if not 200 <= response.status < 300:
            raise RuntimeError(f"upstream related galleries returned HTTP {response.status}")
        payload = json.loads(response.data)
        if isinstance(payload, dict):
            payload = next((payload[key] for key in ("result", "results", "galleries", "data")
                            if isinstance(payload.get(key), list)), [])
        items = payload[:25] if isinstance(payload, list) else []
        language_ids = {}
        if any(isinstance(item, dict) and isinstance(item.get("tag_ids"), list) for item in items):
            try:
                lookup = self.library.public_api_response("/api/v2/tags/language?sort=popular&page=1")
                if lookup.status == 200:
                    language_ids = {tag["id"]: tag["slug"] for tag in json.loads(lookup.data)["result"]}
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                pass
        cards = {}
        for item in items:
            if not isinstance(item, dict) or not re.fullmatch(r"[0-9]+", str(item.get("id", ""))):
                continue
            related_id = str(item["id"])
            titles = item.get("title")
            title = (titles.get("english") or titles.get("pretty")) if isinstance(titles, dict) else titles
            secondary = item.get("japanese_title") or (titles.get("japanese") if isinstance(titles, dict) else None)
            title = item.get("english_title") or title or secondary or f"Gallery {related_id}"
            languages = [str(tag["name"]).lower() for tag in item.get("tags") or []
                         if isinstance(tag, dict) and tag.get("type") == "language" and tag.get("name")]
            tag_ids = item.get("tag_ids")
            if isinstance(tag_ids, list):
                languages.extend(language_ids[tag_id] for tag_id in tag_ids if isinstance(tag_id, int) and tag_id in language_ids)
            thumbnail = cover_url(item.get("thumbnail") or item.get("thumbnail_url") or item.get("cover_url"))
            if not thumbnail and str(item.get("media_id", "")).isdigit():
                thumbnail = cover_url(f"galleries/{item['media_id']}/thumb.jpg")
            cards.setdefault(related_id, {"id": related_id, "title": title, "secondaryTitle": secondary,
                                          "thumbnail": thumbnail, "languages": languages})
        return {"items": self.with_status(list(cards.values()))}

    def reader(self, gallery_id: str, page: str, entry: str = "") -> dict:
        local = self.manager.archive_path(gallery_id).exists()
        if local:
            manifest = self.library.archives.manifest(gallery_id)
            index = manifest.by_page.get(page, -1)
            pages = manifest.pages
            if entry.isascii() and entry.isdecimal() and len(entry) <= 5:
                ordinal = int(entry)
                if ordinal < len(pages) and pages[ordinal] == page:
                    index = ordinal
            image = manifest.images[index].url if index >= 0 else ""
            next_image = manifest.images[index + 1].url if 0 <= index < len(pages) - 1 else ""
        else:
            metadata = self.library._preview_metadata(gallery_id)
            count = len(metadata["pages"])
            pages = [str(index) for index in range(1, count + 1)]
            index = int(page)
            valid = 1 <= index <= count and str(index) == page
            image = f"/preview-media/{gallery_id}/{index}" if valid else ""
            next_image = f"/preview-media/{gallery_id}/{index + 1}" if valid and index < count else ""
        titles = metadata.get("title") if not local else None
        title = titles.get("english") if isinstance(titles, dict) else None
        duplicates = {index: item.url for index, item in enumerate(manifest.images)
                      if manifest.by_page[item.stem] != index} if local and len(manifest.by_page) != len(pages) else {}
        return {"id": gallery_id, "page": page, "pages": list(pages), "preview": not local,
                "entry": index if local else index - 1 if valid else -1, "duplicateImages": duplicates,
                "image": image, "nextImage": next_image, "version": str(time.time_ns()),
                "title": title[:1000] if isinstance(title, str) else "",
                "preload": self.library.state.preload,
                "preloadImages": ([item.url for item in manifest.images[index + 1:index + 1 + self.library.state.preload]]
                                  if local and index >= 0 else
                                  [f"/preview-media/{gallery_id}/{number}" for number in
                                   range(index + 1, min(len(pages), index + self.library.state.preload) + 1)]
                                  if not local and valid else [])}
