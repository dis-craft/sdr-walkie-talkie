"""Playout jitter buffer, clocked by the speaker rather than by packet arrival.

The receiver pushes decoded packets (seq, payload) as they arrive. The audio
playout pulls one frame per frame period and gets one of:

    ("voice", payload)       expected frame present
    ("fec", next_payload)    expected frame lost but the next one is here:
                             Opus can rebuild it from in-band FEC
    ("plc", None)            lost: codec concealment (at most plc_limit in a row)
    ("silence", None)        not talking

Latency stays bounded. GNU Radio delivers frames in bursts, so a deep buffer
for a moment is normal. Only when even the shallowest depth over a window stays above target + 1
(clock drift, or a backlog) are frames skipped, half the excess at a time. max_frames
is a hard cap for pathological cases.
"""

import threading


class JitterBuffer:
    def __init__(self, target_frames: int = 2, max_frames: int = 25, plc_limit: int = 6,
                 drift_window: int = 25):
        self.target, self.max, self.plc_limit = target_frames, max_frames, plc_limit
        self.drift_window = drift_window
        self._wmin, self._wcount = 1 << 30, 0
        self.lock = threading.Lock()
        self.buf = {}
        self.expected = None
        self.playing = False
        self.misses = 0
        self.stats = {"played": 0, "fec": 0, "plc": 0, "dropped": 0, "late": 0}

    @staticmethod
    def _ahead(a: int, b: int) -> int:
        """Signed distance a - b in 16-bit sequence space."""
        d = (a - b) & 0xFFFF
        return d - 0x10000 if d >= 0x8000 else d

    def depth(self) -> int:
        with self.lock:
            return len(self.buf)

    def push(self, seq: int, payload: bytes):
        with self.lock:
            if self.playing and self.expected is not None:
                d = self._ahead(seq, self.expected)
                if d < 0:
                    self.stats["late"] += 1
                    return
                if d > 64:                      # new talk-spurt or long outage: resync
                    self.buf.clear()
                    self.playing = False
            self.buf[seq] = payload
            if len(self.buf) > self.max:
                for s in sorted(self.buf, key=lambda s: self._ahead(s, seq))[: len(self.buf) - self.target]:
                    del self.buf[s]
                    self.stats["dropped"] += 1
                if self.playing:
                    self.expected = min(self.buf, key=lambda s: self._ahead(s, seq))

    def pop(self):
        with self.lock:
            if not self.playing:
                if len(self.buf) >= self.target:
                    ref = next(iter(self.buf))
                    self.expected = min(self.buf, key=lambda s: self._ahead(s, ref))
                    self.playing, self.misses = True, 0
                else:
                    return ("silence", None)
            self._wmin = min(self._wmin, len(self.buf))
            self._wcount += 1
            if self._wcount >= self.drift_window:
                excess = self._wmin - self.target
                for _ in range(max(0, (excess + 1) // 2) if excess > 1 else 0):
                    if self.expected not in self.buf:
                        break
                    del self.buf[self.expected]           # skip frames: latency back toward target
                    self.expected = (self.expected + 1) & 0xFFFF
                    self.stats["dropped"] += 1
                self._wmin, self._wcount = 1 << 30, 0
            e = self.expected
            self.expected = (e + 1) & 0xFFFF
            if e in self.buf:
                self.misses = 0
                self.stats["played"] += 1
                return ("voice", self.buf.pop(e))
            self.misses += 1
            if not self.buf and self.misses > self.plc_limit:
                self.playing = False             # talk-spurt over
                return ("silence", None)
            nxt = self.buf.get(self.expected)
            if nxt is not None:
                self.stats["fec"] += 1
                return ("fec", nxt)
            self.stats["plc"] += 1
            return ("plc", None)
