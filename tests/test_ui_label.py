"""Close, print and label animation on the operator screen (Task 18)."""

from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from rig import FakeClock
from test_label_sequence import job
from test_ui import BASE_STATE, FakeClient, assert_text_fits
from test_ui_devices import SCALE_MISSING, assert_dialog_fits

from packstation.ui import theme
from packstation.ui.app import OperatorWindow
from packstation.ui.labelflow import (
    CLOSING,
    FAILED,
    MIN_STAGE_S,
    PRINT_DEADLINE_S,
    PRINTED,
    PRINTING,
    WATCHDOG_MARGIN_S,
)

LONG_NAME = "Premium Extra Long Grain Aged Basmati Rice 4.5 kg Family Pack"
LONG_CODE = "STATION01-261208-0000123"
PRINTER_ERROR = "Cannot write to printer device /dev/usb/lp0: [Errno 13] Permission denied"


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def clock():
    return FakeClock()


def make_window(qtbot, client, clock, size=(800, 480)):
    window = OperatorWindow(client)
    window.label_overlay.sequence.clock = clock
    qtbot.addWidget(window)
    window.resize(*size)
    window.show()
    show(client)  # first state: nothing to resume
    return window


@pytest.fixture
def window(qtbot, client, clock):
    return make_window(qtbot, client, clock)


def show(client, label_job=None, **changes):
    client.state_received.emit(replace(BASE_STATE, label_job=label_job, **changes))


def closed(client, label_job, **changes):
    show(client, label_job, is_carton_closed=True, carton_code=label_job["code"], verdict="empty",
         **changes)


def later(window, clock, seconds=MIN_STAGE_S):
    clock.advance(seconds)
    window.label_overlay.advance()


def overlay(window):
    return window.label_overlay


def test_closing_a_carton_plays_closing_printing_then_printed(window, client, clock):
    closed(client, job("printing"))
    assert overlay(window).isVisible()
    assert overlay(window).stage == CLOSING
    assert overlay(window).title_text == "Closing carton"

    later(window, clock)
    assert overlay(window).stage == PRINTING
    assert overlay(window).title_text == "Printing label"
    later(window, clock, 10)  # inside the print deadline
    assert overlay(window).stage == PRINTING

    closed(client, job("printed"))
    assert overlay(window).stage == PRINTED
    assert overlay(window).title_text == "Label printed - stick it on the carton"
    assert overlay(window).code_text == "PS1-261208-0001"


def test_the_label_card_previews_the_label(window, client):
    closed(client, job("printing"))

    code, item, count, weight, closed_at = overlay(window).canvas.card_lines
    assert code == "PS1-261208-0001"
    assert item == "Masala Peanuts"
    assert count == "10 packs - 1000 pieces"
    assert weight == "10.012 kg"
    assert closed_at == "08 Dec 14:05"


def test_a_reprint_slides_the_label_out_with_its_number(window, client, clock):
    closed(client, job("printing", kind="reprint", job_id="R-1", reprint=3))

    assert overlay(window).stage == PRINTING
    assert overlay(window).title_text == "Reprint 3 - printing label"


def test_a_failed_print_offers_retry_and_the_supervisor_skip(window, client, clock):
    closed(client, job("printing"))
    later(window, clock)
    later(window, clock)
    closed(client, job("failed", error=PRINTER_ERROR), is_label_unprinted=True,
           printer_error=PRINTER_ERROR)

    assert overlay(window).stage == FAILED
    assert overlay(window).title_text == "Printer offline - label queued"
    assert overlay(window).detail_text.endswith(PRINTER_ERROR)
    assert overlay(window).skip_button.isVisible()
    assert overlay(window).done_button.isVisible()

    overlay(window).retry_button.click()
    assert client.commands[-1] == "reprint"


def test_skip_from_the_failure_opens_the_two_step_confirmation_on_top(window, client, clock):
    closed(client, job("failed", error=PRINTER_ERROR), is_label_unprinted=True,
           printer_error=PRINTER_ERROR)
    later(window, clock)
    later(window, clock)
    assert overlay(window).stage == FAILED

    overlay(window).skip_button.click()

    assert window.confirmation_overlay.isVisible()
    centre = window.confirmation_overlay.geometry().center()
    on_top = window.childAt(centre)
    assert on_top is window.confirmation_overlay or window.confirmation_overlay.isAncestorOf(on_top)
    window.confirm_button.click()
    window.confirm_button.click()
    assert client.commands[-1] == "skip_label"

    closed(client, job("skipped", error=PRINTER_ERROR))
    assert not overlay(window).isVisible()


