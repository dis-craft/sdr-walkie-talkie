"""Radio backends and the receiver front end, without hardware."""

import os
import sys
import time

import numpy as np
import pytest

pytest.importorskip("gnuradio")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, ".."), os.path.join(HERE, "..", "tools"), HERE]
from gnuradio import gr  # noqa: E402

import two_radios  # noqa: E402
import walkie_talkie  # noqa: E402
from rx_sweep import run, tx_samples  # noqa: E402
from walkie import radios  # noqa: E402
from walkie.flowgraph import Config, WalkieTalkie  # noqa: E402
from walkie.profiles import PROFILES, RF_RATE  # noqa: E402
from walkie.receiver import CarrierFinder  # noqa: E402
from walkie.stats import Stats  # noqa: E402


def config(**kw):
    return Config(audio_in="none", audio_out="none", gui=False, **kw)


# ---------------------------------------------------------------- receiver
@pytest.mark.parametrize("key", list(PROFILES))
def test_carrier_finder(key):
    p, rng = PROFILES[key], np.random.default_rng(2)
    x, _ = tx_samples(p, 10, rng)
    noise = np.sqrt(0.16 * RF_RATE / (p.symbol_rate * 10 ** 0.5) / 2)              # Es/N0 = 5 dB
    f = CarrierFinder(p, 40e3, None)
    for offset in (-33e3, 440, 12345):
        y = x * np.exp(2j * np.pi * offset / RF_RATE * np.arange(len(x)))
        y = y + noise * (rng.normal(size=len(y)) + 1j * rng.normal(size=len(y)))
        assert abs(f.measure(y[2000:6000]) - offset) < 30                          # inside the preamble
        assert [f.measure(y[i:i + 4000]) for i in range(20000, len(y) - 4000, 3000)].count(None) == \
            len(range(20000, len(y) - 4000, 3000))                                 # voice data is not a preamble
    n = noise * (rng.normal(size=400000) + 1j * rng.normal(size=400000))
    assert all(f.measure(n[i:i + 4000]) is None for i in range(0, 396000, 4000))


@pytest.mark.parametrize("key,offset,level_db", [("std", 11000, -85), ("c2_1600", -20000, -50)])
def test_receiver_weak_and_off_frequency(key, offset, level_db):
    assert run(PROFILES[key], 8, offset, .012, .02, .02, 40, gear=True, level_db=level_db, lead_s=1.0) < 0.15


# ---------------------------------------------------------------- two radios in conversation
def check_conversation(overs):
    for o in overs:
        assert o["sent"] > 45 and o["decoded"] >= 0.95 * o["sent"], o
        assert o["played"] >= 0.9 * o["sent"] and o["late"] == 0, o                # quick replies are heard
        assert o["own"] == 0, o                                                    # nobody hears himself


def test_two_usrps():
    overs, reports, _ = two_radios.converse("uhd")
    check_conversation(overs)
    for r in reports.values():
        d = r["device"]
        assert (d["bursts"], d["closed"], d["underflows"], d["stray"]) == (2, True, 0, 0)


def test_two_plutos():
    """The real gr-iio driver on simulated Plutos whose crystals are 21 ppm (9 kHz) apart."""
    overs, _, plutos = two_radios.converse("pluto")
    check_conversation(overs)
    for p in plutos:
        assert p["refused"] == [] and p["underflows"] == 0 and len(p["bursts"]) == 2
        assert (p["rx_lo"], p["tx_lo"]) == ("433720000", "433920000")
        on = [(a[0], b[0]) for a, b in zip(p["keyed"], p["keyed"][1:]) if a[1] and a[2] < 80 and a[3] < 1e9]
        assert len(on) == 2                                                        # on the air for the two overs only
        for (key_on, key_off), (start, end) in zip(on, p["bursts"]):
            assert key_on < start and end < key_off < end + 0.3 * p["rate"]


# ---------------------------------------------------------------- choosing a radio
@pytest.fixture
def nothing_connected(monkeypatch):
    for c in radios.BACKENDS.values():
        monkeypatch.setattr(c, "find", staticmethod(lambda: []))
    monkeypatch.setattr(radios, "_plugged", lambda: [])


@pytest.mark.parametrize("kind", ["auto", "uhd", "pluto", "soapy"])
def test_no_radio_is_explained(kind, nothing_connected, monkeypatch, capsys):
    from gnuradio import uhd

    def none(*_):
        raise RuntimeError("LookupError: KeyError: No devices found for ----->\nEmpty Device Address")
    monkeypatch.setattr(uhd, "usrp_sink", none)
    assert walkie_talkie.main(["--radio", kind, "--headless", "--log-file", "none", "--audio-in", "none", "--audio-out", "none"]) == 2
    err = capsys.readouterr().err
    assert " found." in err and "sudo apt install" in err or "udev" in err


def test_list_radios(nothing_connected, monkeypatch, capsys):
    assert walkie_talkie.main(["--list-radios"]) == 0
    assert "No USRP" in capsys.readouterr().out
    monkeypatch.setattr(radios, "_plugged", lambda: [("uhd", "USRP B200/B210")])
    assert "But a USRP B200/B210 is plugged in" in radios.list_text()
    monkeypatch.setattr(radios.UhdRadio, "find", staticmethod(lambda: [radios.Found("uhd", "serial=1", "USRP B200")]))
    assert '--radio uhd --radio-args "serial=1"' in radios.list_text()


