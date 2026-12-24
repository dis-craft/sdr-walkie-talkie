"""Can this Python run the walkie-talkie? Exit code 0 = yes. Used by setup_windows.bat."""
import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NEEDED = ("numpy", "pmt", "PyQt5.QtWidgets", "gnuradio.gr", "gnuradio.audio", "gnuradio.qtgui", "gnuradio.uhd", "gnuradio.iio")


def problems():
    bad = []
    for name in NEEDED:
        try:
            importlib.import_module(name)
        except Exception as exc:        # a DLL conflict is not always an ImportError
            bad.append(f"{name}: {exc}")
    if bad:
        return bad
    from gnuradio import gr
    if not gr.version().lstrip("v").startswith("3.10"):
        bad.append(f"GNU Radio {gr.version()} found, 3.10 needed")
    try:
        from walkie.codecs import OpusCodec
        from walkie.profiles import PROFILES
        OpusCodec(PROFILES["std"])
    except Exception as exc:
        bad.append(f"Opus voice codec: {exc}")
    return bad


if __name__ == "__main__":
    found = problems()
    for line in found:
        print("     -", line)
    if not found:
        from gnuradio import gr
        print("     GNU Radio", gr.version(), "works")
    sys.exit(1 if found else 0)
