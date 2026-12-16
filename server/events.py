"""Coalesced, bounded change notifications for same-origin SSE consumers."""

from __future__ import annotations

import threading
import uuid
from collections import deque


class EventFeed:
    def __init__(self, limit=8, backlog=64):
        self.epoch = uuid.uuid4().hex[:12]
        self.sequence = 0
        self.catalog_sequence = 0
        self.events = deque(maxlen=backlog)
        self.condition = threading.Condition()
        self.clients = threading.BoundedSemaphore(limit)
        self.closed = False

    def publish(self, topic, gallery=None):
        with self.condition:
            self.sequence += 1
            if topic == "catalog":
                self.catalog_sequence = self.sequence
            self.events.append((self.sequence, topic, gallery))
            self.condition.notify_all()

    def cursor(self):
        with self.condition:
            return self.sequence

    def catalog_version(self):
        with self.condition:
            return f"{self.epoch}-{self.catalog_sequence}"

    def wait(self, cursor, timeout):
        with self.condition:
            self.condition.wait_for(lambda: self.closed or self.sequence > cursor, timeout)
            if self.closed:
                return None, ()
            if self.events and cursor < self.events[0][0] - 1:
                return self.sequence, None
            updates = tuple((event, gallery) for sequence, event, gallery in self.events if sequence > cursor)
            return self.sequence, updates

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()
