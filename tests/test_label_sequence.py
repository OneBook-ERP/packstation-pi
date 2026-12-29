"""The close/print/label sequence: stages follow the station state, each visible for a minimum."""

from dataclasses import replace

import pytest
from rig import FakeClock

from packstation.service import StationState
from packstation.ui.labelflow import (
    CLOSING,
    FAILED,
    MIN_STAGE_S,
    PRINT_DEADLINE_S,
    PRINTED,
    PRINTED_HOLD_S,
    PRINTING,
    WATCHDOG_MARGIN_S,
    FrameMeter,
    LabelSequence,
    MotionMode,
    is_too_slow,
    preview_lines,
    stage_detail,
    stage_title,
)

BASE = replace(StationState.blank(), verdict="empty", weight_g=0, packs_per_carton=10)


def job(phase="printing", kind="close", job_id="A-1", reprint=0, error=None, **extra):
    return {
        "id": job_id, "kind": kind, "phase": phase, "error": error, "code": "PS1-261208-0001",
        "item_name": "Masala Peanuts", "pack_count": 10, "qty": 1000, "items_per_pack": 100,
        "total_weight_g": 10012, "closed_at": "2026-12-08T14:05:09+05:30", "reprint": reprint,
        "is_partial": False, **extra,
    }


def state(label_job=None, **changes):
    return replace(BASE, label_job=label_job, **changes)


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def sequence(clock):
    flow = LabelSequence(clock=clock)
    flow.update(state())  # the first state after start: nothing to resume
    return flow


def test_nothing_shows_without_a_label_job(sequence):
    assert sequence.update(state()) is None


def test_a_close_shows_closing_then_holds_printing_until_the_printer_is_done(sequence, clock):
    assert sequence.update(state(job("printing"), is_carton_closed=True)) == CLOSING
    clock.advance(MIN_STAGE_S - 0.1)
    assert sequence.advance() == CLOSING
    clock.advance(0.1)
    assert sequence.advance() == PRINTING

    clock.advance(10)  # well inside the print deadline
    assert sequence.update(state(job("printing"), is_carton_closed=True)) == PRINTING

    assert sequence.update(state(job("printed"), is_carton_closed=True)) == PRINTED


def test_a_fast_printer_still_shows_every_stage_for_the_minimum(sequence, clock):
    assert sequence.update(state(job("printed"), is_carton_closed=True)) == CLOSING
    clock.advance(MIN_STAGE_S)
    assert sequence.advance() == PRINTING
    clock.advance(MIN_STAGE_S - 0.01)
    assert sequence.advance() == PRINTING
    clock.advance(0.01)
    assert sequence.advance() == PRINTED


def test_the_time_to_the_next_check(sequence, clock):
    sequence.update(state(job("printing"), is_carton_closed=True))
    clock.advance(0.5)
    assert sequence.seconds_to_next() == pytest.approx(MIN_STAGE_S - 0.5)
    clock.advance(1)
    sequence.advance()
    # waits for the printer; the only timer is the watchdog for a printer that never answers
    assert sequence.seconds_to_next() == pytest.approx(PRINT_DEADLINE_S + WATCHDOG_MARGIN_S - 1.5)

    sequence.update(state(job("printed"), is_carton_closed=True))
    assert sequence.seconds_to_next() == pytest.approx(MIN_STAGE_S - 0.3)  # printing is read
    clock.advance(MIN_STAGE_S)
    assert sequence.advance() == PRINTED
    assert sequence.seconds_to_next() == pytest.approx(PRINTED_HOLD_S - 0.3)


def test_a_reprint_starts_at_printing_and_names_the_reprint(sequence, clock):
    reprint = job("printing", kind="reprint", job_id="A-2", reprint=2)

    assert sequence.update(state(reprint, is_carton_closed=True)) == PRINTING
    assert stage_title(PRINTING, reprint) == "Reprint 2 - printing label"
    clock.advance(MIN_STAGE_S)
    assert sequence.update(state({**reprint, "phase": "printed"})) == PRINTED
    assert stage_title(PRINTED, reprint) == "Reprint 2 printed - stick it on the carton"


