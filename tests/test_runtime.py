"""Tests that need libopus / libcodec2 / GNU Radio (skipped when missing)."""

import ctypes.util
import os
import shutil
import subprocess
import sys
import time

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from walkie.profiles import PROFILES  # noqa: E402

HAVE_OPUS = ctypes.util.find_library("opus") is not None
HAVE_C2 = ctypes.util.find_library("codec2") is not None
try:
    import gnuradio  # noqa: F401
    HAVE_GR = True
except ImportError:
    HAVE_GR = False


@pytest.mark.parametrize("key", list(PROFILES))
def test_codec_roundtrip(key):
    p = PROFILES[key]
    if (p.codec == "opus" and not HAVE_OPUS) or (p.codec == "codec2" and not HAVE_C2):
        pytest.skip("codec library not installed")
    from walkie.codecs import make_codec
    c = make_codec(p)
    t = np.arange(p.audio_frame * 10) / 16000
    # voiced-speech-like test signal (harmonics of 140 Hz); vocoders handle this, not pure tones
    x = (0.1 * sum(np.sin(2 * np.pi * 140 * k * t) / k for k in range(1, 8))).astype(np.float32)
    outs = []
    for i in range(10):
        b = c.encode(x[i * p.audio_frame:(i + 1) * p.audio_frame])
        assert len(b) == p.payload_bytes
        outs.append(c.decode(b))
    y = np.concatenate(outs)
    assert len(y) == len(x) and np.sqrt(np.mean(y[len(y) // 2:] ** 2)) > 0.01
    assert len(c.conceal()) == p.audio_frame


@pytest.mark.skipif(not (HAVE_GR and HAVE_OPUS), reason="needs GNU Radio + libopus")
@pytest.mark.parametrize("key,offset", [("hd", 700), ("lr", -500)])
def test_flowgraph_end_to_end(key, offset):
    """Tone -> full TX -> channel simulator (8 dB, carrier offset) -> full RX."""
    from walkie.flowgraph import Config, WalkieTalkie
    from walkie.stats import Stats
    st = Stats()
    tb = WalkieTalkie(Config(profile=key, audio_in="none", audio_out="none", gui=False, ptt=True,
                             esn0_db=8, sim_freq_offset_hz=offset), st)
    tb.start()
    time.sleep(5)
    s = st.snapshot()
    tb.stop()
    tb.wait()
    assert s.get("rx_frames", 0) > 0.8 * s.get("tx_frames", 1)
    assert s.get("rx_fer", 1) < 0.05
    assert abs(-s.get("fll_hz", 0) + s.get("rx_resid_hz", 0) - offset) < 60


@pytest.mark.skipif(not (HAVE_GR and HAVE_OPUS), reason="needs GNU Radio + libopus")
def test_live_setters_and_repeated_overs():
    """Every live control works, and later overs (with fading switched in and out) still decode."""
    from walkie.flowgraph import Config, WalkieTalkie
    from walkie.stats import Stats
    st = Stats()
    tb = WalkieTalkie(Config(profile="std", audio_in="none", audio_out="none", gui=False, esn0_db=15), st)
    tb.start()
    try:
        time.sleep(1)
        tb.set_sync_threshold(0.55)
        assert tb.vrx.deframer.threshold == 0.55
        for doppler in (0, 2, 0):
            tb.set_sim_fading(doppler)
            before = st.get("rx_frames", 0)
            tb.set_ptt(True)
            time.sleep(1.5)
            tb.set_ptt(False)
            time.sleep(1)
            assert st.get("rx_frames", 0) - before > (30 if doppler == 0 else 10)
    finally:
        tb.stop()
        tb.wait()


GRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "walkie_sim.grc")


def test_grc_symbol_rates_match_profiles():
    yaml = pytest.importorskip("yaml")
    with open(GRC) as fh:
        blocks = {b["name"]: b for b in yaml.safe_load(fh)["blocks"]}
    for key, p in PROFILES.items():
        assert eval(blocks["symbol_rate"]["parameters"]["value"], {"profile": key}) == p.symbol_rate


@pytest.mark.skipif(not HAVE_GR or shutil.which("grcc") is None, reason="needs GNU Radio Companion")
def test_grc_flowgraph_compiles(tmp_path):
    subprocess.run(["grcc", "-o", str(tmp_path), GRC], check=True, capture_output=True, timeout=60)
    made = list(tmp_path.glob("*.py"))
    assert len(made) == 4
    for f in made:                      # grcc itself accepts blank parameters: compiling finds them
        compile(f.read_text(), str(f), "exec")
