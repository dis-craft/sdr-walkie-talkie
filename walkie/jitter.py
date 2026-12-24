"""Playout jitter buffer, clocked by the speaker rather than by packet arrival.

The receiver pushes decoded packets (seq, payload) as they arrive. The audio
playout pulls one frame per frame period and gets one of:

    ("voice", payload)       expected frame present
    ("fec", next_payload)    expected frame lost but the next one is here:
                             Opus can rebuild it from in-band FEC
    ("plc", None)            lost: codec concealment (at most plc_limit in a row)
    ("silence", None)        not talking

When the buffer runs dry the receiver may only be running late (busy CPU), so the
playout conceals but keeps waiting for the same frame. That rebuilds the cushion.
If a later frame turns up instead, the frame really was lost on air, and the
concealment already played counts in its place, so the delay does not grow.

Latency stays bounded. GNU Radio delivers frames in bursts, so a deep buffer
for a moment is normal. Only when even the shallowest depth over a window stays above target + 1
(clock drift, or a backlog) are frames skipped, half the excess at a time. max_frames
is a hard cap for pathological cases.

Frames of one talker arrive in order: a radio link delays them but cannot reorder them.
So a sequence number that jumps back, or far ahead, is another talker (each radio counts
on its own), and the buffer starts afresh with it.
"""

import threading

from . import txrxlog


class JitterBuffer:
    def __init__(self, target_frames: int = 2, max_frames: int = 25, plc_limit: int = 6,
                 drift_window: int = 25):
        self.target, self.max, self.plc_limit = target_frames, max_frames, plc_limit
        self.drift_window = drift_window
        self._wmin, self._wcount = 1 << 30, 0
        self.lock = threading.Lock()
        self.buf = {}
        self.expected = None
        self.last = None          # newest sequence number pushed
        self.playing = False
        self.misses = 0           # pops in a row with an empty buffer
        self.waited = 0           # pops in a row with too few frames to start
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
            step = 1 if self.last is None else self._ahead(seq, self.last)
            if step == 0 or (self.playing and 0 < step <= 64 and self._ahead(seq, self.expected) < 0):
                self.stats["late"] += 1
                txrxlog.detail("PLAY", "LATE", seq=seq)
                return
            if not 0 < step <= 64:              # another talker, or a long outage
                txrxlog.detail("PLAY", "RESYNC", seq=seq, after=self.last, unplayed=len(self.buf))
                if self.playing:
                    self.stats["plc"] -= self.misses     # that was the fade-out of the last talker
                self.buf.clear()
                self.playing, self.misses = False, 0
            self.last, self.waited = seq, 0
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
                    self.waited += 1
                    if self.buf and self.waited > self.target + 2:   # a lone frame is not speech
                        txrxlog.detail("PLAY", "DISCARD", frames=len(self.buf))
                        self.buf.clear()
                    return ("silence", None)
            self._wmin = min(self._wmin, len(self.buf))
            self._wcount += 1
            if self._wcount >= self.drift_window:
                excess = self._wmin - self.target
                for _ in range(max(0, (excess + 1) // 2) if excess > 1 else 0):
                    if self.expected not in self.buf:
                        break
                    del self.buf[self.expected]           # skip frames: latency back toward target
                    txrxlog.detail("PLAY", "SKIP", seq=self.expected, depth=len(self.buf))
                    self.expected = (self.expected + 1) & 0xFFFF
                    self.stats["dropped"] += 1
                self._wmin, self._wcount = 1 << 30, 0
            if not self.buf:                         # ran dry: conceal and wait for this frame
                self.misses += 1
                if self.misses > self.plc_limit:
                    self.playing = False             # talk-spurt over: that was the fade-out, not loss
                    self.stats["plc"] -= self.plc_limit
                    txrxlog.detail("PLAY", "END", tail=self.plc_limit)
                    return ("silence", None)
                self.stats["plc"] += 1
                txrxlog.detail("PLAY", "PLC", seq=self.expected, reason="empty")
                return ("plc", None)
            while self.misses and self.expected not in self.buf:     # lost on air, already concealed
                self.expected = (self.expected + 1) & 0xFFFF
                self.misses -= 1
            self.misses = 0
            e = self.expected
            self.expected = (e + 1) & 0xFFFF
            if e in self.buf:
                self.stats["played"] += 1
                return ("voice", self.buf.pop(e))
            nxt = self.buf.get(self.expected)
            if nxt is not None:
                self.stats["fec"] += 1
                txrxlog.detail("PLAY", "FEC", seq=e)
                return ("fec", nxt)
            self.stats["plc"] += 1
            txrxlog.detail("PLAY", "PLC", seq=e, reason="lost")
            return ("plc", None)
