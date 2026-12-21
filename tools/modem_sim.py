#!/usr/bin/env python3
"""Offline frame-error-rate (FER) vs Es/N0 simulation of the modem.

Pure numpy, no GNU Radio and no radio needed. It models ideal timing
recovery with a random carrier phase per burst, and stresses frame sync and
phase resolution, the soft Viterbi and the CRC.

    python3 tools/modem_sim.py                 # all profiles
    python3 tools/modem_sim.py --profile hd --hard   # compare hard decisions
"""

import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from walkie import fec, modem  # noqa: E402
from walkie.profiles import PROFILES  # noqa: E402


def run(p, esn0_db, frames, hard=False, seed=1):
    rng = np.random.default_rng(seed)
    fc = modem.FrameCodec(p)
    d = modem.Deframer(p)
    if hard:  # monkey-patch: give the Viterbi only the signs (= old hard-decision RX)
        orig = fec.viterbi_decode
        modem.fec.viterbi_decode = lambda s: orig(np.sign(s))
    sent = {}
    chunks = [(rng.normal(size=50) + 1j * rng.normal(size=50)).astype(np.complex64)]
    for s in range(frames):
        pl = rng.integers(0, 256, p.payload_bytes, dtype=np.uint8).tobytes()
        sent[s] = pl
        chunks.append(fc.encode(s, pl)[0])
    x = np.concatenate(chunks) * np.exp(1j * rng.uniform(0, 2 * np.pi))
    nv = 10 ** (-esn0_db / 10)  # symbols have unit energy
    x = x + np.sqrt(nv / 2) * (rng.normal(size=len(x)) + 1j * rng.normal(size=len(x)))
    good = 0
    for i in range(0, len(x), 400):
        for r in d.push(x[i:i + 400].astype(np.complex64)):
            if r["ok"] and sent.get(r["seq"]) == r["payload"]:
                good += 1
    if hard:
        modem.fec.viterbi_decode = orig
    return 1 - good / frames


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="all")
    ap.add_argument("--frames", type=int, default=400)
    ap.add_argument("--hard", action="store_true", help="hard-decision Viterbi for comparison")
    a = ap.parse_args()
    keys = list(PROFILES) if a.profile == "all" else [a.profile]
    grid = np.arange(0.0, 6.01, 0.5)
    print("Es/N0 dB : " + " ".join(f"{g:5.1f}" for g in grid))
    for k in keys:
        p = PROFILES[k]
        fers = [run(p, g, a.frames, a.hard) for g in grid]
        req = next((g for g, f in zip(grid, fers) if f <= 0.01), float("nan"))
        print(f"{k:9s}: " + " ".join(f"{f:5.3f}" for f in fers) + f"   FER<=1% at {req} dB")


if __name__ == "__main__":
    main()
