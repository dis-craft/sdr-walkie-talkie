#!/usr/bin/env python3
"""Monitor a TX/RX log: match every transmitted frame with what the receiver got.

    python3 tools/logmon.py                 # newest log in logs/
    python3 tools/logmon.py --follow        # live, one line per over
    python3 tools/logmon.py logs/x.log --max-loss 3   # exit code 1 if any over loses more than 3 %

TX and RX lines must be in the same log (simulator, or one radio with --duplex).
"""
import argparse
import glob
import os
import statistics
import sys
import time
from datetime import datetime

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class Monitor:
    def __init__(self):
        self.overs, self.where = [], {}      # where: seq -> newest over that sent it

    def feed(self, line):
        """Returns an over when its results are complete, else None."""
        f = line.split()
        if len(f) < 4 or f[2] not in ("TX", "RX", "PLAY"):
            return None
        t = datetime.fromisoformat(f"{f[0]} {f[1]}").timestamp()
        kw = dict(x.split("=", 1) for x in f[4:] if "=" in x)
        side, ev = f[2], f[3]
        cur = self.overs[-1] if self.overs else None
        if side == "TX" and ev == "START":
            done = cur if cur and not cur["done"] else None
            if done:
                done["done"] = True
            self.overs.append(dict(n=len(self.overs) + 1, t=t, tx={}, rx={}, esn0=[], err=0, bits=0, bad=0,
                                   PLC=0, FEC=0, LATE=0, SKIP=0, tend=None, done=False))
            return done
        if cur is None:
            return None
        if side == "TX" and ev == "FRAME":
            cur["tx"][int(kw["seq"])] = t
            self.where[int(kw["seq"])] = cur
        elif side == "TX" and ev == "END":
            cur["tend"] = t
        elif side == "RX" and ev == "FRAME":
            o = self.where.get(int(kw["seq"]))
            if o:
                o["rx"][int(kw["seq"])] = t
                o["esn0"].append(float(kw["esn0"]))
                o["err"] += int(kw["biterr"])
                o["bits"] += int(kw["bits"])
        elif side == "RX" and ev == "BADCRC" and cur["tend"] is None:
            cur["bad"] += 1
        elif side == "PLAY" and ev in ("PLC", "FEC", "LATE", "SKIP"):
            cur[ev] += 1
        elif side == "PLAY" and ev == "END":
            cur["PLC"] -= int(kw["tail"])               # the fade-out after the last frame is not loss
        if cur["tend"] and not cur["done"] and t - cur["tend"] > 1.0:
            cur["done"] = True
            return cur
        return None

    @staticmethod
    def loss(o):
        return 100 * (1 - len(o["rx"]) / len(o["tx"])) if o["tx"] else 0.0

    def report(self, o):
        miss = sorted(set(o["tx"]) - set(o["rx"]), key=lambda s: o["tx"][s])
        lat = [1e3 * (o["rx"][s] - o["tx"][s]) for s in o["rx"] if s in o["tx"]]
        first = next(iter(o["tx"]), 0)
        where = f" at frame {','.join(str((s - first) & 0xFFFF) for s in miss[:8])}{'...' if len(miss) > 8 else ''}" if miss else ""
        return (f"over {o['n']:2d}: sent {len(o['tx']):4d} received {len(o['rx']):4d} lost {len(miss):3d} "
                f"({self.loss(o):.1f} %){where} | Es/N0 {statistics.mean(o['esn0']) if o['esn0'] else float('nan'):.1f} dB "
                f"raw BER {100 * o['err'] / max(o['bits'], 1):.2f} % | TX->RX {statistics.median(lat) if lat else 0:.0f} ms "
                f"(max {max(lat, default=0):.0f}) | speaker: plc {o['PLC']} fec {o['FEC']} late {o['LATE']} skipped {o['SKIP']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log", nargs="?", help="log file (default: newest in logs/)")
    ap.add_argument("--follow", action="store_true", help="keep reading as the log grows")
    ap.add_argument("--max-loss", type=float, default=None, help="exit 1 if any over loses more than this %%")
    a = ap.parse_args()
    path = a.log or max(glob.glob(os.path.join(ROOT, "logs", "*.log")), key=os.path.getmtime, default=None)
    if not path:
        sys.exit("no log found: run walkie_talkie.py or walkie_sim.grc first")
    print(f"reading {path}")
    m = Monitor()
    with open(path) as fh:
        buf = ""
        try:
            while True:
                buf += fh.readline()
                if buf.endswith("\n"):
                    o = m.feed(buf)
                    buf = ""
                    if o:
                        print(m.report(o), flush=True)
                elif a.follow:
                    time.sleep(0.1)
                else:
                    break
        except KeyboardInterrupt:
            pass
    for o in m.overs:
        if not o["done"]:
            print(m.report(o) + "  (still open at end of log)")
    if not m.overs:
        print("nothing was transmitted in this log")
    tx, rx = sum(len(o["tx"]) for o in m.overs), sum(len(o["rx"]) for o in m.overs)
    print(f"total: {len(m.overs)} overs, sent {tx}, received {rx}, lost {tx - rx}")
    if a.max_loss is not None and (not m.overs or any(m.loss(o) > a.max_loss for o in m.overs)):
        sys.exit(1)


if __name__ == "__main__":
    main()
