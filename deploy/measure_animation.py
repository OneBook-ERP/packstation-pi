"""Measure the frame rate of the close/print label animation on this display.

Opens a full-screen operator window (no station service needed), plays the closing and
printing animations back to back for --seconds, and prints frames per second for each second
and overall, with the time one frame takes to draw. Run it on the Pi from an SSH shell:

    WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/1000 QT_QPA_PLATFORM=wayland \\
        ~/packstation/venv/bin/python ~/packstation/source/deploy/measure_animation.py

--light measures the light animation the screen falls back to below 25 frames per second.
"""

import argparse
import itertools
import statistics
import sys
import time
from dataclasses import replace

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from packstation.service import StationState
from packstation.ui.app import OperatorWindow
from packstation.ui.labelflow import TARGET_FPS

STATE = replace(
    StationState.blank(), verdict="empty", weight_g=0, packs_per_carton=10, item_name="Demo item",
    is_carton_closed=True, carton_code="S01-261208-0001",
)


class Client(QObject):
    state_received = Signal(object)
    connection_changed = Signal(bool)
    command_failed = Signal(str)
    reply_received = Signal(dict)

    def send_command(self, *_arguments, **_fields) -> bool:
        return True


def label_job(number: int, phase: str) -> dict:
    return {
        "id": f"measure-{number}", "kind": "close", "phase": phase, "error": None,
        "code": "STATION01-261208-0000123", "item_name": "Premium Long Grain Basmati 4.5 kg",
        "pack_count": 10, "qty": 1000, "items_per_pack": 100, "total_weight_g": 45120,
        "closed_at": "2026-12-08T14:05:00+05:30", "reprint": 0, "is_partial": False,
    }


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="measure_animation")
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--light", action="store_true", help="measure the light animation")
    parser.add_argument("--windowed", action="store_true", help="800x480 window, not full screen")
    options = parser.parse_args(arguments)
    application = QApplication(sys.argv[:1])
    client = Client()
    window = OperatorWindow(client)
    if options.windowed:
        window.resize(800, 480)
        window.show()
    else:
        window.showFullScreen()
    canvas = window.label_overlay.canvas
    canvas.motion.start_animation = lambda: options.light  # measure the mode asked for
    per_animation: list[float] = []
    # Record what the screen would judge each animation by, but never switch modes here.
    canvas.note_frame_rate = lambda fps: fps is not None and per_animation.append(fps)
    frames: list[float] = []
    paint_ms: list[float] = []
    original_paint = canvas.paintEvent
    measuring = {"on": False}

    def timed_paint(event) -> None:
        started = time.perf_counter()
        original_paint(event)
        if measuring["on"]:
            paint_ms.append((time.perf_counter() - started) * 1000)
            frames.append(started)

    canvas.paintEvent = timed_paint
    jobs = {"number": 0}

    def next_job() -> None:
        jobs["number"] += 1
        client.state_received.emit(replace(STATE, label_job=label_job(jobs["number"], "printed")))

    def keep_animating() -> None:
        # One close job runs closing (1.1 s), printing (1.0 s) and printed (0.45 s); then the
        # next one starts. A state arrives every 100 ms, as from the station.
        client.state_received.emit(
            replace(STATE, label_job=label_job(jobs["number"], "printed"))
        )
        if window.label_overlay.stage == "printed" and not canvas.is_animating:
            next_job()

    def start() -> None:
        next_job()
        measuring["on"] = True
        started = time.perf_counter()
        QTimer.singleShot(round(options.seconds * 1000), lambda: finish(started))

    def finish(started: float) -> None:
        measuring["on"] = False
        report(frames, paint_ms, started, time.perf_counter(), window, options.light)
        if per_animation:
            print("per animation fps: " + ", ".join(f"{fps:.1f}" for fps in per_animation)
                  + f" (lowest {min(per_animation):.1f})")
        application.quit()

    pump = QTimer()
    pump.timeout.connect(keep_animating)
    pump.start(100)  # the station sends a state every 100 ms
    client.state_received.emit(STATE)
    QTimer.singleShot(1500, start)  # let the window settle first
    application.exec()
    return 0


def report(frames, paint_ms, started, ended, window, light) -> None:
    duration = ended - started
    print(f"display {window.width()}x{window.height()}, canvas "
          f"{window.label_overlay.canvas.width()}x{window.label_overlay.canvas.height()},"
          f" {'light' if light else 'full'} animation, {duration:.2f} s")
    for second in range(int(duration)):
        count = sum(1 for at in frames if started + second <= at < started + second + 1)
        print(f"  second {second + 1}: {count} frames")
    fps = len(frames) / duration if duration else 0.0
    intervals = [(later - earlier) * 1000 for earlier, later in itertools.pairwise(frames)]
    print(f"frames {len(frames)}, {fps:.1f} fps (target {TARGET_FPS:.0f})")
    if paint_ms:
        print(f"draw ms: median {statistics.median(paint_ms):.2f}, p95 "
              f"{sorted(paint_ms)[int(len(paint_ms) * 0.95) - 1]:.2f}, max {max(paint_ms):.2f}")
    if intervals:
        print(f"frame interval ms: median {statistics.median(intervals):.1f}, p95 "
              f"{sorted(intervals)[int(len(intervals) * 0.95) - 1]:.1f}, max {max(intervals):.1f}")
    print("PASS" if fps >= TARGET_FPS else "BELOW TARGET")


if __name__ == "__main__":
    sys.exit(main())
