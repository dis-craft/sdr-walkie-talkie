#!/usr/bin/env python3
"""SDR digital-voice walkie-talkie: entry point.

Examples
  python3 walkie_talkie.py                          # simulator + dashboard
  python3 walkie_talkie.py --profile lr             # long-range profile
  python3 walkie_talkie.py --list-radios            # what is plugged in, and what is missing
  python3 walkie_talkie.py --radio auto             # use the first radio found
  python3 walkie_talkie.py --radio pluto --freq 433.92e6
  python3 walkie_talkie.py --radio uhd --radio-args "type=b200"
  python3 walkie_talkie.py --headless --audio-in none --audio-out none --ptt --duration 10
"""

import argparse
import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from walkie.profiles import DEFAULT_PROFILE, PROFILES  # noqa: E402


def parse(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--radio", "--mode", dest="radio", choices=["sim", "auto", "pluto", "uhd", "soapy", "usrp"], default="sim",
                    help="sim = no hardware (default), auto = first radio found, usrp = same as uhd")
    ap.add_argument("--radio-args", "--usrp-args", dest="radio_args", default="",
                    help='which device: "ip:192.168.2.1" (pluto), "type=b200" or "addr=192.168.10.2" (uhd), '
                         '"driver=lime" (soapy). Default: the first one found')
    ap.add_argument("--list-radios", action="store_true", help="show connected radios and quit")
    ap.add_argument("--ppm", type=float, default=0.0,
                    help="crystal error of this radio (positive = it runs fast); corrects both TX and RX frequency")
    ap.add_argument("--profile", choices=list(PROFILES), default=DEFAULT_PROFILE)
    ap.add_argument("--freq", type=float, default=433.92e6, help="TX and RX frequency (Hz)")
    ap.add_argument("--rx-freq", type=float, default=None, help="separate RX frequency (Hz)")
    ap.add_argument("--tx-gain", type=float, default=None, help="dB (default: a bit above mid-range)")
    ap.add_argument("--rx-gain", type=float, default=None, help="dB (default: a bit above mid-range)")
    ap.add_argument("--tx-antenna", default="TX/RX")
    ap.add_argument("--rx-antenna", default="TX/RX")
    ap.add_argument("--audio-in", default="", help='ALSA/Pulse device, "" = default, "none" = test tone')
    ap.add_argument("--audio-out", default="", help='"" = default device, "none" = discard')
    ap.add_argument("--duplex", action="store_true",
                    help="keep RX on while transmitting: loopback test on one radio, e.g. USRP "
                         "TX/RX port -> 40-60 dB attenuator -> RX2 (use --rx-antenna RX2)")
    ap.add_argument("--sidetone", action="store_true", help="enable mic monitor mixing (same sound card)")
    ap.add_argument("--no-opus-fec", action="store_true", help="disable Opus in-band FEC")
    ap.add_argument("--preamble-ms", type=int, default=80)
    ap.add_argument("--tx-level", type=float, default=0.4)
    ap.add_argument("--esn0", type=float, default=20.0, help="simulator Es/N0 (dB)")
    ap.add_argument("--sim-offset", type=float, default=0.0, help="simulator carrier offset (Hz)")
    ap.add_argument("--sim-ppm", type=float, default=0.0, help="simulator sample-clock error (ppm)")
    ap.add_argument("--sim-fading", type=float, default=0.0, help="simulator Rayleigh Doppler (Hz), 0 = off")
    ap.add_argument("--ptt", action="store_true", help="start transmitting")
    ap.add_argument("--headless", action="store_true", help="no GUI; print telemetry")
    ap.add_argument("--duration", type=float, default=0, help="headless run time (s), 0 = until Ctrl-C")
    ap.add_argument("--log-file", default="",
                    help='TX/RX log (default: a new file in logs/), "none" = console only. Read it with tools/logmon.py')
    ap.add_argument("--tab", default="", help="dashboard tab to open first")
    a = ap.parse_args(argv)
    a.radio = {"usrp": "uhd"}.get(a.radio, a.radio)
    if a.radio == "auto" and a.ptt:
        ap.error("--ptt needs a named radio: --radio auto never starts transmitting by itself")
    return a


def make_config(a):
    from walkie.flowgraph import Config
    return Config(radio=a.radio, radio_args=a.radio_args, ppm=a.ppm, profile=a.profile, tx_freq=a.freq, rx_freq=a.rx_freq or a.freq,
                  tx_gain=a.tx_gain, rx_gain=a.rx_gain,
                  tx_antenna=a.tx_antenna, rx_antenna=a.rx_antenna, audio_in=a.audio_in,
                  audio_out=a.audio_out, sidetone=a.sidetone, duplex=a.duplex, opus_fec=not a.no_opus_fec,
                  preamble_ms=a.preamble_ms, tx_level=a.tx_level, esn0_db=a.esn0,
                  sim_freq_offset_hz=a.sim_offset, sim_ppm=a.sim_ppm, sim_fading_hz=a.sim_fading,
                  ptt=a.ptt, gui=not a.headless)


def run_headless(a):
    from walkie.flowgraph import WalkieTalkie
    from walkie.stats import Stats
    stats = Stats()
    tb = WalkieTalkie(make_config(a), stats)
    tb.start()
    stop = []
    signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    t0 = time.time()
    try:
        while not stop and (a.duration <= 0 or time.time() - t0 < a.duration):
            time.sleep(1.0)
            s = stats.snapshot()
            print(f"t={time.time() - t0:5.1f}s ptt={int(s.get('ptt', 0))} tx_frames={s.get('tx_frames', 0)} "
                  f"rx_frames={s.get('rx_frames', 0)} crc_fail={s.get('rx_crc_fail', 0)} "
                  f"EsN0={s.get('rx_esn0_db', float('nan')):5.1f}dB BER={s.get('rx_ber', 0):.4f} "
                  f"FER={s.get('rx_fer', 0):.3f} fll={s.get('fll_hz', 0):7.1f}Hz "
                  f"costas={s.get('costas_hz', 0):6.1f}Hz T={s.get('ssync_tavg', 0):.4f} "
                  f"tx={s.get('tx_rms_dbfs', -120):.1f}dBFS rx={s.get('rx_rms_dbfs', -120):.1f}dBFS "
                  f"obw={s.get('tx_obw_hz', 0) / 1e3:.1f}kHz jb={s.get('jb_depth', 0)} "
                  f"play={s.get('play_state', '-')} {s.get('jb_stats', '')}", flush=True)
    finally:
        tb.stop()
        tb.wait()
    return stats


def main(argv=None):
    a = parse(argv)
    try:
        import pmt  # noqa: F401  (comes with GNU Radio)
    except ImportError as exc:
        print(f"This Python ({sys.executable}) has no working GNU Radio: {exc}\n" +
              ("Start the app with run_windows.bat instead." if os.name == "nt" else "Install it: sudo apt install gnuradio"), file=sys.stderr)
        return 3
    from walkie import radios, txrxlog
    if a.list_radios:
        print(radios.list_text())
        return 0
    txrxlog.setup(a.log_file)
    if a.headless:
        try:
            run_headless(a)
        except radios.RadioError as exc:
            print(f"\n{exc}", file=sys.stderr)
            return 2
        return 0
    from walkie.gui.main_window import run_gui
    return run_gui(a, make_config(a))


if __name__ == "__main__":
    sys.exit(main())
