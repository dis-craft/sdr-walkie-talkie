# SDR Walkie-Talkie

This is a long-range digital-voice walkie-talkie for a **USRP** with **GNU Radio 3.10**. It has a live dashboard that shows everything from your voice waveform to the bits on air, the modulation, the bandwidth and the RF power in watts and dBm.

![Dashboard: signal chain](docs/img/tab1.png)

## What it does

- **Digital voice.** Opus wideband at 6–16 kb/s, or Codec2 at 1.6–3.2 kb/s for maximum range.
- **Robust modem:**
  - coherent Gray-coded QPSK
  - soft-decision K=7 convolutional FEC
  - CRC-16 and interleaving
  - sync anchored on every frame, with feed-forward carrier tracking
- **Decodes clean voice down to about Es/N0 = 5 dB.** Sensitivity with a bare B210 is −117 to −124 dBm, depending on profile.
- **Push-to-talk in UHD burst mode.** The transmitter is truly off between overs.
- **Jitter buffer** with Opus FEC recovery and loss concealment.
- **Channel simulator** for noise, carrier offset, clock error and fading, so you can test everything without a radio.
- **Dashboard** with 9 tabs and about 30 live controls: signal chain, voice, bits and frames, modulation, spectrum and bandwidth, RF power and range calculator, receiver sync, help, and a live TX/RX log.
- **GNU Radio Companion flowgraph** (`walkie_sim.grc`) of the whole simulated link, using the same modem code.
- **TX/RX logs** of every frame, and a monitor that matches what was sent with what was received.

| Profile | Voice | Symbol rate | Bandwidth | Sensitivity |
|---|---|---|---|---|
| `hd` | Opus 16 kb/s | 20 ksym/s | 25 kHz | −117 dBm |
| `std` (default) | Opus 10 kb/s | 12.5 ksym/s | 15.6 kHz | −119 dBm |
| `lr` | Opus 6 kb/s | 8 ksym/s | 10 kHz | −121 dBm |
| `c2_3200` | Codec2 3.2 kb/s | 5 ksym/s | 6.25 kHz | −123 dBm |
| `c2_1600` | Codec2 1.6 kb/s | 4 ksym/s | 5 kHz | −124 dBm |

## Quick start (Ubuntu 24.04)

```bash
sudo apt install gnuradio uhd-host python3-numpy python3-pyqt5 python3-pytest libopus0 libcodec2-1.2
python3 -m pytest -q tests                       # self-test

python3 walkie_talkie.py                         # simulator + dashboard (hold SPACE to talk)
python3 walkie_talkie.py --profile lr            # long-range profile
python3 walkie_talkie.py --mode usrp --usrp-args "type=b200" --freq 145.0e6 --tx-gain 60
python3 walkie_talkie.py --help                  # all options
```

### In GNU Radio Companion, without a radio

```bash
gnuradio-companion walkie_sim.grc                # press Run (F6), then hold PUSH TO TALK
```

It starts with a test tone; set *Voice source* to *Microphone* to talk (use headphones, or the speaker feeds back into the mic). Move *Es/N0*, *Carrier offset*, *Clock error* and *Fading* while it runs. To change the profile, edit the `profile` parameter block. The Codec2 profiles (`c2_*`) only reproduce speech, so the test tone sounds faint or silent there: use the microphone. Keep the file in the repository root, because its Python blocks import `walkie/`.

### Logs

Every run (dashboard, headless or GRC) writes `logs/txrx_<time>_<pid>.log`. To see what was sent, received, lost and concealed in each over:

```bash
python3 tools/logmon.py                          # newest log
python3 tools/logmon.py --follow                 # live, one line per over
```

For a first USRP test, use a cable with 40–60 dB of attenuation before any antenna. See [docs/HANDOFF.md](docs/HANDOFF.md).

## Documentation

- [docs/REPORT.md](docs/REPORT.md): design, what was wrong with the original Pluto flowgraph, measured results, frequency choice and range estimates.
- [docs/HANDOFF.md](docs/HANDOFF.md): setup, bench and over-the-air test procedure, calibration, troubleshooting.
- `docs/img/`: screenshots of every dashboard tab.

## Frequency and range in one paragraph

Antenna height and TX power matter most, then the profile, then frequency. **VHF 144–146 MHz** (amateur licence) gives the best range over terrain and foliage. Without a licence, use only your country's licence-free bands and power limits, such as 865–867 MHz in India or 433.92 MHz at about 10 mW. With a 5 W amplifier, the model predicts these ranges at 145 MHz with the `std` profile:

| Setup | Range |
|---|---|
| Handheld to handheld | about 3–4 km |
| Handheld to a 10 m mast | about 9 km |
| Mast to mast | about 26 km (radio horizon) |

A bare USRP (about 10 mW) reaches under 1 km. Details are in the report.

## Layout

```
walkie_talkie.py        entry point / CLI
walkie/                 modem, FEC, codecs, jitter buffer, link budget, GNU Radio blocks, flowgraph
walkie/gui/             dashboard
walkie_sim.grc          the simulated link for GNU Radio Companion
tools/                  logmon.py (log monitor), modem_sim.py, rx_sweep.py (FER measurements), Dockerfile (test environment)
tests/                  pytest suite
docs/                   report, handoff, screenshots
```

## Licence and legal

Transmit only on frequencies and at power levels your licence or local regulations allow.
