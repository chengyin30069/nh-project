"""Bounded CBZ manifests and random access to validated ZIP members."""

from __future__ import annotations

import os
import re
import stat
import threading
import zipfile
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import quote

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
MAX_IMAGE_BYTES = 100 * 1024 * 1024
MAX_METADATA_BYTES = 8 * 1024 * 1024
MAX_MEMBERS = 20_000
MAX_DIRECTORY_BYTES = 16 * 1024 * 1024
ZIP_ERRORS = (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, ValueError, zlib.error)
SUPPORTED_METHODS = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}


def revision(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def safe_member(member: zipfile.ZipInfo) -> bool:
    name = member.orig_filename
    return (
        name == member.filename and not name.startswith("/") and "\\" not in name
        and all(part not in {"", ".", ".."} for part in name.rstrip("/").split("/"))
        and not stat.S_ISLNK(member.external_attr >> 16)
    )


def supported(member: zipfile.ZipInfo, max_bytes: int) -> bool:
    return not member.flag_bits & 1 and member.compress_type in SUPPORTED_METHODS and member.file_size <= max_bytes


@contextmanager
def open_archive(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("CBZ must be a regular file")
        # Bound central-directory allocation before ZipFile builds a ZipInfo per member.
        end = zipfile._EndRecData(source)
        if end is None or end[zipfile._ECD_SIZE] > MAX_DIRECTORY_BYTES or end[zipfile._ECD_ENTRIES_TOTAL] > MAX_MEMBERS:
            raise zipfile.BadZipFile("invalid or oversized CBZ directory")
        with zipfile.ZipFile(source) as archive:
            if len(archive.filelist) > MAX_MEMBERS:
                raise zipfile.BadZipFile("CBZ has too many members")
            yield archive, info


def archive_details(path: Path, *, count_pages: bool = False, read_cover: bool = True) -> tuple[str, int | None]:
    try:
        with open_archive(path) as (archive, _info):
            count = None
            if count_pages:
                images = {member.filename for member in archive.filelist
                          if not member.is_dir() and safe_member(member) and supported(member, MAX_IMAGE_BYTES)
                          and PurePosixPath(member.filename).suffix.lower() in IMAGE_SUFFIXES
                          and PurePosixPath(member.filename).stem.isdecimal()}
                count = len(images)
            if not read_cover:
                return "", count
            candidates = [item for item in archive.filelist if not item.is_dir() and safe_member(item)
                          and PurePosixPath(item.filename).name == "cover_page.html"
                          and supported(item, MAX_METADATA_BYTES)]
            if candidates:
                item = min(candidates, key=lambda member: member.filename)
                try:
                    return archive.read(item).decode("utf-8", "replace"), count
                except (OSError, *ZIP_ERRORS):
                    pass
            return "", count
    except (OSError, *ZIP_ERRORS):
        return "", None


def cover_html(path: Path) -> str:
    return archive_details(path)[0]


@dataclass(frozen=True)
class ArchiveImage:
    reader: ArchiveReader = field(repr=False, compare=False)
    gallery_id: str
    member: str
    name: str
    stem: str
    key: str
    version: tuple[int, ...]

    @property
    def url(self) -> str:
        return f"/media/{self.gallery_id}/{quote(self.key, safe='')}"

    @property
    def thumbnail_url(self) -> str:
        return f"/local-thumbnail/{self.gallery_id}/{quote(self.key, safe='')}?v={self.version[-1]}"

    def open(self):
        return self.reader.open_image(self)

    def read_bytes(self) -> bytes:
        with self.open() as (source, *_):
            return source.read()


@dataclass(frozen=True)
class Manifest:
    images: tuple[ArchiveImage, ...] = ()
    by_name: dict[str, ArchiveImage] = field(default_factory=dict)
    by_page: dict[str, int] = field(default_factory=dict)
    pages: tuple[str, ...] = ()
    weight: int = 0


class ArchiveReader:
    def __init__(self, manager, capacity: int = 64) -> None:
        self.manager = manager
        self.capacity = capacity
        self.byte_budget = 8 * 1024 * 1024
        self.cached_bytes = 0
        self.lock = threading.Lock()
        self.manifests: OrderedDict[str, tuple[tuple[int, ...], Manifest]] = OrderedDict()

    def manifest(self, gallery_id: str) -> Manifest:
        if not re.fullmatch(r"[0-9]+", gallery_id):
            return Manifest()
        path = self.manager.archive_path(gallery_id)
        with self.manager.gallery_lock(gallery_id):
            try:
                version = revision(path.lstat())
                with self.lock:
                    cached = self.manifests.get(gallery_id)
                    if cached and cached[0] == version:
                        self.manifests.move_to_end(gallery_id)
                        return cached[1]
                with open_archive(path) as (archive, info):
                    version = revision(info)
                    manifest = self._manifest(archive, gallery_id, version)
            except FileNotFoundError:
                return Manifest()
            with self.lock:
                previous = self.manifests.pop(gallery_id, None)
                if previous is not None:
                    self.cached_bytes -= previous[1].weight
                if manifest.weight <= self.byte_budget:
                    self.manifests[gallery_id] = version, manifest
                    self.cached_bytes += manifest.weight
                    while len(self.manifests) > self.capacity or self.cached_bytes > self.byte_budget:
                        _, (_, evicted) = self.manifests.popitem(last=False)
                        self.cached_bytes -= evicted.weight
            return manifest

    def _manifest(self, archive: zipfile.ZipFile, gallery_id: str, version: tuple[int, ...]) -> Manifest:
        # Match the legacy last-wins behavior for duplicate full member names.
        members = {item.filename: item for item in archive.filelist if not item.is_dir() and safe_member(item)
                   and PurePosixPath(item.filename).suffix.lower() in IMAGE_SUFFIXES}
        if sum(item.file_size for item in members.values()) > max(version[2] * 20, 1024 ** 3):
            raise ValueError("CBZ expanded size exceeds safety limit")
        paths = [PurePosixPath(item.filename) for item in members.values() if supported(item, MAX_IMAGE_BYTES)]
        paths = sorted((path for path in paths if path.stem.isdecimal()),
                       key=lambda path: (int(path.stem), path.name, path.as_posix()))
        images = []
        by_name = {}
        by_page = {}
        for path in paths:
            name = path.name
            member = path.as_posix()
            key = name if name not in by_name else member
            image = ArchiveImage(self, gallery_id, member, name, path.stem, key, version)
            by_name[key] = image
            by_page.setdefault(path.stem, len(images))
            images.append(image)
        weight = sum(640 + len(image.member) * 4 for image in images)
        return Manifest(tuple(images), by_name, by_page, tuple(image.stem for image in images), weight)

    @contextmanager
    def open_image(self, image: ArchiveImage):
        with self.manager.gallery_lock(image.gallery_id):
            with open_archive(self.manager.archive_path(image.gallery_id)) as (archive, info):
                if revision(info) != image.version:
                    raise FileNotFoundError("CBZ changed during the request")
                member = archive.getinfo(image.member)
                with archive.open(member) as source:
                    yield source, member.file_size, info.st_mtime, (*image.version, member.CRC, member.header_offset)