def test_printer_setup_from_the_failure_opens_the_devices_dialog(window, client, clock):
    closed(client, job("failed", error=PRINTER_ERROR), is_label_unprinted=True,
           printer_error=PRINTER_ERROR)
    later(window, clock)
    later(window, clock)
    assert overlay(window).devices_button.isVisible()

    overlay(window).devices_button.click()

    assert window.devices_overlay.isVisible()


def test_a_failed_reprint_can_be_closed_and_cannot_be_skipped(window, client, clock):
    closed(client, job("printing", kind="reprint", job_id="R-1", reprint=1))
    later(window, clock)
    closed(client, job("failed", kind="reprint", job_id="R-1", reprint=1, error="Printer is busy"),
           printer_error="Printer is busy")

    assert overlay(window).stage == FAILED
    assert not overlay(window).skip_button.isVisible()
    overlay(window).done_button.click()
    assert not overlay(window).isVisible()


def test_only_the_printed_stage_can_be_dismissed_by_a_tap(window, client, clock, qtbot):
    closed(client, job("printing"))
    qtbot.mouseClick(overlay(window), Qt.MouseButton.LeftButton)
    assert overlay(window).isVisible()
    later(window, clock)
    qtbot.mouseClick(overlay(window), Qt.MouseButton.LeftButton)
    assert overlay(window).stage == PRINTING

    closed(client, job("printed"))
    later(window, clock)
    assert overlay(window).stage == PRINTED
    qtbot.mouseClick(overlay(window), Qt.MouseButton.LeftButton)
    assert not overlay(window).isVisible()
    closed(client, job("printed"))
    assert not overlay(window).isVisible()


def test_the_next_pack_takes_the_screen_back(window, client, clock):
    closed(client, job("printed"))
    later(window, clock, 3 * MIN_STAGE_S)
    assert overlay(window).stage == PRINTED

    show(client, job("printed"), verdict="too_light", weight_g=800, delta_g=200)

    assert not overlay(window).isVisible()


def test_the_animation_moves_and_reduce_motion_draws_still_cards(window, client, qtbot):
    closed(client, job("printing"))
    assert overlay(window).canvas.is_animating
    assert overlay(window).canvas.progress < 1

    show(client)
    still = make_window(qtbot, FakeClient(), FakeClock())
    still_client = still._client
    closed(still_client, job("printing"), reduce_motion=True)
    assert still.label_overlay.stage == CLOSING
    assert not still.label_overlay.canvas.is_animating
    assert still.label_overlay.canvas.progress == 1


def test_a_low_frame_rate_switches_to_the_light_animation(window, client):
    canvas = overlay(window).canvas
    assert not canvas.is_light

    canvas.note_frame_rate(12.0)
    assert not canvas.is_light
    canvas.note_frame_rate(12.0)

    assert canvas.is_light
    closed(client, job("printing"))
    assert canvas.is_animating


def test_a_lost_connection_hides_the_sequence_and_the_next_state_resumes_it(window, client, clock):
    closed(client, job("printing"))
    assert overlay(window).stage == CLOSING

    client.connection_changed.emit(False)
    assert not overlay(window).isVisible()

    closed(client, job("printing"))
    assert overlay(window).stage == PRINTING


def test_a_restarted_ui_resumes_from_the_state(qtbot, clock):
    client = FakeClient()
    window = OperatorWindow(client)
    window.label_overlay.sequence.clock = clock
    qtbot.addWidget(window)
    window.resize(800, 480)
    window.show()

    closed(client, job("failed", kind="print", error="Label not printed for PS1-261208-0001"),
           is_label_unprinted=True, printer_error="Label not printed for PS1-261208-0001")

    assert window.label_overlay.stage == FAILED


# --- overlays are opaque (Task 17 review M7) -------------------------------------------------------


def test_overlays_hide_the_operator_screen_completely(window, client, qtbot):
    show(client, verdict="in_range", weight_g=4520, hold_remaining_ms=700, pack_count=3)
    window._ask("void")
    qtbot.wait(20)

    image = window.grab().toImage()
    background = QColor(theme.OVERLAY)
    band = [image.pixelColor(x, 4).name() for x in range(0, window.width(), 7)]
    assert set(band) == {background.name()}


# --- auto-open race (Task 17 review M7) -------------------------------------------------------------


