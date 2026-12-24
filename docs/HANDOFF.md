# Handoff: continuing on Ubuntu with GNU Radio and a USRP or Pluto

This is the checklist for picking the project up on the Ubuntu machine. It covers what is done, what still needs real hardware, the exact commands, and where to look when something misbehaves. Background and measurements are in [REPORT.md](REPORT.md).

## Status

| Area | State |
|---|---|
| Modem, FEC, framing, jitter buffer, link budget | Done; unit tests pass |
| Opus and Codec2 through ctypes | Done; tested with the Ubuntu 24.04 libraries |
| Full GNU Radio chain in the channel simulator | Done; real-time, tested with noise, offset, clock error and fading |
| GNU Radio Companion flowgraph `walkie_sim.grc` (simulator) | Done; all five profiles run and decode |
| TX/RX logs and `tools/logmon.py` | Done |
| Dashboard (9 tabs, live controls) | Done; rendered and checked in Ubuntu 24.04 (offscreen) |
| **USRP (UHD blocks, burst tags, antennas, gains)** | Two simulated USRPs hold a conversation without a lost frame. On hardware, one B210 receiving its own signal over the air (2482.5 MHz, `std`, test tone) decoded 299 of 301 frames at 29 dB Es/N0 with no bit errors; the last 2 were cut off when the run stopped. **Two physical radios not yet tested.** Stage 2 below |
| **ADALM-Pluto (gr-iio)** | Same, with the real driver on two simulated Plutos. On hardware, one Pluto receiving its own signal (2482.5 MHz, `std`) decoded 410 of 495 frames at 18 dB Es/N0. **The 17 % frame loss is unexplained, and two physical radios are not yet tested.** Stage 2b below |
| Other radios (SoapySDR) | Settings and push-to-talk logic tested against simple simulated blocks. **Never run on hardware** |
| **Real microphone and speaker (ALSA/Pulse/PipeWire)** | Works through the sound server with virtual devices (speech in, speech out). **Not yet checked with a physical mic and speaker.** Stage 1 below |
| dBm and W readings | Estimates from datasheet presets until calibrated (stage 3) |

## 0. Install (Ubuntu 24.04 recommended: it ships GNU Radio 3.10.9.2, the version tested)

```bash
sudo apt update
sudo apt install gnuradio uhd-host python3-numpy python3-pyqt5 python3-pytest libopus0 libcodec2-1.2
#   Ubuntu 22.04: libcodec2-1.0 instead of libcodec2-1.2
sudo uhd_images_downloader            # FPGA/firmware images for the USRP
git clone https://github.com/dis-craft/pluto-sdr-walkie-talkie.git
cd pluto-sdr-walkie-talkie
gnuradio-config-info --version        # needs 3.10.x
```

No pip packages are needed.

## 1. Without radio hardware

```bash
python3 -m pytest -q tests            # expect: 54 passed (about 70 s; close other programs, it runs in real time)

# Simulator + dashboard. Hold SPACE to talk; you hear yourself through the simulated channel
python3 walkie_talkie.py

# Headless loopback with a test tone, prints telemetry once a second
python3 walkie_talkie.py --headless --audio-in none --audio-out none --ptt --esn0 8 --sim-offset 600 --duration 15
```

Things to check:
- **Microphone and speaker.**
  - On the *2 Voice* tab the mic level should be −20 to −10 dBFS while you speak.
  - In simulation the decoded voice plays back with about 250 ms delay.
  - If the default device fails, list devices with `arecord -l` / `aplay -l` and try one of these:
    - `--audio-in pulse --audio-out pulse` (works with PipeWire too)
    - `--audio-in plughw:0,0`
  - `aU` / `aO` printouts mean audio under- or overruns.
- **Signal quality.** Move the simulator SNR down to 6, 5, then 4 dB and listen. At 5 dB the voice should still be clean; at 3 dB it breaks up. The *Frame loss* figure should follow the table in REPORT.md §4.2.
- **Fading.** Try Doppler 5–20 Hz and hear how Opus FEC and PLC cover the losses (the *2 Voice* tab counts voice / fec / plc).
- **Profiles.** Switch profiles in the left panel (*Apply & restart*). Compare `hd`, `std`, `lr` and the Codec2 profiles.

## 2. USRP bench test over cable (do this before any antenna)

