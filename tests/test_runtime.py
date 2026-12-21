"""Tests that need libopus / libcodec2 / GNU Radio (skipped when missing)."""

import ctypes.util
import os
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
