"""Plain-language explanations shown in the dashboard."""

STAGES = {
    "mic": ("Microphone", "Your voice as numbers: 16,000 samples per second, each between -1 and +1. "
            "Keep the level around -20 to -10 dBFS. Near 0 dBFS the sound clips and distorts."),
    "cond": ("Audio conditioning", "A DC blocker removes any constant offset. A 150 Hz high-pass removes rumble "
             "and handling noise. A low-pass keeps only the band the codec can use (7 kHz for Opus, 3.6 kHz for "
             "Codec2). The optional AGC evens out loud and quiet speakers. The soft limiter (tanh) "
             "rounds off peaks instead of hard-clipping them."),
    "codec": ("Voice codec", "Compresses speech into a small fixed number of bytes per frame. Opus keeps "
              "wideband quality at 6-16 kb/s. Codec2 is a vocoder built for radio, intelligible at only "
              "1.6-3.2 kb/s. Fewer bits per second means less bandwidth, so more range."),
    "packet": ("Packet", "Each codec frame gets a 16-bit sequence number and a CRC-16 checksum. With the "
               "sequence number the receiver can spot lost frames and hide them. The CRC proves the frame "
               "arrived intact."),
    "fec": ("Forward error correction", "A rate-1/2, constraint-length-7 convolutional code sends 2 coded bits per "
            "data bit. The receiver uses a soft-decision Viterbi decoder, which also weighs how confident each "
            "received bit is. It corrects several percent of raw bit errors and gains about 5 dB over sending "
            "the bits uncoded."),
    "inter": ("Interleave + whiten", "The interleaver shuffles the coded bits, so a short noise burst on air "
              "becomes scattered single errors the decoder can fix. Whitening XORs a pseudo-random pattern so "
              "the signal looks like noise, with no spectral spikes even during silence."),
    "qpsk": ("QPSK modulation", "Every 2 bits pick one of 4 carrier phases (45, 135, 225, 315 degrees). "
             "Gray coding makes neighbouring phases differ by only 1 bit. Each frame starts with a known "
             "32-symbol sync word, which the receiver uses to find the frame and to lock the absolute phase."),
    "rrc": ("Pulse shaping", "Each symbol is shaped as a root-raised-cosine pulse (roll-off 0.25). The signal "
            "then occupies only Rs x 1.25 Hz and the symbols do not smear into each other after the "
            "matching receive filter."),
    "rfout": ("RF output", "The radio converts the baseband I/Q to the carrier frequency. Power is set by the "
              "digital level (dBFS), the TX gain and any external amplifier. Between overs the transmitter "
              "is switched off, so there is no idle carrier."),
    "rfin": ("RF input", "Samples from the radio at 200 kS/s. The dashboard shows the raw level (dBFS) and an "
             "estimate in dBm, which needs calibrating for your board and frequency."),
    "agc": ("Channel filter + level", "Cuts out the wanted channel, brings it to 8 samples per symbol and "
            "normalises its level, so the loops behave the same for weak and strong signals."),
    "fll": ("Frequency lock (FLL)", "Two radios never sit on exactly the same frequency: crystals differ by "
            "a few ppm, about 1 kHz at 433 MHz. The preamble at the start of each over is a pair of tones, and "
            "their midpoint shows the exact offset (tuned). From then on the band-edge FLL follows it (track) with "
            "a narrow loop. If the preamble was missed, the FLL searches by itself with a wide loop (acquire)."),
    "timing": ("Matched filter + timing", "The receive RRC filter maximises SNR. The Gardner loop then finds "
               "the best instant to sample each symbol. T avg is the measured samples per symbol: 8.000 "
               "is perfect, and any difference is the clock error between the radios."),
    "sync": ("Frame sync", "Looks for the 32-symbol sync word. The match quality rho runs from 0 to 1 "
             "(noise is about 0.3). The phase of the match tells the receiver how the carrier is rotated, "
             "which resolves the 4-way QPSK phase ambiguity without differential coding."),
    "phase": ("Phase tracking", "Feed-forward carrier tracking across the frame. It measures the residual "
              "frequency (FFT of the 4th-power signal) and smooths the phase. Unlike a Costas loop it cannot "
              "cycle-slip, so weak signals decode more reliably."),
    "viterbi": ("Soft Viterbi", "Finds the most likely transmitted bit sequence. Pre-FEC BER is the raw "
                "error rate on air. The decoder fixes these errors, so voice stays clean up to about 5-8 %."),
    "crc": ("CRC check", "Accepts the frame only if the checksum matches. FER is the fraction of frames "
            "lost. Up to about 3 % is hidden well by concealment; above 10 % speech breaks up."),
    "jb": ("Jitter buffer", "Holds a couple of frames to smooth uneven arrival. It plays out on the speaker's "
           "clock: a lost frame is rebuilt from Opus in-band FEC when the next one is already here, "
           "otherwise it is concealed. Latency stays bounded even when the two sound cards drift apart."),
    "dec": ("Voice decoder", "Turns the codec bytes back into audio. 'voice' means a normal frame, 'fec' a "
            "frame rebuilt from redundancy, 'plc' a concealed (guessed) frame, 'silence' that nobody is "
            "talking."),
    "spk": ("Speaker", "The decoded voice. With a real radio the receiver is muted while you transmit (half-duplex), "
            "like any walkie-talkie."),
}