def test_stage_titles():
    close = job()
    assert stage_title(CLOSING, close) == "Closing carton"
    assert stage_title(PRINTING, close) == "Printing label"
    assert stage_title(PRINTED, close) == "Label printed - stick it on the carton"
    assert stage_title(FAILED, close) == "Printer offline - label queued"


def test_the_label_preview_lines():
    code, item, count, weight, closed = preview_lines(job())

    assert code == "PS1-261208-0001"
    assert item == "Masala Peanuts"
    assert count == "10 packs - 1000 pieces"
    assert weight == "10.012 kg"
    assert closed == "08 Dec 14:05"
    assert preview_lines(job(is_partial=True))[2] == "10 packs - 1000 pieces (partial)"


def test_a_failed_print_shows_the_error_and_cannot_be_dismissed_while_unprinted(sequence, clock):
    sequence.update(state(job("printing"), is_carton_closed=True))
    clock.advance(MIN_STAGE_S)
    sequence.advance()
    failed = job("failed", error="Cannot write to printer device /dev/usb/lp0")

    clock.advance(MIN_STAGE_S)
    assert sequence.update(state(failed, is_carton_closed=True, is_label_unprinted=True)) == FAILED
    assert stage_detail(FAILED, failed) == "Cannot write to printer device /dev/usb/lp0"
    assert sequence.is_queued
    clock.advance(600)
    assert sequence.advance() == FAILED  # it stays until tapped away or the next pack
    assert sequence.dismiss() is True


def test_a_failed_reprint_can_be_dismissed(sequence, clock):
    failed = job("failed", kind="reprint", job_id="A-3", reprint=1, error="Printer is busy")
    sequence.update(state({**failed, "phase": "printing"}, is_carton_closed=True))
    clock.advance(MIN_STAGE_S)

    assert sequence.update(state(failed, is_carton_closed=True)) == FAILED
    assert not sequence.is_queued
    assert sequence.dismiss() is True
    assert sequence.stage is None


def test_closing_and_printing_cannot_be_dismissed_but_printed_can(sequence, clock):
    sequence.update(state(job("printing"), is_carton_closed=True))
    assert sequence.dismiss() is False
    clock.advance(MIN_STAGE_S)
    assert sequence.advance() == PRINTING
    assert sequence.dismiss() is False
    sequence.update(state(job("printed"), is_carton_closed=True))
    assert sequence.dismiss() is False
    clock.advance(MIN_STAGE_S)
    assert sequence.advance() == PRINTED

    assert sequence.dismiss() is True
    assert sequence.update(state(job("printed"), is_carton_closed=True)) is None


def test_printed_hides_after_the_hold_time(sequence, clock):
    sequence.update(state(job("printed"), is_carton_closed=True))
    clock.advance(2 * MIN_STAGE_S)
    assert sequence.advance() == PRINTED

    clock.advance(PRINTED_HOLD_S - 0.1)
    assert sequence.advance() == PRINTED
    clock.advance(0.1)
    assert sequence.advance() is None


def test_printed_gives_way_to_the_next_pack_after_the_minimum(sequence, clock):
    sequence.update(state(job("printed"), is_carton_closed=True))
    clock.advance(2 * MIN_STAGE_S)
    assert sequence.advance() == PRINTED
    clock.advance(MIN_STAGE_S)

    next_pack = state(job("printed"), verdict="too_light", weight_g=2000)
    assert sequence.update(next_pack) is None


def test_printed_stays_for_the_minimum_even_when_the_next_pack_arrives(sequence, clock):
    sequence.update(state(job("printed"), is_carton_closed=True))
    clock.advance(2 * MIN_STAGE_S)
    sequence.advance()
    clock.advance(0.2)

    next_pack = state(job("printed"), verdict="in_range", weight_g=1000)
    assert sequence.update(next_pack) == PRINTED
    clock.advance(MIN_STAGE_S)
    assert sequence.advance() is None