```bash
python3 walkie_talkie.py --list-radios    # says what is missing if nothing is found
uhd_find_devices                      # must list your USRP
uhd_usrp_probe                        # check daughterboard, frequency range, antenna names
```

If `uhd_find_devices` only works with sudo, the udev rules are missing. Reinstall `uhd-host`, then reconnect the USB.

For a networked N2xx/X3xx, give the PC a static IP (for example 192.168.10.1/24) and pass `--radio-args "addr=192.168.10.2"`.

**Option A: one USRP, loopback.**

> ⚠️ Never connect TX straight into RX. A B210 RX is damaged above about 0 dBm, and its TX can reach +10 dBm.

Connect: **TX/RX port → 40–60 dB of attenuators → RX2 port**.

```bash
python3 walkie_talkie.py --radio uhd --radio-args "type=b200" --freq 433.92e6 \
    --rx-antenna RX2 --duplex --tx-gain 50 --rx-gain 30
```

`--duplex` keeps the receiver running while you transmit. Normally RX mutes during PTT.

**Option B: two USRPs or two PCs (the real walkie-talkie setup).**
- Connect each unit's TX/RX port through 40–60 dB of attenuation to the other unit's TX/RX port. A power combiner or a 3-way splitter works.
- Run `python3 walkie_talkie.py --radio uhd ...` on both, with default antennas (`TX/RX` for TX and RX, switched by the T/R switch).
- Press PTT on one side and listen on the other.

Check on the dashboard, in this order:
1. **TRANSMIT** lights only while PTT is held. With PTT released, *5 Spectrum* on the other unit should show no carrier: the burst mode works.
2. *4 Modulation*: four tight constellation clusters; the eye is open.
3. *7 Receiver sync*: carrier error settles; FLL mode shows `tuned to preamble`, then `track (narrow)`. A crystal offset of a few ppm is normal (about 1 kHz at 433 MHz).
4. Increase the attenuation until frames start to drop. Note the RX level in dBm and the Es/N0 at the threshold; it should be about 5 dB. This is your measured sensitivity. Compare it with *6 RF power & range*.

Things the simulated USRP can't tell you, so check them here:
- `U` or `L` at the start of an over (transmit timing on the real USB connection)
- whether a quick reply is cut off. The receiver stays muted until 0.1 s after the last sample was due to leave (`hang_s` in `walkie/radios.py`)
- the receive oscillator is tuned 300 kHz above the channel, so *5 Spectrum* should show no spike in the middle

## 2b. Pluto bench test over cable

The Pluto has separate TX and RX connectors and no T/R switch. **Never connect TX straight to RX.**

```bash
python3 walkie_talkie.py --list-radios    # expect: --radio pluto --radio-args "usb:..." or "ip:192.168.2.1"
python3 walkie_talkie.py --radio pluto --freq 433.92e6 --duplex --tx-gain 50 --rx-gain 30
```

1. **One Pluto:** TX → 40–60 dB of attenuators → RX, with `--duplex` as above. You should hear yourself.
2. **Two Plutos:** each TX through 40–60 dB to the other's RX. Leave out `--duplex`.
3. With PTT released, *5 Spectrum* on the other unit must show no carrier. The Pluto's oscillator is powered down between overs (`PlutoRadio.key`).
4. Console letters: `U` during an over means the computer delivered samples too late, `O` that it read them too late. Connect directly by USB and leave power-saver mode.
5. *Carrier offset* in the header shows the crystal difference. Two Plutos can be up to 50 ppm (22 kHz at 434 MHz) apart. That is found automatically, but on a narrow channel plan correct each unit with `--ppm`.

- A stock Pluto covers 325–3800 MHz. It cannot use 145 MHz.
- *TX gain* is 89.75 dB minus the Pluto's attenuation. Full gain gives about 7 dBm.

## 3. Calibration (once per setup)

- **TX power.** Measure the radio's output with a power meter, or a spectrum analyser through an attenuator, at your operating frequency and gain. Enter the value in *Power chain & calibration → Max out @ full gain*: measured dBm + (max gain − used gain). Add your amplifier gain and cable loss there too. The header's W/dBm figures then become absolute.
- **RX level.** Feed a known level from a signal generator, or a calibrated TX through known attenuation. Adjust *RX full-scale @0 dB* until the *RX level* figure matches.
- **TX linearity.** With an amplifier, raise the drive until *5 Spectrum* shows shoulders (spectral regrowth) beside the signal, then back off 2–3 dB. QPSK needs linear amplification.