def test_the_devices_dialog_still_opens_once_when_the_first_try_was_blocked(window, client):
    window.connecting_overlay.show()
    window._check_devices_at_start(replace(BASE_STATE, devices=SCALE_MISSING))
    assert not window.devices_overlay.isVisible()

    show(client, devices=SCALE_MISSING)
    assert window.devices_overlay.isVisible()
    window.devices_overlay.hide()
    show(client, devices=SCALE_MISSING)
    assert not window.devices_overlay.isVisible()


# --- fit ------------------------------------------------------------------------------------------


@pytest.fixture
def wide_fonts(monkeypatch):
    monkeypatch.setattr(theme, "FONT_SCALE", 1.3)


STAGES = {
    "closing": (job("printing"), {}, 0),
    "printing": (job("printing"), {}, 1),
    "reprint": (job("printing", kind="reprint", job_id="R-1", reprint=12), {}, 0),
    "printed": (job("printed"), {}, 2),
    "stalled": (job("printing"), {}, 20),
    "failed": (job("failed", error=PRINTER_ERROR),
               {"is_label_unprinted": True, "printer_error": PRINTER_ERROR}, 2),
    "reprint-failed": (job("failed", kind="reprint", job_id="R-1", reprint=12, error=PRINTER_ERROR),
                       {"printer_error": PRINTER_ERROR}, 1),
}


@pytest.mark.parametrize("size", [(800, 480), (1024, 600)])
@pytest.mark.parametrize("name", STAGES)
def test_every_stage_fits_with_a_long_name_and_code(qtbot, wide_fonts, clock, size, name):
    client = FakeClient()
    window = make_window(qtbot, client, clock, size)
    label_job, changes, steps = STAGES[name]
    label_job = {**label_job, "code": LONG_CODE, "item_name": LONG_NAME, "qty": 123456,
                 "pack_count": 120, "is_partial": True}
    start = {**label_job, "phase": "printing"} if label_job["phase"] == "failed" else label_job
    closed(client, start, item_name=LONG_NAME, **(changes if start is label_job else {}))
    for _step in range(steps):
        later(window, clock)
    closed(client, label_job, item_name=LONG_NAME, **changes)

    assert overlay(window).isVisible()
    assert_dialog_fits(window, qtbot)
    assert_text_fits(window, qtbot, overlay(window))
    canvas = overlay(window).canvas
    assert canvas.card_lines[0] == LONG_CODE
    assert canvas.card_text_fits()
    for button in overlay(window).buttons():
        if button.isVisible():
            assert button.height() >= theme.TOUCH_HEIGHT
    if overlay(window).stage == PRINTED:
        assert overlay(window).code_text == LONG_CODE


# --- fix round 1 -----------------------------------------------------------------------------------


def test_a_printer_that_never_answers_offers_every_exit(window, client, clock):
    closed(client, job("printing"))
    later(window, clock, MIN_STAGE_S + PRINT_DEADLINE_S + WATCHDOG_MARGIN_S)

    assert overlay(window).stage == FAILED
    assert overlay(window).title_text == "Printer not responding"
    for button in (overlay(window).retry_button, overlay(window).skip_button,
                   overlay(window).devices_button, overlay(window).done_button):
        assert button.isVisible()
    overlay(window).done_button.click()
    assert not overlay(window).isVisible()


def test_a_malformed_job_never_breaks_the_rest_of_the_screen(window, client):
    broken = {"id": "X-1", "kind": "close", "phase": "printing", "closed_at": "not a time"}

    show(client, broken, verdict="too_light", weight_g=800, delta_g=200, devices=SCALE_MISSING)

    assert window.status_label.text() == "Too light - add about 200 g"
    assert window.devices_overlay.isVisible()


def test_a_new_printing_job_slides_the_label_out_again(window, client, clock):
    closed(client, job("printing", kind="print", job_id="P-1"))
    canvas = overlay(window).canvas
    canvas._animation.stop()
    canvas.progress = 1.0

    closed(client, job("printing", kind="print", job_id="P-2"))

    assert overlay(window).stage == PRINTING
    assert canvas.is_animating
    assert canvas.progress < 1


def test_an_error_inside_the_overlay_still_lets_the_screen_update(window, client, monkeypatch):
    def broken(_state):
        raise KeyError("phase")

    monkeypatch.setattr(overlay(window).sequence, "update", broken)

    show(client, job("printing"), verdict="too_light", weight_g=800, delta_g=200,
         devices=SCALE_MISSING)

    assert window.status_label.text() == "Too light - add about 200 g"
    assert window.devices_overlay.isVisible()
    assert overlay(window).canvas.reduce_motion
