"""With the printer off, packing goes on; labels queue and print when it is back."""

import pytest
from rig import FailingPrinter, Rig
from test_ui import client, show, window  # noqa: F401  (fixtures)

from packstation.service import PRINT_RETRY_S


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path, printer=FailingPrinter())


def pack_carton(rig):
    rig.weigh_packs(10)
    rig.service.close_carton()
    return rig.service.tick()


def codes(rig):
    return [data.decode("ascii") for data in rig.printer.sent]


def test_packing_goes_on_while_the_label_waits(rig):
    state = pack_carton(rig)
    assert state.labels_queued == 1

    state = rig.weigh_pack()

    assert state.pack_count == 1
    assert state.labels_queued == 1


def test_queued_labels_are_counted(rig):
    pack_carton(rig)
    assert pack_carton(rig).labels_queued == 2


def test_queued_labels_print_oldest_first_once_the_printer_is_back(rig):
    pack_carton(rig)
    first = rig.store.oldest_unprinted_carton().code
    pack_carton(rig)
    rig.printer.is_broken = False

    rig.clock.advance(PRINT_RETRY_S + 1)
    rig.service.tick()
    state = rig.service.tick()

    assert state.labels_queued == 0
    assert state.printer_error is None
    assert len(codes(rig)) == 2 and first in codes(rig)[0]


def test_the_printer_is_not_hammered_between_tries(rig):
    tries = []
    send = rig.printer.send
    rig.printer.send = lambda data: (tries.append(1), send(data))
    pack_carton(rig)
    for _ in range(20):
        rig.service.tick()

    assert len(tries) == 1


def test_a_queued_print_does_not_take_over_the_screen(rig):
    pack_carton(rig)
    job = rig.service.tick().label_job
    rig.printer.is_broken = False
    rig.clock.advance(PRINT_RETRY_S + 1)
    rig.service.tick()

    assert rig.service.tick().label_job["id"] == job["id"]


def test_the_item_can_be_switched_with_labels_waiting(rig):
    pack_carton(rig)
    assert rig.service.tick().item_switch_blocked is None


def test_the_badge_shows_how_many_wait(window, client):
    show(client, labels_queued=3, printer_error="Printer not found")
    assert window.printer_icon.badge == 3

    show(client, labels_queued=0)
    assert window.printer_icon.badge == 0


JOB = {"id": "j-1", "kind": "close", "phase": "failed", "error": "Printer not found",
       "code": "PS-1-ABC", "item_name": "Box", "pack_count": 10, "qty": 10, "total_weight_g": 4400,
       "closed_at": "2026-12-29T20:00:00", "deadline_s": 10}


def test_a_failed_print_can_be_closed_and_names_the_box(window, client):
    show(client, label_job=JOB, is_label_unprinted=True, labels_queued=1,
         printer_error="Printer not found", carton_code="PS-1-ABC", is_carton_closed=True)
    overlay = window.label_overlay

    assert overlay.title_text == "Printer offline - label queued"
    assert overlay.detail_text.startswith("Box PS-1-ABC")  # the box it belongs to
    assert overlay.done_button.isVisible()
    overlay.done_button.click()
    assert not overlay.isVisible()


def test_a_failed_print_closes_by_itself_when_packing_goes_on(window, client):
    show(client, label_job=JOB, is_label_unprinted=True, labels_queued=1, carton_code="PS-1-ABC")
    window.label_overlay.sequence._started -= 60
    show(client, label_job=JOB, is_label_unprinted=True, labels_queued=1, verdict="in_range",
         weight_g=1000)

    assert not window.label_overlay.isVisible()
