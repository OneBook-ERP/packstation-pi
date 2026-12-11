"""The service's box weigh step: the closed box is weighed and its label prints by itself."""

import threading
import time

import pytest
from operator_fixtures import ASHA_PIN
from rig import BOX_SETTINGS, ITEM_CONFIG, Rig

from packstation.printing.transport import SimulatedPrinter
from packstation.service import LOGIN_BOX_MESSAGE, SWITCH_REFUSED_MESSAGE, start_daemon_thread


class SlowPrinter(SimulatedPrinter):
    """Holds every label until released, like a printer that takes its time."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def send(self, data):
        assert self.release.wait(5)
        super().send(data)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path, box=True)


def labels(rig):
    return [data.decode("ascii") for data in rig.printer.sent]


def finish_packs(rig, count=10):
    """Weigh the packs; the last one stays on the platform for one more tick."""
    rig.weigh_packs(count - 1)
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(1.1)
    accepted = rig.service.tick()
    assert accepted.verdict == "accepted"
    return rig.service.tick()


def test_the_last_pack_starts_the_box_weigh_and_nothing_prints_yet(rig):
    state = finish_packs(rig)
    assert state.verdict == "box_clear"
    assert state.box["expected_g"] == 10350
    assert state.box["tolerance_g"] == 50
    assert state.box["net_g"] == 10000
    assert state.box["packing_g"] == 350
    assert state.box["is_partial"] is False
    assert state.pack_count == 10
    assert not state.is_carton_closed
    assert rig.printer.sent == []
    assert rig.store.current_open_carton().status == "weighing"


def test_a_box_in_range_prints_the_label_with_the_box_weight_automatically(rig):
    finish_packs(rig)
    code = rig.store.current_open_carton().code
    state = rig.weigh_box(10362)
    assert len(rig.printer.sent) == 1
    label = labels(rig)[0]
    assert code in label
    assert "WEIGHT: 10.362 kg" in label
    assert rig.store.last_closed_carton().gross_weight_g == 10362
    assert rig.store.current_open_carton() is None
    assert rig.service.tick().is_carton_closed
    assert state.label_job["total_weight_g"] == 10362


def test_an_out_of_range_box_says_how_much_and_prints_nothing(rig):
    finish_packs(rig)
    light = rig.weigh_box(10230)
    assert light.verdict == "box_too_light"
    assert light.delta_g == 120
    heavy = rig.weigh_box(10480)
    assert heavy.verdict == "box_too_heavy"
    assert heavy.delta_g == -130
    assert heavy.box["steady_g"] == 10480
    assert rig.printer.sent == []
    assert rig.store.current_open_carton().status == "weighing"


def test_the_box_can_be_weighed_again_any_number_of_times(rig):
    finish_packs(rig)
    rig.weigh_box(10230)
    rig.weigh_box(10480)
    rig.weigh_box(10350)
    rig.clock.advance(5)
    rig.service.tick()
    assert len(rig.printer.sent) == 1
    assert "WEIGHT: 10.350 kg" in labels(rig)[0]


def test_restart_while_awaiting_the_box_resumes_with_the_packs_and_no_label(rig):
    finish_packs(rig)
    rig.scale.set_weight(10362)
    rig.service.tick()
    rig.service = rig.build_service()
    rig.clock.advance(5)
    state = rig.service.tick()
    assert state.verdict == "box_clear"
    assert state.pack_weights_g == [1000] * 10
    assert rig.printer.sent == []
    rig.weigh_box(10362)
    assert len(rig.printer.sent) == 1
    assert "WEIGHT: 10.362 kg" in labels(rig)[0]


def test_restart_after_the_box_was_accepted_before_the_print_keeps_the_label_pending(rig):
    rig.service = rig.build_service(print_runner=lambda job: None)
    finish_packs(rig)
    rig.weigh_box(10362)
    assert rig.printer.sent == []
    rig.service = rig.build_service()
    state = rig.service.tick()
    assert state.is_label_unprinted
    reply = rig.service.handle_command({"cmd": "reprint"})
    assert reply["ok"], reply
    assert "WEIGHT: 10.362 kg" in labels(rig)[0]
    assert rig.service.tick().label_job["kind"] == "print"


def test_a_partial_close_weighs_the_box_with_packs_so_far_plus_packing(rig):
    rig.weigh_packs(3)
    rig.service.close_partial()
    assert rig.printer.sent == []
    state = rig.service.tick()
    assert state.box["expected_g"] == 3350
    assert state.box["is_partial"] is True
    rig.weigh_box(3350)
    label = labels(rig)[0]
    assert "PARTIAL" in label
    assert "WEIGHT: 3.350 kg" in label


def test_close_carton_is_refused_while_the_box_waits(rig):
    finish_packs(rig)
    reply = rig.service.handle_command({"cmd": "close_carton"})
    assert reply["ok"] is False
    assert rig.store.current_open_carton().status == "weighing"
    assert rig.printer.sent == []


def test_void_while_awaiting_the_box_discards_the_carton(rig):
    finish_packs(rig)
    code = rig.store.current_open_carton().code
    reply = rig.service.handle_command({"cmd": "void", "reason": "Box torn"})
    assert reply["ok"], reply
    assert rig.store.current_open_carton() is None
    assert rig.store.unsynced_cartons() == []
    state = rig.weigh_box(10350)
    assert state.box is None
    assert rig.printer.sent == []
    voids = [event for event in rig.store.events() if event[1] == "void"]
    assert [(event[3], event[4]) for event in voids] == [(code, "10 packs: Box torn")]


def test_void_while_awaiting_the_box_needs_no_scale(rig):
    finish_packs(rig)
    rig.scale.disconnect()
    assert rig.service.tick().verdict == "scale_unavailable"
    reply = rig.service.handle_command({"cmd": "void", "reason": "Scale broken"})
    assert reply["ok"], reply
    assert rig.store.current_open_carton() is None


def test_an_item_without_box_weigh_keeps_the_close_button_flow(tmp_path):
    rig = Rig(tmp_path, box=False)
    rig.weigh_packs(10)
    rig.scale.set_weight(1000)
    state = rig.service.tick()
    assert state.verdict == "carton_full"
    assert state.box is None
    rig.service.close_carton()
    assert "WEIGHT: 10.000 kg" in labels(rig)[0]


def test_item_settings_changed_mid_carton_apply_from_the_next_carton(rig):
    rig.weigh_packs(5)
    rig.store.save_item_config({**ITEM_CONFIG, **BOX_SETTINGS, "packing_weight_g": 500})
    state = finish_packs(rig, 5)
    assert state.box["expected_g"] == 10350
    rig.weigh_box(10350)
    rig.scale.set_weight(0)
    rig.service.tick()
    state = finish_packs(rig)
    assert state.box["expected_g"] == 10500
    assert state.box["packing_g"] == 500


def test_switching_item_is_refused_while_the_box_waits(rig):
    rig.store.save_item_list([ITEM_CONFIG, {**ITEM_CONFIG, "item": "ITEM-2"}])
    finish_packs(rig)
    reply = rig.service.handle_command({"cmd": "select_item", "item": "ITEM-2"})
    assert reply == {"ok": False, "error": SWITCH_REFUSED_MESSAGE}
    assert rig.service.tick().item_switch_blocked is not None


def test_pack_hold_follows_the_item(tmp_path):
    rig = Rig(tmp_path)
    rig.store.save_item_config({**ITEM_CONFIG, "pack_hold_s": 3})
    rig.service.tick()
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(2.5)
    state = rig.service.tick()
    assert state.verdict == "in_range"
    assert state.hold_total_ms == 3000
    rig.clock.advance(0.6)
    assert rig.service.tick().verdict == "accepted"


def test_the_box_hold_follows_the_carton(tmp_path):
    rig = Rig(tmp_path, box=True)
    rig.store.save_item_config({**ITEM_CONFIG, **BOX_SETTINGS, "box_hold_s": 3})
    finish_packs(rig)
    state = rig.weigh_box(10350)
    assert state.verdict == "box_in_range"
    assert state.hold_total_ms == 3000
    rig.clock.advance(2)
    assert rig.service.tick().verdict == "box_accepted"
    assert len(rig.printer.sent) == 1


def test_no_box_is_accepted_while_the_screen_is_locked(tmp_path):
    rig = Rig(tmp_path, box=True, login=True)
    assert rig.service.handle_command({"cmd": "login", "operator_id": "OP-ASHA", "pin": ASHA_PIN})["ok"]
    rig.service.tick()
    finish_packs(rig)
    assert rig.service.handle_command({"cmd": "logout"})["ok"]
    state = rig.weigh_box(10350)
    rig.clock.advance(5)
    state = rig.service.tick()
    assert state.locked
    assert state.message == LOGIN_BOX_MESSAGE
    assert state.verdict != "box_accepted"
    assert rig.printer.sent == []
    assert rig.store.current_open_carton().status == "weighing"
    assert rig.service.handle_command({"cmd": "login", "operator_id": "OP-ASHA", "pin": ASHA_PIN})["ok"]
    rig.clock.advance(5)
    assert rig.service.tick().verdict == "box_clear"  # the box goes back on after the login
    assert rig.printer.sent == []
    rig.weigh_box(10350)
    assert len(rig.printer.sent) == 1


def test_the_next_carton_needs_the_box_lifted_first(rig):
    finish_packs(rig)
    rig.weigh_box(10362)
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(1.1)
    state = rig.service.tick()
    assert state.verdict != "accepted"
    assert rig.store.current_open_carton() is None
    rig.scale.set_weight(0)
    rig.service.tick()
    assert rig.weigh_pack().pack_count == 1


def test_scale_lost_during_the_box_weigh_keeps_the_carton(rig):
    finish_packs(rig)
    rig.scale.disconnect()
    state = rig.service.tick()
    assert state.verdict == "scale_unavailable"
    assert state.message == "box weigh waits for the scale - carton kept with 10 packs"
    assert rig.store.current_open_carton().status == "weighing"
    rig.weigh_box(10350)
    assert len(rig.printer.sent) == 1


def test_a_legacy_open_carton_finishes_with_the_close_button(rig):
    carton = rig.store.open_carton("ITEM-1", 1000, 20, 10, "Masala Peanuts")
    rig.store._connection.execute(
        "UPDATE cartons SET packing_weight_g = NULL, box_tolerance_g = NULL, pack_hold_s = NULL,"
        " box_hold_s = NULL WHERE id = ?", (carton.id,),
    )
    rig.store._connection.commit()
    for _ in range(9):
        rig.store.add_pack(carton.id, 1000)
    rig.service = rig.build_service()
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(10.1)  # a legacy carton holds packs for the built-in 10 s
    assert rig.service.tick().verdict == "accepted"
    state = rig.service.tick()
    assert state.verdict == "carton_full"
    assert state.box is None
    rig.service.close_carton()
    assert "WEIGHT: 10.000 kg" in labels(rig)[0]
    assert rig.store.last_closed_carton().gross_weight_g is None


def test_the_box_band_follows_the_station_band_within_half_the_box_tolerance(tmp_path):
    rig = Rig(tmp_path, box=True, scale_stable_band_g=40)
    finish_packs(rig)
    rig.service.tick()
    assert rig.service._box.stable_band_g == 25


def test_the_accepting_tick_hands_the_label_to_the_print_thread(tmp_path):
    rig = Rig(tmp_path, box=True, printer=SlowPrinter())
    rig.service = rig.build_service(print_runner=start_daemon_thread)
    finish_packs(rig)
    state = rig.weigh_box(10350)
    assert state.verdict == "box_accepted"
    assert state.label_job["phase"] == "printing"
    assert rig.printer.sent == []
    assert rig.store.last_closed_carton().gross_weight_g == 10350
    rig.printer.release.set()
    deadline = time.monotonic() + 5
    while rig.service.tick().label_job["phase"] == "printing" and time.monotonic() < deadline:
        time.sleep(0.01)
    state = rig.service.tick()
    assert state.label_job["phase"] == "printed"
    assert not state.is_label_unprinted
    assert "WEIGHT: 10.350 kg" in rig.printer.sent[0].decode("ascii")


def test_a_failing_print_job_is_logged_and_does_not_escape_the_thread(caplog):
    done = threading.Event()

    def job():
        done.set()
        raise RuntimeError("printer exploded")

    start_daemon_thread(job)
    assert done.wait(5)
    deadline = time.monotonic() + 5
    while "Printing the label failed" not in caplog.text and time.monotonic() < deadline:
        time.sleep(0.01)
    assert "Printing the label failed" in caplog.text


def test_an_accepted_box_counts_as_activity_for_the_auto_lock(tmp_path):
    rig = Rig(tmp_path, box=True, login=True, auto_lock_minutes=1)
    assert rig.service.handle_command({"cmd": "login", "operator_id": "OP-ASHA", "pin": ASHA_PIN})["ok"]
    rig.service.tick()
    finish_packs(rig)
    rig.clock.advance(50)
    rig.weigh_box(10350)
    rig.clock.advance(30)
    assert not rig.service.tick().locked
