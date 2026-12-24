#!/usr/bin/env python3
"""Measure frame error rate through the real GNU Radio receiver chain.

Builds TX samples with the numpy modem, adds AWGN and a carrier offset, runs
the GNU Radio synchroniser (walkie/receiver.py: channel filter, level control, FLL, RRC, Gardner) and
decodes with the Deframer. Used to tune the loop bandwidths.

    python3 tools/rx_sweep.py --profile hd --esn0 6 --offset 1000
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from gnuradio import blocks, digital, gr  # noqa: E402

from walkie.gr_blocks import VoiceRx  # noqa: E402
from walkie.jitter import JitterBuffer  # noqa: E402
from walkie.modem import Deframer, FrameCodec, PulseShaper  # noqa: E402
from walkie.profiles import PROFILES, RF_RATE  # noqa: E402
from walkie.receiver import CarrierFinder, RxChain  # noqa: E402
from walkie.stats import Stats  # noqa: E402


def tx_samples(p, nframes, rng, preamble_ms=None):
    preamble_ms = preamble_ms or float(os.environ.get("PREAMBLE_MS", 80))
    fc, sh = FrameCodec(p), PulseShaper(p.tx_sps)
    pre = np.tile(np.array([1 + 1j, -1 - 1j], np.complex64) * np.float32(np.sqrt(.5)), int(preamble_ms / 1000 * p.symbol_rate) // 2)
    parts, sent = [sh(pre)], {}
    tail = np.zeros(4 * p.frame_syms, np.complex64)
    for s in range(nframes):
        pl = rng.integers(0, 256, p.payload_bytes, dtype=np.uint8).tobytes()
        sent[s] = pl
        parts.append(sh(fc.encode(s, pl)[0]))
    parts.append(sh(tail))
    return np.concatenate(parts) * 0.4, sent


def run(p, esn0, offset, fll_bw, costas_bw, ss_bw, nframes=200, seed=3, use_costas=True, gear=False,
        level_db=0.0, lead_s=0.0):
    """Frame error rate. level_db scales signal and noise together (0 = -8 dBFS); lead_s = noise before the over."""
    rng = np.random.default_rng(seed)
    x, sent = tx_samples(p, nframes, rng)
    x = np.concatenate((np.zeros(int(lead_s * RF_RATE), np.complex64), x))
    sigma2 = 0.16 * RF_RATE / (p.symbol_rate * 10 ** (esn0 / 10))
    n = len(x)
    x = x * np.exp(2j * np.pi * offset / RF_RATE * np.arange(n) + 1j * rng.uniform(0, 6.28))
    x = (x + np.sqrt(sigma2 / 2) * (rng.normal(size=n) + 1j * rng.normal(size=n))) * 10 ** (level_db / 20)
    tb = gr.top_block()
    src = blocks.vector_source_c(x.astype(np.complex64).tolist())
    rx = RxChain(p)
    rx.fll.set_loop_bandwidth(fll_bw)
    rx.ssync.set_loop_bandwidth(ss_bw)
    if gear:  # live VoiceRx with the carrier finder and gear-shifting FLL, exactly as in the radio
        got = {}

        class _JB(JitterBuffer):
            def push(self, seq, payload):
                got[seq] = payload
        vrx = VoiceRx(p, Stats(), _JB(), front=rx)
        # paced, because the finder and the FLL steer blocks that run ahead of them
        pace = blocks.throttle(gr.sizeof_gr_complex, 5 * RF_RATE, True, 2048)
        finder = CarrierFinder(p, 40e3, vrx.retune)
        tb.connect(src, pace, finder)
        rx.connect(tb, pace, vrx)
        tb.run(2048)
        return 1 - sum(1 for k, v in got.items() if sent.get(k) == v) / nframes
    snk = blocks.vector_sink_c()
    if use_costas:
        co = digital.costas_loop_cc(costas_bw, 4, False)
        tb.connect(co, snk)
    rx.connect(tb, src, co if use_costas else snk)
    tb.run()
    good = sum(1 for r in Deframer(p).push(np.array(snk.data(), np.complex64)) if r["ok"] and sent.get(r["seq"]) == r["payload"])
    return 1 - good / nframes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="hd")
    ap.add_argument("--esn0", type=float, default=6)
    ap.add_argument("--offset", type=float, default=0)
    ap.add_argument("--frames", type=int, default=200)
    ap.add_argument("--fll", default="0.005", help="comma list")
    ap.add_argument("--costas", default="0.02", help="comma list, 0 = off")
    ap.add_argument("--ssync", default="0.02", help="comma list")
    ap.add_argument("--gear", action="store_true", help="use the live VoiceRx with carrier finder and gear-shifting FLL")
    ap.add_argument("--level", type=float, default=0, help="scale signal and noise (dB), 0 = -8 dBFS signal")
    ap.add_argument("--lead", type=float, default=0, help="seconds of noise before the over")
    a = ap.parse_args()
    p = PROFILES[a.profile]
    fl = lambda s: [float(v) for v in s.split(",")]  # noqa: E731
    for fll_bw in fl(a.fll):
        for costas_bw in fl(a.costas):
            for ss_bw in fl(a.ssync):
                fer = run(p, a.esn0, a.offset, fll_bw, costas_bw or 0.01, ss_bw, a.frames, use_costas=costas_bw > 0, gear=a.gear,
                          level_db=a.level, lead_s=a.lead)
                print(f"fll={fll_bw:<6} costas={costas_bw or 'off':<6} ssync={ss_bw:<6} FER={fer:.3f}", flush=True)


if __name__ == "__main__":
    main()
