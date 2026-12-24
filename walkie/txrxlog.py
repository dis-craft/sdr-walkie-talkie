"""Transmit / receive event log, shared by the dashboard, headless mode and walkie_sim.grc.

Each line is:  <date> <time.ms> <TX|RX|PLAY> <EVENT> key=value key=value ...

    TX START / FRAME / END        every over and every frame sent
    RX START / FRAME / LOST / END every over and every frame decoded (LOST = gap in sequence numbers)
    RX BADCRC                     sync word matched but the checksum failed (noise, or a damaged frame)
    RX FLL                        frequency-lock state changes
    PLAY PLC / FEC / LATE / SKIP  speaker side: frame concealed, rebuilt, arrived too late, skipped
    PLAY RESYNC / DISCARD         another talker took over; leftover frames too few to play

The file gets every line. The console gets overs, losses and state changes only.
Read it with tools/logmon.py.
"""

import logging
import os
import time
from collections import deque

log = logging.getLogger("walkie.txrx")
log.setLevel(logging.DEBUG)
log.propagate = False
log.addHandler(logging.NullHandler())


class _Recent(logging.Handler):
    """Last lines in memory, for the dashboard."""

    def __init__(self):
        super().__init__()
        self.count = 0
        self._events, self._all = deque(maxlen=300), deque(maxlen=300)

    def emit(self, record):
        text = self.format(record)
        self.count += 1
        self._all.append(text)
        if record.levelno >= logging.INFO:
            self._events.append(text)

    def lines(self, every_frame):
        with self.lock:
            return list(self._all if every_frame else self._events)


_FMT = logging.Formatter("%(asctime)s.%(msecs)03d %(message)s", "%Y-%m-%d %H:%M:%S")
recent = _Recent()
recent.setFormatter(_FMT)
LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
_path = None


def _line(side, event, kw):
    return f"{side} {event} " + " ".join(f"{k}={v:.2f}" if isinstance(v, float) else f"{k}={v}" for k, v in kw.items())


def event(side: str, name: str, **kw):
    """Shown on the console and written to the file."""
    log.info(_line(side, name, kw))


def detail(side: str, name: str, **kw):
    """Written to the file only (per-frame lines)."""
    if log.isEnabledFor(logging.DEBUG):
        log.debug(_line(side, name, kw))


def setup(path: str = "", console: bool = True) -> str:
    """Start logging. path "" = logs/txrx_<time>_<pid>.log, "none" = no file. Returns the path."""
    global _path
    if _path is not None:
        return _path
    log.addHandler(recent)
    if path != "none":
        path = path or os.path.join(LOG_DIR, time.strftime("txrx_%Y%m%d_%H%M%S") + f"_{os.getpid()}.log")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        fh = logging.FileHandler(path)
        fh.setFormatter(_FMT)
        log.addHandler(fh)
    if console:
        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        ch.setFormatter(_FMT)
        log.addHandler(ch)
        if path != "none":
            print(f"TX/RX log: {path}", flush=True)
    _path = path
    return path
