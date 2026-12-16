"""Linux inotify for the top-level archive directory."""

import ctypes
import errno
import os
import re
import struct
import sys


_EVENT = struct.Struct("iIII")
_CLOSE_WRITE = 0x00000008
_MOVED_FROM = 0x00000040
_MOVED_TO = 0x00000080
_DELETE = 0x00000200
_DELETE_SELF = 0x00000400
_MOVE_SELF = 0x00000800
_OVERFLOW = 0x00004000
_IGNORED = 0x00008000
_MASK = _CLOSE_WRITE | _MOVED_FROM | _MOVED_TO | _DELETE | _DELETE_SELF | _MOVE_SELF


class ArchiveWatch:
    def __init__(self, directory):
        if sys.platform != "linux":
            raise OSError(errno.ENOTSUP, "inotify is unavailable")
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            initialize = libc.inotify_init1
            add = libc.inotify_add_watch
        except AttributeError as exc:
            raise OSError(errno.ENOTSUP, "libc does not expose inotify") from exc
        initialize.argtypes = [ctypes.c_int]
        add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self.fd = initialize(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify initialization failed")
        if add(self.fd, os.fsencode(directory), _MASK) < 0:
            error = ctypes.get_errno()
            self.close()
            raise OSError(error, "could not watch the archive directory")

    def close(self):
        os.close(self.fd)

    def read(self):
        ids = set()
        missing = False
        while True:
            try:
                data = os.read(self.fd, 64 * 1024)
            except BlockingIOError:
                return ids, missing
            if not data:
                return ids, True
            offset = 0
            while offset < len(data):
                _wd, mask, _cookie, length = _EVENT.unpack_from(data, offset)
                offset += _EVENT.size
                name = data[offset:offset + length].split(b"\0", 1)[0]
                offset += length
                if mask & (_OVERFLOW | _IGNORED | _DELETE_SELF | _MOVE_SELF):
                    missing = True
                if match := re.fullmatch(rb"([0-9]{1,18})\.cbz", name):
                    ids.add(match[1].decode("ascii"))
                    if len(ids) > 1024:
                        return set(), True