## 4. Over the air

1. Check what you are allowed to transmit:
   - **Amateur licence:** 144–146 MHz gives the best range; 430–440 MHz also works. Send your call sign as your licence requires.
   - **Licence-free:** only your country's bands and ERP limits. India: 865–867 MHz (1 W transmitter, 4 W ERP). Most places: 433.92 MHz at about 10 mW.
2. Hardware for range:
   - a band-pass filter after the USRP or amplifier
   - a power amplifier
   - an LNA with a T/R switch, or a sequencer
   - antennas tuned for the band (check SWR)
   - height above all
3. Start close, then increase distance. Use *6 RF power & range* to predict the range and *Simulate this distance* to hear it first.

## 5. Where to look when something is wrong

| Symptom | Look at | Likely fix |
|---|---|---|
| Voice missing or broken, any cause | `python3 tools/logmon.py` | *lost* = the radio link; *plc* or *late* with nothing lost = the computer is too slow (next row) |
| *late* or *plc* counts rise, frame loss 0 | `powerprofilesctl get`, `top` | Leave power-saver mode (`powerprofilesctl set balanced`), run one instance only, or raise *Jitter buffer* |
| `gnuradio-companion` exits with *Settings schema ... 'antialiasing'* | You started it from the terminal of the VS Code **snap**, which passes on its own GTK settings | Start it from a normal terminal or the app menu |
| "No ... found" at start | `python3 walkie_talkie.py --list-radios` | Follow the hint it prints: driver, USB permission or network address |
| `uhd` import error | `python3 -c "from gnuradio import uhd"` | `sudo apt install gnuradio uhd-host` (gr-uhd comes with them) |
| No sync, SYNC SEEN never lights | *5 Spectrum*: is the signal there? *7 Receiver sync*: carrier error | Lower *Sync threshold* to 0.5; check the frequency and the RX antenna port. If you join in the middle of an over, a carrier offset above about 3 kHz locks only when the next over starts |
| Sync but CRC fails (high BER) | *4 Modulation* constellation | SNR too low or amplifier overdriven (lower *TX digital level*); for fading, try `lr` or Codec2 |
| Audio stutters, PLC counts rise with FER = 0 | *2 Voice* playout counters, header latency | Raise *Jitter buffer* to 3–4; check for `aU` (audio underruns, CPU or sound card) |
| Latency creeps up | Header *latency* | The jitter buffer trims drift automatically; if not, check that the sound card really runs at 16 kHz (try `plughw:`) |
| `O` printed in the console | | USB overflow: CPU too slow or a USB 2 hub; close other programs |
| `L` / `U` printed | | TX late or underrun; normal for a moment at the start of each burst |

Tuning constants:
- Level control, channel filter and carrier search: `walkie/receiver.py`.
- Sample rates, oscillator offsets and buffer sizes per radio: `walkie/radios.py`.
- FLL bandwidths and hold time: `walkie/gr_blocks.py`, `VoiceRx.FLL_WIDE`, `FLL_NARROW`, `HOLD_S`.
- Deframer threshold and phase-tracking window: `walkie/modem.py`, `Deframer`.
- Profiles: `walkie/profiles.py`. Every symbol rate must divide 200 000.
- Required Es/N0 for the link budget: `walkie/linkbudget.py`, `REQ_ESN0_DB`. Update it with your bench measurement.

Measurement tools:
- `python3 tools/modem_sim.py --profile std` gives FER against Es/N0 for the modem alone.
- `python3 tools/rx_sweep.py --profile std --offset 500` gives the same through the full GNU Radio receive chain, and can sweep the loop bandwidths.

## 6. Next steps

1. Stage 2 bench test → record sensitivity and FER, update `REQ_ESN0_DB`.
2. Calibrate (stage 3).
3. Amplifier, filter, LNA and antennas → over-the-air tests at increasing distance.
4. Add a call sign to the frame header, if you use amateur bands.
5. Optionally:
   - a 4FSK profile for non-linear amplifiers
   - longer interleaving for mobile use
   - a GPS position or text channel
