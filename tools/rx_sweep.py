#!/usr/bin/env python3
"""Measure frame error rate through the real GNU Radio receiver chain.

Builds TX samples with the numpy modem, adds AWGN and a carrier offset, runs
the GNU Radio synchroniser (resampler, AGC, FLL, RRC, Gardner, Costas) and
decodes with the Deframer. Used to tune the loop bandwidths.

    python3 tools/rx_sweep.py --profile hd --esn0 6 --offset 1000
"""
import argparse
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from gnuradio import analog, blocks, digital, filter, gr  # noqa: E402
from gnuradio.filter import firdes  # noqa: E402

from walkie.modem import Deframer, FrameCodec, PulseShaper  # noqa: E402
from walkie.profiles import ALPHA, PROFILES, RF_RATE, RX_SPS  # noqa: E402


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


def run(p, esn0, offset, fll_bw, costas_bw, ss_bw, nframes=200, seed=3, use_costas=True, gear=False):
    rng = np.random.default_rng(seed)
    x, sent = tx_samples(p, nframes, rng)
    sigma2 = 0.16 * RF_RATE / (p.symbol_rate * 10 ** (esn0 / 10))
    n = len(x)
    x = x * np.exp(2j * np.pi * offset / RF_RATE * np.arange(n) + 1j * rng.uniform(0, 6.28))
    x = (x + np.sqrt(sigma2 / 2) * (rng.normal(size=n) + 1j * rng.normal(size=n))).astype(np.complex64)
    g = math.gcd(p.rx_rate, RF_RATE)
    tb = gr.top_block()
    src = blocks.vector_source_c(x.tolist())
    rs = filter.rational_resampler_ccc(interpolation=p.rx_rate // g, decimation=RF_RATE // g, taps=[], fractional_bw=0.45)
    agc = analog.agc2_cc(1e-2, 1e-3, 1.0, 1.0)
    fll = digital.fll_band_edge_cc(RX_SPS, ALPHA, 11 * RX_SPS + 1, fll_bw)
    rrc = filter.fir_filter_ccf(1, firdes.root_raised_cosine(1.0, p.rx_rate, p.symbol_rate, ALPHA, 11 * RX_SPS))
    ss = digital.symbol_sync_cc(digital.TED_GARDNER, RX_SPS, ss_bw, 1.0, 1.0, 1.5, 1,
                                digital.constellation_qpsk().base(), digital.IR_MMSE_8TAP, 128, [])
    co = digital.costas_loop_cc(costas_bw, 4, False)
    snk = blocks.vector_sink_c()
    chain = [src, rs, agc, fll, rrc, ss] + ([co] if use_costas else []) + [snk]
    tb.connect(*chain)
    for i in (1, 2, 3):
        tb.connect((fll, i), blocks.null_sink(gr.sizeof_float))
    if gear:  # live VoiceRx with the gear-shifting FLL, exactly as in the radio
        from walkie.gr_blocks import VoiceRx
        from walkie.jitter import JitterBuffer
        from walkie.stats import Stats
        got = {}

        class _JB(JitterBuffer):
            def push(self, seq, payload):
                got[seq] = payload
        vrx = VoiceRx(p, Stats(), _JB(), fll=fll)
        tb.connect(ss, vrx)
        tb.run()
        good = sum(1 for k, v in got.items() if sent.get(k) == v)
        return 1 - good / nframes
    tb.run()
    d = Deframer(p)
    good = 0
    for r in d.push(np.array(snk.data(), np.complex64)):
        if r["ok"] and sent.get(r["seq"]) == r["payload"]:
            good += 1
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
    ap.add_argument("--gear", action="store_true", help="use the live VoiceRx gear-shifting FLL")
    a = ap.parse_args()
    p = PROFILES[a.profile]
    fl = lambda s: [float(v) for v in s.split(",")]  # noqa: E731
    for fll_bw in fl(a.fll):
        for costas_bw in fl(a.costas):
            for ss_bw in fl(a.ssync):
                fer = run(p, a.esn0, a.offset, fll_bw, costas_bw or 0.01, ss_bw, a.frames, use_costas=costas_bw > 0, gear=a.gear)
                print(f"fll={fll_bw:<6} costas={costas_bw or 'off':<6} ssync={ss_bw:<6} FER={fer:.3f}", flush=True)


if __name__ == "__main__":
    main()