HELP_HTML = """
<h2>How to use this dashboard</h2>
<ol>
<li><b>Simulation first.</b> Start without hardware: <code>python3 walkie_talkie.py</code>. Hold
<b>SPACE</b> (or the PTT button) and speak. Your voice goes through the whole digital radio and a simulated
channel, and comes back out of the speaker.</li>
<li><b>Break it on purpose.</b> In the Simulator panel, lower Es/N0 until the voice breaks up, add a frequency
offset or a clock error, or switch on fading. Watch the constellation, BER and FER react. This is how you learn
the margins.</li>
<li><b>Pick a profile.</b> HD sounds best. The Codec2 profiles reach about 7 dB further (roughly 1.5x the
distance on the ground). Change it under Modem and press Apply &amp; Restart.</li>
<li><b>Go on air</b> (licensed or licence-free bands only): choose the radio under Modem and press Apply &amp; Restart,
or start with <code>--radio uhd</code> (USRP) or <code>--radio pluto</code>. Do a cable
test first, with 30-60 dB of attenuation between the two radios.</li>
</ol>
<h3>Units</h3>
<ul>
<li><b>dBFS</b>: level relative to the converter's full scale (0 dBFS = maximum).</li>
<li><b>dBm</b>: power relative to 1 mW. 0 dBm = 1 mW, 30 dBm = 1 W, 37 dBm = 5 W. W = 10^((dBm-30)/10).</li>
<li><b>Es/N0</b>: energy per symbol over noise density, the SNR that matters for the modem. About 5 dB is
the threshold here.</li>
<li><b>BER / FER</b>: bit error rate before the FEC / frame error rate after it.</li>
<li><b>ERP / EIRP</b>: radiated power including antenna gain (ERP is relative to a dipole, EIRP to an
isotropic antenna). Legal limits are usually stated as ERP.</li>
</ul>
<h3>What gives range (largest effect first)</h3>
<ol>
<li>Antenna height: line of sight, radio horizon = 4.12 x (sqrt h1 + sqrt h2) km.</li>
<li>Power and antenna gain: +6 dB = about 1.4x distance on the ground, 2x in free space.</li>
<li>Lower bit rate: each halving gives +3 dB.</li>
<li>Lower frequency: diffracts better over hills and through foliage.</li>
</ol>
<p><b>Legal:</b> transmit only where you are allowed: an amateur licence on the amateur bands, or the
licence-free bands with their power limits. The dashboard estimates ERP to help you stay inside them.</p>
"""
