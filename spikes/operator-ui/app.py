"""THROWAWAY SPIKE: operator screen look-and-feel for the weigh-and-pack station.

Not production code. Weight comes from a slider (simulated scale).
Target 4.500 kg, window 4.400-4.600 kg, 10 packs per carton.
Run:  python app.py            (fullscreen)
      python app.py --windowed (dev)
"""
import sys
import uuid

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSlider,
    QVBoxLayout, QWidget,
)

TARGET_G = 4500
TOL_G = 100
LOW_G, HIGH_G = TARGET_G - TOL_G, TARGET_G + TOL_G
PACKS_PER_CARTON = 10
HOLD_MS = 1000          # weight must stay in window this long to accept
EMPTY_G = 50            # below this the platform counts as empty

GREEN, RED, AMBER, BLUE, GREY = "#1e9e55", "#d64545", "#e0a21b", "#2b6cb0", "#2d3138"


class Station(QWidget):
    def __init__(self):
        super().__init__()
        self.grams = 0
        self.packs = []            # accepted pack weights (g)
        self.armed = True          # False until platform is emptied after accept
        self.in_window_ms = 0
        self.carton_code = None
        self.setWindowTitle("Station 01 - prototype")

        self.status = QLabel("Place a pack on the scale")
        self.status.setAlignment(Qt.AlignCenter)
        self.status.setFont(QFont("Sans", 26, QFont.Bold))

        self.weight = QLabel("0.000 kg")
        self.weight.setAlignment(Qt.AlignCenter)
        self.weight.setFont(QFont("Sans", 84, QFont.Bold))

        self.range = QLabel(f"Target {TARGET_G/1000:.3f} kg   (accept {LOW_G/1000:.3f} - {HIGH_G/1000:.3f} kg)")
        self.range.setAlignment(Qt.AlignCenter)
        self.range.setFont(QFont("Sans", 15))

        self.count = QLabel()
        self.count.setFont(QFont("Sans", 24, QFont.Bold))
        self.bar = QProgressBar()
        self.bar.setRange(0, PACKS_PER_CARTON)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(22)

        self.close_btn = QPushButton("Close carton and print label")
        self.close_btn.setFont(QFont("Sans", 18, QFont.Bold))
        self.close_btn.setMinimumHeight(64)
        self.close_btn.clicked.connect(self.close_carton)

        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 5800)
        self.slider.setMinimumHeight(48)
        self.slider.valueChanged.connect(self.on_weight)
        sim = QLabel("Simulated scale")
        sim.setStyleSheet("color:#aab;")

        row = QHBoxLayout()
        row.addWidget(self.count)
        row.addWidget(self.bar, 1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 14, 24, 14)
        lay.addWidget(self.status)
        lay.addWidget(self.weight, 1)
        lay.addWidget(self.range)
        lay.addLayout(row)
        lay.addWidget(self.close_btn)
        lay.addWidget(sim)
        lay.addWidget(self.slider)

        self.tick = QTimer(self)
        self.tick.timeout.connect(self.on_tick)
        self.tick.start(100)
        self.refresh()

    # --- logic -----------------------------------------------------------
    def on_weight(self, g):
        self.grams = g
        if g < EMPTY_G:
            self.armed = True
        self.refresh()

    def on_tick(self):
        if self.carton_code or not self.armed:
            return
        if LOW_G <= self.grams <= HIGH_G:
            self.in_window_ms += 100
            if self.in_window_ms >= HOLD_MS:
                self.packs.append(self.grams)
                self.armed = False
                self.in_window_ms = 0
        else:
            self.in_window_ms = 0
        self.refresh()

    def close_carton(self):
        if len(self.packs) < PACKS_PER_CARTON:
            return
        if self.carton_code:                       # second tap = start next carton
            self.carton_code = None
            self.packs = []
        else:
            self.carton_code = "CTN-" + uuid.uuid4().hex[:10].upper()
        self.refresh()

    # --- view ------------------------------------------------------------
    def paint(self, bg, text):
        self.setStyleSheet(
            f"QWidget{{background:{bg};color:white;}}"
            "QPushButton{background:#ffffff;color:#1a1d21;border-radius:10px;}"
            "QPushButton:disabled{background:rgba(0,0,0,70);color:rgba(255,255,255,130);}"
            "QProgressBar{background:rgba(0,0,0,90);border-radius:10px;}"
            "QProgressBar::chunk{background:white;border-radius:10px;}"
            "QSlider::groove:horizontal{height:12px;background:rgba(0,0,0,90);border-radius:6px;}"
            "QSlider::handle:horizontal{width:44px;margin:-18px 0;background:white;border-radius:22px;}"
        )
        self.status.setText(text)

    def refresh(self):
        g = self.grams
        n = len(self.packs)
        self.weight.setText(f"{g/1000:.3f} kg")
        self.count.setText(f"Pack {min(n + (0 if self.carton_code else 1), PACKS_PER_CARTON)} / {PACKS_PER_CARTON}"
                           if not self.carton_code else f"{n} / {PACKS_PER_CARTON}")
        self.bar.setValue(n)
        full = n >= PACKS_PER_CARTON
        self.close_btn.setEnabled(full)
        self.close_btn.setText("Next carton" if self.carton_code else "Close carton and print label")

        if self.carton_code:
            self.paint(BLUE, f"Label printed  -  {self.carton_code}")
        elif full:
            self.paint(BLUE, "Carton full - close it")
        elif not self.armed:
            self.paint(GREEN, f"Pack {n} accepted - remove it")
        elif g < EMPTY_G:
            self.paint(GREY, "Place a pack on the scale")
        elif g < LOW_G:
            self.paint(AMBER, f"Too light - add about {TARGET_G - g} g")
        elif g > HIGH_G:
            self.paint(RED, f"Too heavy - remove about {g - TARGET_G} g")
        else:
            left = max(0, HOLD_MS - self.in_window_ms) / 1000
            self.paint(GREEN, f"In range - hold steady {left:.1f}s")


def main():
    app = QApplication(sys.argv)
    w = Station()
    args = sys.argv
    if "--packs" in args:                       # screenshot helper
        w.packs = [4500] * int(args[args.index("--packs") + 1])
    if "--weight" in args:
        w.slider.setValue(int(args[args.index("--weight") + 1]))
    if "--hold" in args:
        w.in_window_ms = HOLD_MS - 300
    w.refresh()
    if "--windowed" in sys.argv:
        w.resize(800, 480)
        w.show()
    else:
        w.showFullScreen()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
