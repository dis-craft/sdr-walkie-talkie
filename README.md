# SDR Walkie-Talkie

This is a long-range digital-voice walkie-talkie for a **USRP** or an **ADALM-Pluto** (and, less tested, other SDRs) with **GNU Radio 3.10**. It has a live dashboard that shows everything from your voice waveform to the bits on air, the modulation, the bandwidth and the RF power in watts and dBm.

![Dashboard: signal chain](docs/img/tab1.png)

**Contents:** [What it does](#what-it-does) · [How it works](#how-it-works) · [Quick start](#quick-start-ubuntu-2404) · [Use it in your own project](#use-it-in-your-own-project) · [Documentation](#documentation) · [Frequency and range](#frequency-and-range-in-one-paragraph) · [Layout](#layout)

## What it does

- **Digital voice.** Opus at 6–16 kb/s, or Codec2 at 1.6–3.2 kb/s for maximum range.
- **Robust modem:**
  - coherent Gray-coded QPSK
  - soft-decision K=7 convolutional FEC
  - CRC-16 and interleaving
  - sync anchored on every frame, with feed-forward carrier tracking
- **Decodes clean voice down to about Es/N0 = 5 dB.** The calculated sensitivity with a bare B210 is −117 to −124 dBm, depending on profile.
- **Finds the other radio's frequency by itself.** The start of each over shows how far off the other crystal is, up to ±40 kHz.
- **Push-to-talk with the transmitter truly off between overs:** burst mode on a USRP, oscillator power-down on a Pluto.
- **Jitter buffer** that evens out arrival times and hides lost frames.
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

## How it works

This picture shows everything that happens between your microphone and the other person's speaker. Go down the left side, across the air, and up the right side.

![The whole signal path in 19 steps. Sending: microphone, voice codec, packet, error-correcting code, shuffle and scramble, QPSK, pulse shaping, push-to-talk burst, radio transmitter. Then the air. Receiving: radio receiver, find the carrier, matched filter and timing, frame sync and phase, unscramble, Viterbi decoder, checksum, jitter buffer and decoder, speaker.](docs/img/flow.png)

Most of the small plots are real signals: a spoken test file sent through this code. `python3 tools/flow_image.py` draws the picture again.

### The idea in one minute

An analog walkie-talkie sends the voice itself, so you hear all the noise the signal picks up on the way. This one turns the voice into **bits** first. A receiver can check bits and repair them, so the voice stays clean until the signal gets very weak.

The price is that both radios must agree exactly on frequency, timing and angle, and they never do by themselves. Most of the code deals with these four problems:

| Problem on air | What it does to the signal | What deals with it | Steps |
|---|---|---|---|
| **Noise** | turns some bits into wrong ones | narrow signal, matched filter, error-correcting code | 4, 13, 16 |
| **Frequency error:** the crystals in two radios differ | makes the received symbols rotate | two-tone preamble, frequency lock, sync word, phase tracking | 8, 12, 14 |
| **Clock error:** one radio samples slightly faster | samples slide off the middle of the symbols | timing loop, jitter buffer | 13, 18 |
| **Fading:** the signal drops out briefly | damages many bits in a row | shuffling, checksum, hiding the gap | 5, 15, 17, 18 |

Words used below:

- **Frame:** 40 ms of speech and everything sent with it (20 ms in the `hd` profile).
- **Over:** one press of the push-to-talk button.
- **Symbol:** one step of the radio signal. Here each symbol carries 2 bits.
- **I/Q sample:** a pair of numbers that holds the strength and the angle of the signal at one moment.
- **Es/N0:** how far a symbol stands above the noise, in dB. This modem needs about 5 dB.

### Sending, step by step

The numbers are those of the default `std` profile.

1. **Microphone** ([flowgraph.py](walkie/flowgraph.py)). The sound card takes 16,000 samples a second, which captures sound up to 8 kHz. Filters remove rumble below 150 Hz and everything above 7 kHz. A soft limiter rounds off loud peaks, because cutting them off hard sounds harsh.

2. **Voice codec** ([codecs.py](walkie/codecs.py)). 40 ms of sound is 1,280 bytes. Opus describes the same sound in 50 bytes. Fewer bits need a narrower signal, a narrower signal lets in less noise, and less noise means more range. Codec2 goes down to 8 bytes: it sounds robotic, but reaches furthest.

3. **Packet** ([modem.py](walkie/modem.py)). A 2-byte running number goes in front, so the receiver notices missing frames. A 2-byte checksum (CRC-16) goes behind. A damaged frame passes that check by chance only once in 65,536 times.

4. **Error-correcting code** ([fec.py](walkie/fec.py)). A *convolutional code* sends 2 bits for every bit, and each of them mixes some of the last 7 bits. Every bit therefore leaves its mark on 10 transmitted bits, and the receiver can work out a wrong one from its neighbours. The signal carries twice as many bits, but needs only about a third of the power.

5. **Shuffle and scramble** ([fec.py](walkie/fec.py)). The code repairs scattered errors well and long runs of errors badly. So the bits are written into a 30 × 30 grid row by row and sent column by column (*interleaving*). Then a fixed, random-looking pattern flips about half of them (*whitening*). Without it, silence would send the same bits over and over, and the receiver would have no changes to lock on to.

6. **QPSK and sync word** ([modem.py](walkie/modem.py)). Each pair of bits turns the carrier to one of four angles: 45°, 135°, 225° or 315°. Neighbouring angles differ in only one bit (*Gray coding*), so the most likely mistake costs one bit, not two. A fixed pattern of 32 symbols, the *sync word*, starts every frame.

7. **Pulse shaping** ([modem.py](walkie/modem.py)). Jumping from angle to angle would spill energy into other channels. A *root-raised-cosine* filter turns each jump into a smooth pulse, which keeps 12,500 symbols a second within 15.6 kHz.

8. **Push-to-talk burst** ([gr_blocks.py](walkie/gr_blocks.py)). Each over starts with an 80 ms *preamble* that swaps between two opposite symbols. On air that is two clean tones, which are easy to find in step 12. After the last frame the transmitter really switches off. Otherwise its leftover carrier could cover the reply.

9. **Radio transmitter** ([radios.py](walkie/radios.py)). The radio turns the I/Q samples into a real signal, shifts it to the chosen frequency and amplifies it.

### In the air

10. **The air, or the simulator** ([flowgraph.py](walkie/flowgraph.py)). The signal gets weaker with distance and meets the four problems in the table above. The built-in simulator creates the same four on purpose, so you can test without a radio.

### Receiving, step by step

11. **Radio receiver** ([radios.py](walkie/radios.py)). The radio shifts the signal back down to I/Q samples. Receivers of this kind hear a false tone exactly where they are tuned, so the code tunes 200 kHz or more beside the channel. The channel is then moved back to the middle digitally.

12. **Find the carrier** ([receiver.py](walkie/receiver.py)). This has four parts:
    - An FFT looks for the two preamble tones. Their midpoint shows how far apart the two radios are tuned.
    - A filter cuts out the wanted channel, so a strong neighbour doesn't get in the way.
    - A level control makes weak and strong signals look alike to the steps that follow.
    - A *frequency-locked loop* (FLL) follows slow drift. It remembers the frequency for 8 seconds between overs.

13. **Matched filter and timing** ([receiver.py](walkie/receiver.py)). The filter from step 7 runs again. The two together lift the signal as far as possible out of the noise and keep neighbouring symbols apart. A *Gardner loop* then finds the best moment to read each symbol, where the "eye" in the picture is widest open.

14. **Frame sync and phase** ([modem.py](walkie/modem.py)). QPSK looks the same after a quarter turn, but every quarter turn gives different bits. The known sync word settles it: it shows where the frame starts and how far everything is turned. The rest of the frame is then straightened with the *Viterbi & Viterbi* method. It has no feedback loop, so it can't lose its place in noise the way the usual Costas loop does.

15. **Unscramble and unshuffle** ([fec.py](walkie/fec.py)). Step 5 in reverse. Errors that arrived together are now far apart. Each bit is still a *soft* value: its sign says 0 or 1, and its size says how sure the receiver is.

16. **Viterbi decoder** ([fec.py](walkie/fec.py)). It compares every bit sequence the sender could have sent and keeps the one that fits best. Unsure bits count less, which is worth about 1.5 dB. At 5 dB Es/N0 about 4 % of the bits arrive wrong, and nearly every frame still comes out perfect.

17. **Checksum test** ([modem.py](walkie/modem.py)). The receiver computes the CRC again. If it differs, the frame is thrown away, because a wrong frame sounds worse than a hidden gap.

18. **Jitter buffer and decoder** ([jitter.py](walkie/jitter.py)). Frames arrive unevenly, but a speaker needs steady sound. The buffer keeps 2 frames in hand and gives one to the decoder every 40 ms. For a lost frame, the decoder continues the last sound and fades it out. If one sound card runs faster than the other, the buffer skips a frame now and then, so the delay doesn't grow.

19. **Speaker.** You hear the voice about a quarter of a second after it was spoken. With a real radio, the receiver is muted while you talk.

> **A known limit in step 18.** Opus can also pack a spare copy of the previous frame into each packet. The program asks for this, but libopus 1.4 leaves the copy out at 16 kb/s and below, so lost frames are always guessed, even where the log says `rebuilt`. In the `std` profile, asking for it also cuts the sound from 8 kHz to 4 kHz. Start with `--no-opus-fec` for clearer sound at the same bit rate.

### One frame in numbers

```
50 bytes voice + 2 number + 2 checksum    =  54 bytes = 432 bits
(432 + 6 closing bits) x 2 for the code   = 876 bits
876 bits / 2 bits per symbol              = 438 symbols
438 + 32 sync + 30 filler                 = 500 symbols
500 symbols every 40 ms                   = 12,500 symbols a second
12,500 x 1.25 for the pulse shape         = 15.6 kHz on air
```

Only 40 % of the bits on air are voice. The rest is what keeps the voice clean on a weak signal.

### Break it on purpose

The best way to understand a step is to push it until it fails. Hold SPACE and talk, and watch the dashboard. The losses were measured with a test tone in the `std` profile.

| Start with | What you'll see |
|---|---|
| `python3 walkie_talkie.py --esn0 5` | Four blurred clouds in *4 Modulation*, about 4 % wrong bits, and hardly any lost frames |
| `python3 walkie_talkie.py --esn0 3` | The error-correcting code gives up: about 1 frame in 5 is lost and the voice breaks up |
| `python3 walkie_talkie.py --esn0 12 --sim-offset 4000` | The preamble shows the 4 kHz error, and no frames are lost |
| `python3 walkie_talkie.py --esn0 12 --sim-ppm 100` | *T avg* in *1 Signal chain* moves away from 8.000 as the timing loop follows the clock. No frames are lost |
| `python3 walkie_talkie.py --esn0 12 --sim-fading 5` | Whole frames disappear in the fades, about 1 in 5, and the decoder has to hide the gaps |

## Quick start (Windows 10/11)

You need [Git](https://git-scm.com/download/win). In PowerShell or Command Prompt:

```
git clone https://github.com/dis-craft/pluto-sdr-walkie-talkie.git C:\walkie
cd C:\walkie
.\run_windows.bat
```

The first start runs the setup, later ones go straight to the menu. The setup:

1. looks for GNU Radio in the usual folders and conda environments, and tests whether it can run this app
2. if none can, installs its own copy (628 MB download) and leaves the existing one alone
3. runs a self-test in the simulator, then installs the USRP firmware and driver

- Start the app with `run_windows.bat`, not with `python walkie_talkie.py`: another Python on the computer has no GNU Radio.
- Options work too: `.\run_windows.bat --radio uhd --freq 2482.5e6`
- GNU Radio in an unusual folder: `.\setup_windows.bat "D:\my folder\radioconda"`
- A Pluto needs [Analog Devices' USB driver](https://github.com/analogdevicesinc/plutosdr-m2k-drivers-win/releases/latest).

## Quick start (Ubuntu 24.04)

```bash
sudo apt install gnuradio uhd-host python3-numpy python3-pyqt5 python3-pytest libopus0 libcodec2-1.2
python3 -m pytest -q tests                       # self-test

python3 walkie_talkie.py                         # simulator + dashboard (hold SPACE to talk)
python3 walkie_talkie.py --profile lr            # long-range profile
python3 walkie_talkie.py --list-radios           # what is connected, and what is missing if nothing is found
python3 walkie_talkie.py --radio uhd --freq 145.0e6 --tx-gain 60
python3 walkie_talkie.py --radio pluto --freq 433.92e6
python3 walkie_talkie.py --help                  # all options
```

### Radios

No radio has been tested on real hardware yet. "Simulated" says what the software was tested against.

| Radio | Option | Talk | Tested so far |
|---|---|---|---|
| USRP (B2xx, N2xx, X3xx, E3xx) | `--radio uhd` | yes | simulated USRP pair, in place of the UHD blocks |
| ADALM-Pluto, 325–3800 MHz | `--radio pluto` | yes | real driver on a simulated Pluto pair, crystals 21 ppm apart |
| LimeSDR, bladeRF | `--radio soapy` | yes | settings and push-to-talk logic only |
| RTL-SDR, HackRF, Airspy | `--radio soapy` | listen only | settings only |

- `--radio auto` takes the first radio found. It never starts transmitting by itself.
- `--radio-args` picks one of several, or one on the network: `"serial=..."` or `"addr=192.168.10.2"` (USRP), `ip:192.168.2.1` (Pluto), `"driver=lime"` (SoapySDR).
- `--ppm` corrects this radio's own crystal error. Reception doesn't need it, but it puts your transmission exactly on the channel. Pluto crystals can be off by 25 ppm (11 kHz at 434 MHz).
- The old spelling `--mode usrp --usrp-args ...` still works.

### Two radios without hardware

Two dashboards that hear each other, on simulated USRPs. Hold SPACE in one window and listen in the other (use headphones):

```bash
python3 tests/usrp_simulator.py A                # first terminal
python3 tests/usrp_simulator.py B                # second terminal
```

The same with simulated Plutos, which run the real Pluto driver:

```bash
python3 tests/pluto_simulator.py                 # keep this one running
python3 walkie_talkie.py --radio pluto --radio-args ip:127.0.0.2
python3 walkie_talkie.py --radio pluto --radio-args ip:127.0.0.3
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

For a first test with a real radio, use a cable with 40–60 dB of attenuation before any antenna. See [docs/HANDOFF.md](docs/HANDOFF.md).

## Use it in your own project

**Only the modem.** `walkie/modem.py`, `fec.py` and `profiles.py` need nothing but numpy. A frame carries any bytes, so text or sensor data works too. Run this from the repository root:

```python
import numpy as np
from walkie.modem import Deframer, FrameCodec
from walkie.profiles import PROFILES

p = PROFILES["std"]
sender, receiver = FrameCodec(p), Deframer(p)

message = b"Any 50 bytes fit into one frame".ljust(p.payload_bytes)
symbols = np.concatenate([sender.encode(n, message)[0] for n in range(5)])

noise = np.random.normal(scale=np.sqrt(10 ** (-6 / 10) / 2), size=(len(symbols), 2)) @ [1, 1j]   # Es/N0 = 6 dB
for r in receiver.push(symbols * np.exp(1j) + noise):                                          # also turned by 1 radian
    if r["ok"]:
        print(r["seq"], r["payload"], "repaired bits:", r["pre_fec_errors"])
```

**Your own trade-off between sound and range.** Add a `Profile` to `PROFILES` in [walkie/profiles.py](walkie/profiles.py), and its Es/N0 threshold (start with 5.0) to `REQ_ESN0_DB` in [walkie/linkbudget.py](walkie/linkbudget.py). This one runs Opus at 8 kb/s in 12.5 kHz:

```python
Profile("mid", "Middle", "Opus 8 kb/s", "opus", 8000, 40, 40, 10000)
#        key    name      description    codec   bit/s  ms  bytes symbols/s
```

The symbol rate must divide 200,000. The program checks at start that the frame fits.

**Another radio.** Add a class to [walkie/radios.py](walkie/radios.py). The text at the top of that file lists what it needs. The modem doesn't change.

**GNU Radio Companion.** [walkie_sim.grc](walkie_sim.grc) has the same chain as blocks you can rewire.

## Documentation

- [docs/REPORT.md](docs/REPORT.md): design, what was wrong with the original Pluto flowgraph, measured results, frequency choice and range estimates.
- [docs/HANDOFF.md](docs/HANDOFF.md): setup, bench and over-the-air test procedure, calibration, troubleshooting.
- `docs/img/`: the signal path picture and screenshots of the dashboard tabs.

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
walkie/radios.py        one class per kind of radio; its header explains how to add another
walkie/receiver.py      channel filter, level control, carrier search and synchronisation
walkie/gui/             dashboard
walkie_sim.grc          the simulated link for GNU Radio Companion
tools/                  logmon.py (log monitor), modem_sim.py, rx_sweep.py (FER measurements), flow_image.py (the picture above), Dockerfile (test environment)
tests/                  pytest suite, usrp_simulator.py, pluto_simulator.py, two_radios.py (a conversation test)
docs/                   report, handoff, screenshots
```

## Licence and legal

Transmit only on frequencies and at power levels your licence or local regulations allow.