def test_command_line():
    assert walkie_talkie.parse(["--mode", "usrp", "--usrp-args", "type=b200"]).radio == "uhd"       # old spelling
    assert walkie_talkie.parse(["--mode", "usrp", "--usrp-args", "type=b200"]).radio_args == "type=b200"
    with pytest.raises(SystemExit):
        walkie_talkie.parse(["--radio", "auto", "--ptt"])                          # auto never transmits by itself


def test_usrp_settings(monkeypatch, tmp_path):
    import usrp_simulator
    air = usrp_simulator.Air(str(tmp_path))
    usrp_simulator.install(monkeypatch.setattr, air)
    st = Stats()
    tb = WalkieTalkie(config(radio="uhd", radio_args="A", ppm=2.0, tx_gain=500, rx_gain=20), st)
    k, s = air.radios["A"]["sink"], air.radios["A"]["source"]
    assert abs(k.set["freq"] * (1 + 2e-6) - 433.92e6) < 1                          # lands on the channel
    assert (k.set["gain"], s.set["gain"]) == (89.75, 20)
    tb.set_tx_freq(10e6)                                                           # out of range: refused, with a message
    assert k.set["freq"] > 433e6 and "out of range" in st.get("warning")
    with pytest.raises(radios.RadioError, match="cannot receive on 10 MHz"):
        WalkieTalkie(config(radio="uhd", radio_args="A", tx_freq=10e6, rx_freq=10e6), Stats())


# ---------------------------------------------------------------- SoapySDR
class _Range:
    def __init__(self, lo, hi):
        self.minimum, self.maximum = lambda: lo, lambda: hi


class SimSoapy(gr.sync_block):
    """gr-soapy's source or sink: a clock, and a record of the settings."""

    def __init__(self, sink, rates):
        gr.sync_block.__init__(self, name="sim_soapy", in_sig=[np.complex64] if sink else None, out_sig=None if sink else [np.complex64])
        self.sink, self.rates, self.gains, self.set, self.loud, self.n, self.t0 = sink, rates, [], {}, 0, 0, None

    def get_sample_rate_range(self, _): return [_Range(*r) for r in self.rates]
    def get_frequency_range(self, _): return [_Range(10e6, 3500e6)]
    def get_gain_range(self, _): return _Range(0, 60)
    def list_antennas(self, _): return ["LNAW"]
    def has_gain_mode(self, _): return True
    def set_gain_mode(self, _, on): pass
    def set_sample_rate(self, _, r): self.set["rate"] = r
    def set_frequency(self, _, f): self.set["freq"] = f
    def set_gain(self, _, g): self.gains.append(g)

    def work(self, input_items, output_items):
        n = len(input_items[0] if self.sink else output_items[0])
        self.t0 = self.t0 or time.time()
        if self.sink:
            self.loud += np.count_nonzero(np.abs(input_items[0]) > 0.01)
        else:
            output_items[0][:] = 0
        self.n += n
        time.sleep(max(0, self.t0 + self.n / self.set["rate"] - time.time() - 0.03 * self.sink))
        return n


def soapy_radio(monkeypatch, driver, rates):
    from gnuradio import soapy
    made = {}
    monkeypatch.setattr(soapy, "source", lambda *a: made.setdefault("rx", SimSoapy(False, rates)))
    monkeypatch.setattr(soapy, "sink", lambda *a: made.setdefault("tx", SimSoapy(True, rates)))
    st = Stats()
    return WalkieTalkie(config(radio="soapy", radio_args=driver), st), made, st


def test_listen_only_radio(monkeypatch):
    tb, made, st = soapy_radio(monkeypatch, "rtlsdr", [(225001, 300000), (900001, 3200000)])
    assert "tx" not in made and made["rx"].set == {"rate": 1_000_000, "freq": 433.92e6 - 250e3}
    tb.start()
    tb.set_ptt(True)
    time.sleep(0.5)
    tb.stop()
    tb.wait()
    assert st.get("tx_frames", 0) == 0 and not st.get("ptt") and "only receive" in st.get("warning")


def test_soapy_transmitter(monkeypatch):
    tb, made, st = soapy_radio(monkeypatch, "driver=lime", [(100e3, 61.44e6)])
    tx = made["tx"]
    assert tx.set["rate"] == 2_000_000 and tx.gains[-1] == 0                       # silent until PTT
    tb.start()
    time.sleep(0.7)
    assert tx.loud == 0
    tb.set_ptt(True)
    time.sleep(1.0)
    assert tx.gains[-1] == 33
    tb.set_ptt(False)
    time.sleep(1.0)
    tb.stop()
    tb.wait()
    assert tx.gains[-1] == 0 and tx.loud > 1_000_000


def test_pick_rate():
    assert radios.pick_rate([(2e6, 20e6)], 2e6) == 2_000_000
    assert radios.pick_rate([(2.5e6, 2.5e6), (10e6, 10e6)], 800e3) == 10_000_000
    assert radios.pick_rate([(48e3, 192e3)], 800e3) == 0
