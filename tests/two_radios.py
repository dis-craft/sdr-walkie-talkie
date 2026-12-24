#!/usr/bin/env python3
"""Two complete walkie-talkies talking to each other, on simulated radios.

    python3 tests/two_radios.py uhd            # or pluto; optional: profile
Each radio is a process of its own, as in real life: unrelated clocks and sequence numbers.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
# A talks, B answers after 0.8 s, A answers fast (0.35 s), then a pause and B again
PTT = {"A": [[1.5, 3.5], [6.65, 8.65]], "B": [[4.3, 6.3], [11.5, 13.5]]}
CHECK = [1.4, 4.25, 6.6, 9.4, 14.7]             # each between two overs, when everything has been played
OVERS = "ABAB"


def radio(kind, name, profile, t0, folder, seq):
    """One radio: follow the push-to-talk schedule, then print counters as JSON."""
    from walkie import txrxlog
    from walkie.flowgraph import Config, WalkieTalkie
    from walkie.stats import Stats
    t0, args = float(t0), name
    if kind == "uhd":
        import usrp_simulator
        air = usrp_simulator.Air(folder, t0, offset_hz={"A": -900.0, "B": 900.0}[name])
        usrp_simulator.install(setattr, air)
    elif kind == "pluto":
        args = {"A": "ip:127.0.0.2", "B": "ip:127.0.0.3"}[name]
    txrxlog.setup(os.path.join(folder, name + ".log"), console=False)
    st = Stats()
    tb = WalkieTalkie(Config(radio=kind, radio_args=args, profile=profile, audio_in="none", audio_out="none", gui=False), st)
    tb.vtx.seq = int(seq)
    events = sorted([(a, "on") for a, _ in PTT[name]] + [(b, "off") for _, b in PTT[name]] + [(c, "check") for c in CHECK])
    tb.start()
    out = []
    for t, what in events:
        time.sleep(max(0, t0 + t - time.time()))
        if what == "check":
            out.append(dict(tx=st.get("tx_frames", 0), rx=st.get("rx_frames", 0), **tb.jb.stats))
        else:
            tb.set_ptt(what == "on")
    tb.stop()
    tb.wait()
    res = dict(checks=out, warning=st.get("warning"))
    if kind == "uhd":
        k, s = air.radios[name]["sink"], air.radios[name]["source"]
        res["device"] = dict(bursts=len(k.bursts), closed=all(b[1] for b in k.bursts), underflows=k.underflows,
                             overflows=s.overflows, stray=k.orphans, freq=[k.set["freq"], s.set["freq"]])
    print("RESULT " + json.dumps(res))


def converse(kind, profile="std", log_dir=None):
    """Returns (overs, reports, simulator report). overs: one dict per over with what became of it."""
    folder, simulator = tempfile.mkdtemp(dir="/dev/shm" if os.path.isdir("/dev/shm") else None), None
    try:
        if kind == "pluto":
            simulator = subprocess.Popen([sys.executable, os.path.join(HERE, "pluto_simulator.py"), "--report"],
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            time.sleep(1.5)
        t0 = time.time() + 5                    # both radios must be up by then
        procs = {n: subprocess.Popen([sys.executable, os.path.abspath(__file__), "--radio", kind, n, profile, repr(t0), folder, str(seq)],
                                     stdout=subprocess.PIPE, text=True) for n, seq in (("A", 65500), ("B", 40000))}
        rep = {}
        for n, p in procs.items():
            text = p.communicate(timeout=60)[0]
            rep[n] = json.loads([ln for ln in text.splitlines() if ln.startswith("RESULT ")][-1][7:])
        emu = None
        if simulator:
            simulator.send_signal(signal.SIGTERM)
            emu = json.loads(simulator.communicate(timeout=10)[0])
        overs = []
        for i, who in enumerate(OVERS):
            other = "B" if who == "A" else "A"
            d = {n: {k: rep[n]["checks"][i + 1][k] - rep[n]["checks"][i][k] for k in rep[n]["checks"][0]} for n in "AB"}
            overs.append(dict(who=who, sent=d[who]["tx"], decoded=d[other]["rx"], played=d[other]["played"] + d[other]["fec"],
                              concealed=d[other]["plc"], late=d[other]["late"], own=d[who]["played"] + d[who]["fec"] + d[who]["rx"]))
        return overs, rep, emu
    finally:
        if log_dir:
            for n in "AB":
                shutil.copy(os.path.join(folder, n + ".log"), os.path.join(log_dir, f"{kind}_{n}.log"))
        if simulator:
            simulator.kill()
        shutil.rmtree(folder)


if __name__ == "__main__":
    if sys.argv[1] == "--radio":
        radio(*sys.argv[2:])
    else:
        result, reports, simulated = converse(sys.argv[1], *sys.argv[2:4])
        for o in result:
            print("{who}: sent {sent}, decoded {decoded}, played {played}, concealed {concealed}, late {late}, own frames heard {own}".format(**o))
        for name, r in reports.items():
            print(name, r.get("device") or "", r["warning"] or "")
        for name, r in zip("AB", simulated or []):
            print(name, {k: v for k, v in r.items() if k not in ("t0", "keyed")})