def test_skipping_the_label_hides_the_failure_at_once(sequence, clock):
    failed = job("failed", error="Printer is busy")
    sequence.update(state(failed, is_carton_closed=True, is_label_unprinted=True))
    clock.advance(3 * MIN_STAGE_S)
    assert sequence.advance() == FAILED

    assert sequence.update(state({**failed, "phase": "skipped"}, is_carton_closed=True)) is None


def test_retry_from_a_failure_goes_straight_to_printing(sequence, clock):
    failed = job("failed", error="Printer is busy")
    sequence.update(state(failed, is_carton_closed=True, is_label_unprinted=True))
    clock.advance(3 * MIN_STAGE_S)
    sequence.advance()

    retry = job("printing", kind="print", job_id="A-9")
    assert sequence.update(state(retry, is_carton_closed=True)) == PRINTING


def test_a_restarted_ui_resumes_printing_from_the_state_without_closing_again(clock):
    flow = LabelSequence(clock=clock)

    assert flow.update(state(job("printing"), is_carton_closed=True)) == PRINTING
    clock.advance(MIN_STAGE_S)
    assert flow.update(state(job("printed"), is_carton_closed=True)) == PRINTED


def test_a_restarted_ui_shows_an_unprinted_label_failure(clock):
    flow = LabelSequence(clock=clock)
    failed = job("failed", kind="print", error="Label not printed for PS1-261208-0001")

    assert flow.update(state(failed, is_carton_closed=True, is_label_unprinted=True)) == FAILED


def test_a_restarted_ui_does_not_replay_finished_jobs(clock):
    flow = LabelSequence(clock=clock)
    assert flow.update(state(job("printed"), is_carton_closed=True)) is None

    other = LabelSequence(clock=clock)
    reprint_failed = job("failed", kind="reprint", reprint=1, error="Printer is busy")
    assert other.update(state(reprint_failed, is_carton_closed=True)) is None


def test_a_lost_connection_resumes_from_the_next_state(sequence, clock):
    sequence.update(state(job("printing"), is_carton_closed=True))
    assert sequence.stage == CLOSING

    sequence.reset()
    assert sequence.stage is None
    assert sequence.update(state(job("printing"), is_carton_closed=True)) == PRINTING


# --- frame rate ------------------------------------------------------------------------------------


def test_the_frame_meter_counts_frames_per_second():
    meter = FrameMeter()
    meter.begin(10.0)
    for _frame in range(30):
        meter.frame()

    assert meter.finish(11.0) == pytest.approx(30)
    assert not is_too_slow(30)
    assert is_too_slow(12)


def test_a_short_animation_says_nothing_about_the_frame_rate():
    meter = FrameMeter()
    meter.begin(10.0)
    meter.frame()

    assert meter.finish(10.2) is None
    assert not is_too_slow(None)
    meter.frame()
    assert meter.finish(20.0) is None


def test_an_animation_nothing_was_drawn_for_is_not_judged():
    """A covered or blanked screen draws nothing; that says nothing about its speed."""
    meter = FrameMeter()
    meter.begin(10.0)
    meter.frame()

    assert meter.finish(11.0) is None


def test_many_jobs_are_remembered_without_growing(sequence, clock):
    for number in range(3):
        sequence.update(state(job("printed", job_id=f"J-{number}"), is_carton_closed=True))
        clock.advance(3 * MIN_STAGE_S)
        sequence.advance()
        sequence.dismiss()

    assert sequence.update(state(job("printed", job_id="J-2"), is_carton_closed=True)) is None
    assert not hasattr(sequence, "_seen")



# --- fix round 1 -----------------------------------------------------------------------------------


