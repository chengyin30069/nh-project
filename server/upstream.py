"""Bounded, credential-scoped upstream HTTP and cache-miss coalescing."""

from __future__ import annotations

import http.cookiejar
import re
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from email.message import Message
from urllib.parse import urljoin, urlsplit

import httpx


@dataclass(frozen=True)
class Response:
    data: bytes
    content_type: str
    charset: str
    status: int
    final_path: str


class Singleflight:
    def __init__(self, max_keys=64):
        self.condition = threading.Condition()
        self.pending = {}
        self.max_keys = max_keys

    def call(self, key, fetch):
        with self.condition:
            if not self.condition.wait_for(lambda: key in self.pending or len(self.pending) < self.max_keys, 30):
                raise TimeoutError("upstream busy")
            future = self.pending.get(key)
            leader = future is None
            if leader:
                future = self.pending[key] = Future()
        if not leader:
            return future.result(timeout=45)
        try:
            result = fetch()
            future.set_result(result)
            return result
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.condition:
                del self.pending[key]
                self.condition.notify_all()


class UpstreamClient:
    def __init__(self, *, low_resource=False, transport=None):
        self.limit = 2 if low_resource else 6
        self.host_limit = 1 if low_resource else 3
        self.global_gate = threading.BoundedSemaphore(self.limit)
        self.host_gates = {host: threading.BoundedSemaphore(self.host_limit)
                           for host in ("nhentai.net", *(f"{kind}{n}.nhentai.net" for kind in "it" for n in range(1, 10)))}
        self.lock = threading.Lock()
        self.client = None
        self.transport = transport

    def _client(self):
        with self.lock:
            if self.client is None:
                cookies = http.cookiejar.CookieJar(policy=http.cookiejar.DefaultCookiePolicy(allowed_domains=()))
                self.client = httpx.Client(
                    cookies=cookies,
                    limits=httpx.Limits(max_connections=self.limit, max_keepalive_connections=self.limit,
                                        keepalive_expiry=15),
                    timeout=httpx.Timeout(12, connect=5, pool=4),
                    transport=self.transport,
                )
            return self.client

    def close(self):
        with self.lock:
            if self.client is not None:
                self.client.close()
                self.client = None

    @staticmethod
    def _host(url, kind):
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        allowed = host == "nhentai.net" if kind == "main" else kind in ("i", "t") and re.fullmatch(
            rf"{kind}[1-9]\.nhentai\.net", host)
        if parsed.scheme != "https" or not allowed or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise PermissionError("upstream redirected outside the configured hosts")
        return host

    def get(self, url, headers, *, kind="main", max_bytes=16 * 1024**2, retries=1, budget=30):
        deadline = time.monotonic() + budget
        for attempt in range(retries + 1):
            try:
                result = self._get(url, headers, kind, max_bytes, deadline)
                if result.status not in (502, 503, 504) or attempt == retries:
                    return result
            except (httpx.TransportError, TimeoutError) as exc:
                if attempt == retries:
                    raise RuntimeError(f"upstream transport failed ({type(exc).__name__})") from None
            time.sleep(min(.2 * 2**attempt, max(0, deadline - time.monotonic())))
        raise AssertionError("unreachable")

    def _get(self, url, headers, kind, max_bytes, deadline):
        raw_headers = [(name.encode("ascii"), value.encode("latin-1")) for name, value in headers.items()]
        raw_headers.append((b"Accept-Encoding", b"identity"))
        for _ in range(5):
            host = self._host(url, kind)
            host_gate = self.host_gates[host]
            if not host_gate.acquire(timeout=min(4, max(0, deadline - time.monotonic()))):
                raise TimeoutError("upstream host busy")
            try:
                if not self.global_gate.acquire(timeout=min(4, max(0, deadline - time.monotonic()))):
                    raise TimeoutError("upstream busy")
                try:
                    response = self._request(url, raw_headers, max_bytes, deadline)
                finally:
                    self.global_gate.release()
            finally:
                host_gate.release()
            if isinstance(response, str):
                url = urljoin(url, response)
            else:
                return response
        raise RuntimeError("upstream redirect limit exceeded")

    def _request(self, url, headers, max_bytes, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("upstream deadline exceeded")
        # Explicit request objects avoid sharing a cookie jar with callers.
        request = httpx.Request("GET", url, headers=headers)
        request.extensions["timeout"] = {name: min(cap, remaining) for name, cap in
                                         (("connect", 5), ("read", 12), ("write", 5), ("pool", 4))}
        response = self._client().send(request, stream=True, follow_redirects=False)
        try:
            if response.status_code in (301, 302, 303, 307, 308) and (location := response.headers.get("Location")):
                return location
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("unsupported upstream Content-Encoding")
            length = response.headers.get("Content-Length")
            if length and length.isdecimal() and int(length) > max_bytes:
                raise ValueError("upstream response exceeds size limit")
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            metadata = Message()
            metadata["Content-Type"] = content_type
            data = bytearray()
            chunks = (response.content,) if response.is_stream_consumed else response.iter_raw(65536)
            for chunk in chunks:
                if len(data) + len(chunk) > max_bytes:
                    raise ValueError("upstream response exceeds size limit")
                if time.monotonic() >= deadline:
                    raise TimeoutError("upstream deadline exceeded")
                data.extend(chunk)
            parsed = urlsplit(url)
            final = parsed.path or "/"
            if parsed.query:
                final = f"{final}?{parsed.query}"
            return Response(bytes(data), content_type, metadata.get_content_charset() or "utf-8",
                            response.status_code, final)
        finally:
            response.close()
