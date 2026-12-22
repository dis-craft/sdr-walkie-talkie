"""Thin wrappers that let walkie_sim.grc (GNU Radio Companion) use the modem.

The Embedded Python Blocks in the .grc file call these classes, so GRC and the
dashboard run the same code. GRC builds each block from plain values, while the
receiver and the audio playout must share one jitter buffer: shared() provides it.
"""

import math
import os

from . import gr_blocks as wb
from . import txrxlog
from .jitter import JitterBuffer
from .profiles import PROFILES
from .stats import Stats

_shared = {}


def shared(profile_key: str):
    """(stats, jitter buffer) common to every block of one process."""
    if profile_key not in _shared:
        txrxlog.setup(os.environ.get("WALKIE_LOG", ""))      # file name, "none", or "" = new file in logs/
        p = PROFILES[profile_key]
        # same sizing as WalkieTalkie.__init__ in flowgraph.py
        _shared[profile_key] = (Stats(), JitterBuffer(target_frames=max(2, math.ceil(60 / p.frame_ms)),
                                                      max_frames=max(25, 1000 // p.frame_ms)))
    return _shared[profile_key]


class GrcVoiceTx(wb.VoiceTx):
    def __init__(self, profile="std", ptt=False, level=0.4, preamble_ms=80):
        wb.VoiceTx.__init__(self, PROFILES[profile], shared(profile)[0], burst_mode=False,
                            preamble_ms=preamble_ms, level=level)
        self.ptt = bool(ptt)


class GrcVoiceRx(wb.VoiceRx):
    def __init__(self, profile="std", threshold=0.6):
        stats, jb = shared(profile)
        wb.VoiceRx.__init__(self, PROFILES[profile], stats, jb, threshold)

    def attach_fll(self, fll):
        """Give the receiver control of the FLL block (called from a GRC Python Snippet)."""
        self.fll = fll
        fll.set_loop_bandwidth(self.FLL_WIDE)

    def status(self) -> str:
        """One-line telemetry for a QT GUI Label."""
        s = self.stats.snapshot()
        jb = s.get("jb_stats", {})
        return (f"{'TRANSMITTING' if s.get('tx_on') else 'standby'} | TX frames {s.get('tx_frames', 0)} | "
                f"RX frames {s.get('rx_frames', 0)} | Es/N0 {s.get('rx_esn0_db', float('nan')):.1f} dB | "
                f"raw BER {100 * s.get('rx_ber', 0):.2f} % | frame loss {100 * s.get('rx_fer', 0):.1f} % | "
                f"playing: {s.get('play_state', '-')} (fec {jb.get('fec', 0)}, plc {jb.get('plc', 0)})")


class GrcAudioPlayout(wb.AudioPlayout):
    def __init__(self, profile="std", volume=1.0):
        stats, jb = shared(profile)
        wb.AudioPlayout.__init__(self, PROFILES[profile], stats, jb)
        self.volume = volume
