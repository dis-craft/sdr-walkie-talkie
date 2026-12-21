"""Tests for the pure-numpy core (run anywhere: python3 -m pytest -q)."""

import os
import sys
import time

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from walkie import fec, linkbudget as lb  # noqa: E402
from walkie.jitter import JitterBuffer  # noqa: E402
from walkie.modem import Deframer, FrameCodec, PulseShaper  # noqa: E402
from walkie.profiles import PROFILES, RF_RATE  # noqa: E402

RNG = np.random.default_rng(7)


def awgn(x, esn0_db):
    nv = 10 ** (-esn0_db / 10)
    return (x + np.sqrt(nv / 2) * (RNG.normal(size=len(x)) + 1j * RNG.normal(size=len(x)))).astype(np.complex64)


def frames(p, n):
    fc = FrameCodec(p)
    sent = {i: RNG.integers(0, 256, p.payload_bytes, dtype=np.uint8).tobytes() for i in range(n)}
    return np.concatenate([fc.encode(i, sent[i])[0] for i in range(n)]), sent


def decoded(d, x, chunk=500):
    out = {}
    for i in range(0, len(x), chunk):
        for r in d.push(x[i:i + chunk]):
            if r["ok"]:
                out[r["seq"]] = r["payload"]
    return out


# ---------------------------------------------------------------- profiles
def test_profiles_consistent():
    for p in PROFILES.values():
        assert p.pad_syms >= 0 and RF_RATE % p.symbol_rate == 0
        assert p.frame_syms * 1000 == p.symbol_rate * p.frame_ms


# ---------------------------------------------------------------- FEC
def test_crc16_known_vector():
    assert fec.crc16(b"123456789") == 0x29B1          # CRC-16/CCITT-FALSE check value


def test_viterbi_roundtrip_and_corrects_errors():
    bits = RNG.integers(0, 2, 400).astype(np.uint8)
    coded = fec.conv_encode(bits)
    soft = 1.0 - 2.0 * coded
    flip = RNG.choice(len(soft), 20, replace=False)      # 2.5 % hard errors, spread out
    soft[flip] *= -1
    out, _ = fec.viterbi_decode(soft)
    assert np.array_equal(out, bits)


def test_viterbi_is_fast_enough():
    soft = 1.0 - 2.0 * fec.conv_encode(RNG.integers(0, 2, 358).astype(np.uint8))
    t = time.perf_counter()
    for _ in range(5):
        fec.viterbi_decode(soft)
    assert (time.perf_counter() - t) / 5 < 0.020          # HD frame budget is 20 ms


def test_interleaver_is_permutation():
    for n in (204, 716, 876):
        p = fec.interleaver_perm(n)
        assert sorted(p.tolist()) == list(range(n))


# ---------------------------------------------------------------- modem
@pytest.mark.parametrize("key", list(PROFILES))
def test_modem_clean_with_phase_and_odd_chunks(key):
    p = PROFILES[key]
    x, sent = frames(p, 30)
    x = (x * np.exp(1j * 2.1)).astype(np.complex64)
    got = decoded(Deframer(p), x, chunk=37)
    assert all(got.get(k) == v for k, v in sent.items() if k < 29)


@pytest.mark.parametrize("key", ["hd", "c2_1600"])
def test_modem_low_snr_and_frequency_offset(key):
    p = PROFILES[key]
    x, sent = frames(p, 80)
    k = np.arange(len(x))
    x = awgn(x * np.exp(2j * np.pi * 0.04 * k), 6.0)      # 0.04 cycles/symbol residual
    got = decoded(Deframer(p), x)
    ok = sum(got.get(i) == v for i, v in sent.items())
    assert ok >= 76


def test_deframer_rejects_noise():
    p = PROFILES["hd"]
    noise = awgn(np.zeros(p.symbol_rate * 3, np.complex64), -10)
    assert decoded(Deframer(p), noise) == {}


def test_pulse_shaper_unit_rms():
    sh = PulseShaper(10)
    sym = np.exp(1j * (np.pi / 4 + np.pi / 2 * RNG.integers(0, 4, 4000))).astype(np.complex64)
    y = sh(sym)
    assert len(y) == 40000
    assert abs(np.sqrt(np.mean(np.abs(y[200:]) ** 2)) - 1) < 0.05


# ---------------------------------------------------------------- jitter buffer
def test_jitter_buffer_fec_plc_and_silence():
    jb = JitterBuffer(target_frames=2, plc_limit=3)
    assert jb.pop()[0] == "silence"
    for s in (10, 11, 13):
        jb.push(s, bytes([s]))
    kinds = [jb.pop()[0] for _ in range(4)]
    assert kinds == ["voice", "voice", "fec", "voice"]      # 12 rebuilt from 13's in-band FEC
    kinds = [jb.pop()[0] for _ in range(5)]
    assert kinds[:3] == ["plc"] * 3 and kinds[-1] == "silence"


def test_jitter_buffer_handles_wraparound_and_bursts():
    jb = JitterBuffer(target_frames=2)
    for s in (65534, 65535, 0, 1, 2, 3, 4, 5, 6, 7):
        jb.push(s, b"x")
    assert [jb.pop()[0] for _ in range(10)] == ["voice"] * 10
    assert jb.stats["dropped"] == 0


# ---------------------------------------------------------------- link budget
def test_link_budget_sanity():
    assert abs(lb.fspl_db(1e9, 1000) - 92.45) < 0.1
    assert abs(lb.dbm_to_w(37) - 5.01) < 0.01
    hd = lb.budget("hd", 145e6, 37)
    c2 = lb.budget("c2_1600", 145e6, 37)
    assert c2["sensitivity_dbm"] < hd["sensitivity_dbm"] - 6
    assert c2["max_range_m"] > hd["max_range_m"]
    lo = lb.budget("hd", 145e6, 37, obstacle_m=30)["max_range_m"]
    hi = lb.budget("hd", 2.4e9, 37, obstacle_m=30)["max_range_m"]
    assert lo > hi                                       # low frequency diffracts better
