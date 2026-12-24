"""The dashboard, without a screen."""

import os
import sys

import pytest

pytest.importorskip("gnuradio")
pytest.importorskip("PyQt5")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from PyQt5 import QtCore, QtGui, QtWidgets  # noqa: E402

import walkie_talkie  # noqa: E402
from walkie import radios  # noqa: E402
from walkie.gui import main_window  # noqa: E402


@pytest.fixture
def window():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    a = walkie_talkie.parse(["--audio-in", "none", "--audio-out", "none"])
    w = main_window.Dashboard(a, walkie_talkie.make_config(a))
    yield w
    w.close()
    app.processEvents()


def space(w, kind):
    QtWidgets.QApplication.sendEvent(w, QtGui.QKeyEvent(kind, QtCore.Qt.Key_Space, QtCore.Qt.NoModifier))


def test_push_to_talk_ends_when_the_window_loses_focus(window):
    space(window, QtCore.QEvent.KeyPress)
    assert window.tb.cfg.ptt
    space(window, QtCore.QEvent.KeyRelease)
    assert not window.tb.cfg.ptt
    space(window, QtCore.QEvent.KeyPress)
    QtWidgets.QApplication.sendEvent(window, QtCore.QEvent(QtCore.QEvent.WindowDeactivate))
    assert not window.tb.cfg.ptt and "PUSH TO TALK" in window.ptt_btn.text()
    window.latch.setChecked(True)                               # latched on purpose: keep transmitting
    QtWidgets.QApplication.sendEvent(window, QtCore.QEvent(QtCore.QEvent.WindowDeactivate))
    assert window.tb.cfg.ptt


def test_switching_to_a_missing_radio_keeps_the_window(window, monkeypatch):
    said = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", staticmethod(lambda *a: said.append(a[2])))
    monkeypatch.setattr(radios.UhdRadio, "find", staticmethod(lambda: []))
    monkeypatch.setattr(os, "execv", lambda *a: pytest.fail("restarted without a radio"))
    window.radio.setCurrentIndex(window.radio.findData("uhd"))
    window.restart()
    assert "No USRP found" in said[0] and window.timer.isActive()
