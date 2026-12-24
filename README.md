# SDR Walkie-Talkie

Narrowband digital-voice transceiver for USRP and ADALM-Pluto radios, built on GNU Radio 3.10. It combines low-bitrate speech coding with a coherent QPSK modem, and includes a channel simulator and a real-time monitoring dashboard.

![Dashboard: signal chain](docs/img/tab1.png)

## Contents

- [Features](#features)
- [Hardware support](#hardware-support)
- [Installation](#installation)
- [Usage](#usage)
- [Architecture](#architecture)
- [Performance](#performance)
- [Development](#development)
- [Known limitations](#known-limitations)
- [Documentation](#documentation)
- [Regulatory notice](#regulatory-notice)

## Features

- **Speech coding:** Opus at 6–16 kb/s, Codec2 at 1.6–3.2 kb/s
- **Modem:** Gray-coded QPSK, rate-1/2 K=7 convolutional code with soft-decision Viterbi decoding, block interleaving, CRC-16
- **Synchronisation:** automatic carrier acquisition up to ±40 kHz, Gardner timing recovery, per-frame sync word, feed-forward phase tracking
- **Push-to-talk:** transmitter disabled between transmissions (burst mode on USRP, LO power-down on Pluto)
- **Channel simulator:** AWGN, carrier offset, sample-clock error and Rayleigh fading; no radio required
- **Dashboard:** signal chain, spectrum, constellation, RF power, link budget and receiver state, with live controls
- **Logging:** per-frame TX/RX logs and an analysis tool for loss and concealment

### Profiles

| Profile | Codec | Symbol rate | Bandwidth | Sensitivity (calculated, B210) |
|---|---|---|---|---|
| `hd` | Opus 16 kb/s | 20 ksym/s | 25 kHz | −117 dBm |
| `std` (default) | Opus 10 kb/s | 12.5 ksym/s | 15.6 kHz | −119 dBm |
| `lr` | Opus 6 kb/s | 8 ksym/s | 10 kHz | −121 dBm |
| `c2_3200` | Codec2 3.2 kb/s | 5 ksym/s | 6.25 kHz | −123 dBm |
| `c2_1600` | Codec2 1.6 kb/s | 4 ksym/s | 5 kHz | −124 dBm |

## Hardware support

| Radio | Option | Mode | Validation |
|---|---|---|---|
| USRP (B2xx, N2xx, X3xx, E3xx) | `--radio uhd` | TX/RX | Single-device over-the-air loopback on a B210; simulated two-radio link |
| ADALM-Pluto (325–3800 MHz) | `--radio pluto` | TX/RX | Single-device loopback with [open frame-loss issue](#known-limitations); simulated two-radio link |
| LimeSDR, bladeRF | `--radio soapy` | TX/RX | Configuration and PTT logic only |
| RTL-SDR, HackRF, Airspy | `--radio soapy` | RX only | Configuration only |

A link between two physical radios has not yet been validated.

## Installation

### Ubuntu 24.04

```bash
sudo apt install git gnuradio uhd-host python3-numpy python3-pyqt5 python3-pytest libopus0 libcodec2-1.2
git clone https://github.com/dis-craft/sdr-walkie-talkie.git
cd sdr-walkie-talkie
python3 -m pytest -q tests
```

### Windows 10/11

Requires [Git](https://git-scm.com/download/win).

```bat
git clone https://github.com/dis-craft/sdr-walkie-talkie.git C:\walkie
cd C:\walkie
.\run_windows.bat
```

The first run locates a compatible GNU Radio installation or installs a separate copy (628 MB download), runs a self-test, and installs the USRP firmware and driver.

- Always launch through `run_windows.bat`, which selects the correct Python environment. Command-line options are passed through.
- For a non-standard GNU Radio location, run `.\setup_windows.bat "D:\path\to\radioconda"`.
- ADALM-Pluto requires the [Analog Devices USB driver](https://github.com/analogdevicesinc/plutosdr-m2k-drivers-win/releases/latest).

## Usage

```bash
python3 walkie_talkie.py                                      # simulator and dashboard
python3 walkie_talkie.py --list-radios                        # detect connected radios
python3 walkie_talkie.py --radio uhd --freq 145.0e6 --tx-gain 60
python3 walkie_talkie.py --radio pluto --freq 433.92e6
```

Hold <kbd>Space</kbd> to transmit.

> **Caution:** For initial hardware tests, connect TX to RX by cable with 40–60 dB of attenuation. See the [bench test procedure](docs/HANDOFF.md).

### Common options

| Option | Description |
|---|---|
| `--radio` | `sim` (default), `auto`, `uhd`, `pluto` or `soapy` |
| `--radio-args` | Device selector, e.g. `"serial=..."`, `"addr=192.168.10.2"`, `ip:192.168.2.1`, `"driver=lime"` |
| `--profile` | Voice and modem profile |
| `--freq`, `--rx-freq` | TX/RX frequency, and optional separate RX frequency (Hz) |
| `--tx-gain`, `--rx-gain` | Gain (dB) |
| `--ppm` | Local oscillator correction |
| `--headless` | Run without the dashboard and print telemetry |

Run `python3 walkie_talkie.py --help` for the full list.

### Simulated two-radio link

Run each command in a separate terminal.

```bash
# USRP
python3 tests/usrp_simulator.py A
python3 tests/usrp_simulator.py B

# ADALM-Pluto, using the real driver
python3 tests/pluto_simulator.py
python3 walkie_talkie.py --radio pluto --radio-args ip:127.0.0.2
python3 walkie_talkie.py --radio pluto --radio-args ip:127.0.0.3
```

### GNU Radio Companion

```bash
gnuradio-companion walkie_sim.grc
```

The flowgraph runs the complete simulated link using the same modem code. Keep it in the repository root, since its Python blocks import `walkie/`. Use the microphone source with Codec2 profiles; they do not reproduce the test tone.

### Logs

Each run writes `logs/txrx_<time>_<pid>.log`.

```bash
python3 tools/logmon.py             # summarise the latest log
python3 tools/logmon.py --follow    # monitor live
```

## Architecture

```mermaid
flowchart LR
  subgraph TX[Transmit]
    direction LR
    A[Audio input] --> B[Opus / Codec2] --> C[Sequence no. + CRC-16] --> D[Convolutional code] --> E[Interleave + whiten] --> F[QPSK + sync word] --> G[RRC filter + burst control]
  end
  subgraph RX[Receive]
    direction LR
    I[Carrier acquisition + FLL] --> J[Matched filter + timing] --> K[Frame sync + phase] --> L[De-whiten + deinterleave] --> M[Viterbi + CRC check] --> N[Jitter buffer + decoder] --> O[Audio output]
  end
  G --> H[Radio or channel simulator] --> I
```

| Stage | Implementation | Module |
|---|---|---|
| Audio front end | 16 kHz sampling, 150 Hz–7 kHz band-pass, soft limiter | [flowgraph.py](walkie/flowgraph.py) |
| Speech codec | Opus or Codec2 | [codecs.py](walkie/codecs.py) |
| Channel coding | Rate-1/2 K=7 convolutional code, interleaver, whitening, soft-decision Viterbi | [fec.py](walkie/fec.py) |
| Framing and modulation | 32-symbol sync word, Gray-coded QPSK, root-raised-cosine shaping (α = 0.25), Viterbi & Viterbi phase estimation | [modem.py](walkie/modem.py) |
| Burst control | 80 ms two-tone preamble, PTT keying | [gr_blocks.py](walkie/gr_blocks.py) |
| Receiver front end | FFT carrier search, channel filter, AGC, FLL, Gardner timing loop | [receiver.py](walkie/receiver.py) |
| Playback | Two-frame jitter buffer, loss concealment, clock-drift compensation | [jitter.py](walkie/jitter.py) |
| Radio drivers | UHD, gr-iio and SoapySDR back ends; offset tuning to avoid the DC spur | [radios.py](walkie/radios.py) |

### Frame format (`std`, 40 ms)

| Field | Size |
|---|---|
| Speech payload | 50 bytes |
| Sequence number + CRC-16 | 2 + 2 bytes |
| Coded bits, including 6 tail bits | 876 bits (438 symbols) |
| Sync word | 32 symbols |
| Padding | 30 symbols |
| **Total** | **500 symbols (12.5 ksym/s)** |

## Performance

With ideal synchronisation, the modem needs 3–4.5 dB Es/N0 for under 1 % frame loss, depending on the profile. The complete receiver currently needs more (see [Known limitations](#known-limitations)). End-to-end latency is about 250 ms.

The following simulator results use the `std` profile and a test tone, with three 25-second runs per condition:

| Condition | Arguments | Frame loss |
|---|---|---|
| Es/N0 8 dB | `--esn0 8` | 0.2 % |
| Es/N0 6 dB | `--esn0 6` | 3 % |
| Es/N0 5 dB | `--esn0 5` | 10 % |
| Es/N0 3 dB | `--esn0 3` | 54 % |
| 4 kHz carrier offset | `--esn0 12 --sim-offset 4000` | None |
| 100 ppm clock error | `--esn0 12 --sim-ppm 100` | None |
| 5 Hz Rayleigh fading | `--esn0 12 --sim-fading 5` | 19 % |

Predicted range at 145 MHz with the `std` profile and a 5 W amplifier:

| Configuration | Range |
|---|---|
| Handheld to handheld | 3–4 km |
| Handheld to 10 m mast | 9 km |
| Mast to mast | 26 km (radio horizon) |

These ranges are model estimates, not field measurements. Without an amplifier (about 10 mW), expect less than 1 km. See the [engineering report](docs/REPORT.md) for methodology.

## Development

```bash
python3 -m pytest -q tests
```

```
walkie_talkie.py    Command-line entry point
walkie_sim.grc      GNU Radio Companion flowgraph
walkie/             Modem, codecs, receiver, radio drivers and flowgraph
walkie/gui/         Dashboard
tests/              Test suite and radio simulators
tools/              Log analysis, modem benchmarks and test container
docs/               Engineering report and test procedures
```

### Using the modem as a library

`walkie/modem.py`, `fec.py` and `profiles.py` depend only on NumPy and carry arbitrary payloads:

```python
import numpy as np
from walkie.modem import Deframer, FrameCodec
from walkie.profiles import PROFILES

profile = PROFILES["std"]
encoder, decoder = FrameCodec(profile), Deframer(profile)

payload = b"example payload".ljust(profile.payload_bytes)
symbols = np.concatenate([encoder.encode(n, payload)[0] for n in range(5)])

for frame in decoder.push(symbols):
    if frame["ok"]:
        print(frame["seq"], frame["payload"])
```

### Extending

- **Profiles:** add a `Profile` to [profiles.py](walkie/profiles.py) and its Es/N0 threshold to `REQ_ESN0_DB` in [linkbudget.py](walkie/linkbudget.py). The symbol rate must divide 200,000.
- **Radios:** implement the interface documented at the top of [radios.py](walkie/radios.py).

## Known limitations

- **Weak-signal performance:** carrier tracking in the current receiver loses frames near threshold, about 10 % at 5 dB Es/N0 in the `std` profile. The calculated sensitivity and range figures assume a 5 dB threshold and are therefore optimistic.
- **Pluto frame loss:** single-device loopback at 2482.5 MHz lost 17 % of frames at 18 dB Es/N0. The cause is under investigation.
- **Carrier search range:** acquisition is limited to ±40 kHz. Two Plutos can exceed this at higher frequencies; use `--ppm` to correct each radio.
- **Opus in-band FEC:** libopus 1.4 omits redundant frames at 16 kb/s and below, so lost frames are concealed rather than recovered, even when logged as `rebuilt`. In the `std` profile, enabling FEC also reduces audio bandwidth from 8 kHz to 4 kHz; use `--no-opus-fec` to avoid this.

## Documentation

- [Engineering report](docs/REPORT.md): design rationale, measurements, frequency selection and range analysis
- [Setup and test procedures](docs/HANDOFF.md): bench and over-the-air testing, calibration and troubleshooting

## Regulatory notice

Users are responsible for complying with local spectrum regulations. Transmit only on frequencies and at power levels permitted by your licence or by applicable licence-exempt rules.
