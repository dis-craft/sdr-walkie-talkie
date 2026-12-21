# Reproducible test environment (Ubuntu 24.04 + GNU Radio 3.10.9.2). Every
# simulation number in docs/REPORT.md was measured in this image.
#
#   docker build -t walkie-test tools
#   docker run --rm -v "$PWD:/work" walkie-test python3 -m pytest -q -p no:cacheprovider tests
#   docker run --rm -v "$PWD:/work" walkie-test python3 walkie_talkie.py --headless \
#       --audio-in none --audio-out none --ptt --esn0 8 --duration 10
#
# Dashboard screenshots without a display:
#   docker run --rm -e QT_QPA_PLATFORM=offscreen -e WALKIE_SCREENSHOT=/work/docs/img \
#       -v "$PWD:/work" walkie-test python3 walkie_talkie.py --audio-in none --audio-out none --ptt
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    gnuradio python3-numpy python3-pytest python3-pyqt5 libopus0 libcodec2-1.2 \
    xvfb xauth && rm -rf /var/lib/apt/lists/*
WORKDIR /work
