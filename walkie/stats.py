"""Thread-safe live telemetry shared between the GNU Radio blocks and the dashboard."""

import threading
import time
from collections import deque


class Stats:
    HISTORY = 300  # samples kept per history channel (~60 s at 5 Hz)

    def __init__(self):
        self._lock = threading.Lock()
        self._v = {}
        self._hist = {}
        self.t0 = time.time()

    def set(self, **kw):
        with self._lock:
            self._v.update(kw)

    def add(self, key, inc=1):
        with self._lock:
            self._v[key] = self._v.get(key, 0) + inc

    def get(self, key, default=None):
        with self._lock:
            return self._v.get(key, default)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._v)

    def push_hist(self, key, value):
        with self._lock:
            self._hist.setdefault(key, deque(maxlen=self.HISTORY)).append(value)

    def hist(self, key):
        with self._lock:
            return list(self._hist.get(key, ()))