def test_a_real_failure_shows_at_once_without_waiting_for_the_stages(sequence, clock):
    failed = job("failed", error="Printer is busy")
    assert sequence.update(state(failed, is_carton_closed=True, is_label_unprinted=True)) == FAILED

    other = job("printing", job_id="B-1", kind="print")
    sequence.update(state(other, is_carton_closed=True))
    clock.advance(0.1)
    assert sequence.update(state({**other, "phase": "failed", "error": "x"},
                                 is_carton_closed=True, is_label_unprinted=True)) == FAILED


def test_failed_shows_even_in_the_moment_before_the_label_counts_as_unprinted(sequence, clock):
    failed = job("failed", error="Printer is busy")

    assert sequence.update(state(failed, is_carton_closed=True, is_label_unprinted=False)) == FAILED
    assert sequence.update(state(failed, is_carton_closed=True, is_label_unprinted=True)) == FAILED
    assert sequence.is_queued
    clock.advance(100)
    assert sequence.advance() == FAILED


def test_an_unknown_phase_is_a_failure_with_a_message(sequence, clock):
    odd = job("queued")

    assert sequence.update(state(odd, is_carton_closed=True)) == FAILED
    assert stage_detail(FAILED, odd) == "The printer reported an unknown state: queued"


def test_a_printer_that_never_answers_gets_an_exit(sequence, clock):
    stuck = job("printing", deadline_s=10)
    sequence.update(state(stuck, is_carton_closed=True))
    clock.advance(MIN_STAGE_S)
    assert sequence.advance() == PRINTING
    assert sequence.seconds_to_next() == pytest.approx(10 + WATCHDOG_MARGIN_S - MIN_STAGE_S)

    clock.advance(10 + WATCHDOG_MARGIN_S - MIN_STAGE_S)
    assert sequence.advance() == FAILED
    assert sequence.is_stalled
    assert stage_title(FAILED, stuck, stalled=True) == "Printer not responding"
    assert sequence.can_dismiss

    assert sequence.update(state({**stuck, "phase": "printed"}, is_carton_closed=True)) == PRINTED
    assert not sequence.is_stalled


def test_a_dismissed_stall_comes_back_when_the_print_ends(sequence, clock):
    stuck = job("printing")
    sequence.update(state(stuck, is_carton_closed=True))
    clock.advance(MIN_STAGE_S + PRINT_DEADLINE_S + WATCHDOG_MARGIN_S)
    assert sequence.advance() == FAILED
    assert sequence.dismiss()
    assert sequence.update(state(stuck, is_carton_closed=True)) is None

    failed = {**stuck, "phase": "failed", "error": "Printer device timed out"}
    assert sequence.update(state(failed, is_carton_closed=True, is_label_unprinted=True)) == FAILED
    assert not sequence.is_stalled


def test_the_light_animation_needs_two_slow_ones_and_is_tried_again_later():
    mode = MotionMode()
    assert mode.start_animation() is False
    mode.record(12.0)
    assert not mode.is_light  # one slow animation is not enough
    mode.record(60.0)
    mode.record(12.0)
    assert not mode.is_light  # not in a row
    mode.record(10.0)
    assert mode.is_light

    runs = [mode.start_animation() for _ in range(MotionMode.PROBE_EVERY)]
    assert runs[:-1] == [True] * (MotionMode.PROBE_EVERY - 1)
    assert runs[-1] is False  # a full-speed probe
    mode.record(9.0)
    assert mode.is_light
    runs = [mode.start_animation() for _ in range(MotionMode.PROBE_EVERY)]
    assert runs[-1] is False
    mode.record(58.0)
    assert not mode.is_light


def test_light_animations_are_not_judged():
    mode = MotionMode()
    mode.record(10.0)
    mode.record(10.0)
    assert mode.start_animation() is True

    mode.record(6.0)  # a light animation draws few frames by design
    mode.record(None)

    assert mode.is_light
