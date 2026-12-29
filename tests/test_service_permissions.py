"""Supervisor-only station actions, checked in the service (spec 4.4), and the box override."""

import logging

import pytest
from operator_fixtures import ASHA_PIN, MEERA_BADGE, MEERA_PIN, RAVI_PIN
from rig import FailingPrinter, Rig

from packstation.service import (
    BOX_CHANGED,
    BOX_NOT_STEADY,
    BOX_NOT_WAITING,
    COMMANDS_WHILE_LOCKED,
    LOGIN_OFF_NOTICE,
    OVERRIDE_REASONS,
    SUPERVISOR_COMMANDS,
    SUPERVISOR_NEEDED,
)

REASON = "Different carton or cover used"
MEERA = {"supervisor_id": "OP-MEERA", "supervisor_pin": MEERA_PIN}


def command(rig, name, **fields):
    return rig.service.handle_command({"cmd": name, **fields})


def log_in(rig, operator_id="OP-ASHA", pin=ASHA_PIN):
    reply = command(rig, "login", operator_id=operator_id, pin=pin)
    assert reply["ok"], reply
    rig.service.tick()


def refused_for_a_supervisor(reply):
    assert reply["ok"] is False, reply
    assert reply["supervisor_needed"] is True
    assert reply["error"] == SUPERVISOR_NEEDED


def finish_packs(rig, count=10):
    """Weigh the packs; the last pack is lifted, so the carton waits for its box."""
    rig.weigh_packs(count)
    assert rig.store.current_open_carton().status == "weighing"


@pytest.fixture
def box_rig(tmp_path):
    rig = Rig(tmp_path, box=True, login=True)
    log_in(rig)
    return rig


def heavy_box(rig):
    """The box reads a steady 10480 g: 130 g over the expected 10350 g (+-50 g)."""
    finish_packs(rig)
    state = rig.weigh_box(10480)
    assert state.box["steady_g"] == 10480
    return rig.store.current_open_carton()


def test_the_matrix_constants():
    assert OVERRIDE_REASONS == ("Different carton or cover used", "Box damaged or wet",
                                "Packs re-checked by hand", "Other - supervisor will explain")
    assert SUPERVISOR_COMMANDS == {"close_partial", "void", "accept_box", "skip_label", "allow_weight",
                                   "scan_devices", "test_device", "set_device", "pairing_pin",
                                   "pairing_cancel"}
    assert not {"scan_devices", "pairing_pin", "pairing_cancel"} & COMMANDS_WHILE_LOCKED
    assert "devices" in COMMANDS_WHILE_LOCKED


@pytest.mark.parametrize("name", ["close_partial", "void", "accept_box"])
def test_an_operator_cannot_close_early_void_or_override_without_a_supervisor(tmp_path, name):
    rig = Rig(tmp_path, box=True, login=True)
    log_in(rig)
    if name == "accept_box":
        heavy_box(rig)
    else:
        rig.weigh_packs(3)
    before = rig.store.current_open_carton()
    reply = command(rig, name, reason=REASON, weight_g=10480)
    refused_for_a_supervisor(reply)
    assert rig.store.current_open_carton() == before
    assert rig.printer.sent == []


@pytest.mark.parametrize("name", ["scan_devices", "test_device", "set_device", "pairing_pin",
                                  "pairing_cancel"])
def test_device_setup_commands_need_a_supervisor(tmp_path, name):
    rig = Rig(tmp_path, login=True)
    log_in(rig)
    reply = command(rig, name, device="scale", kind="serial", port="/dev/ttyACM0", pin="0000")
    refused_for_a_supervisor(reply)
    assert command(rig, "devices")["ok"]


def test_a_supervisor_pin_with_the_command_authorises_it_and_is_journalled(box_rig):
    rig = box_rig
    rig.weigh_packs(3)
    code = rig.store.current_open_carton().code
    reply = command(rig, "close_partial", **MEERA)
    assert reply["ok"], reply
    carton = rig.store.current_open_carton()
    assert (carton.status, carton.is_partial) == ("weighing", True)
    events = [event for event in rig.store.events() if event[1] == "close_partial"]
    assert [(event[2], event[3]) for event in events] == [("OP-MEERA", code)]
    assert events[0][4] == "3 packs (for OP-ASHA)"
    assert command(rig, "void", reason="Wrong item packed", **MEERA)["ok"]
    voids = [event for event in rig.store.events() if event[1] == "void"]
    assert [(event[2], event[3], event[4]) for event in voids] == [
        ("OP-MEERA", code, "3 packs: Wrong item packed (for OP-ASHA)")
    ]
    assert rig.store.current_open_carton() is None


def test_a_supervisor_badge_with_the_command_authorises_it(box_rig):
    rig = box_rig
    rig.weigh_packs(2)
    assert command(rig, "void", supervisor_badge=MEERA_BADGE)["ok"]
    assert rig.store.current_open_carton() is None


def test_a_logged_in_supervisor_needs_no_second_pin(tmp_path):
    rig = Rig(tmp_path, box=True, login=True)
    log_in(rig, "OP-MEERA", MEERA_PIN)
    rig.weigh_packs(2)
    assert command(rig, "close_partial")["ok"]
    assert command(rig, "void")["ok"]
    voids = [event for event in rig.store.events() if event[1] == "void"]
    assert [(event[2], event[4]) for event in voids] == [("OP-MEERA", "2 packs: Voided at the station")]
    assert command(rig, "scan_devices", bluetooth=False)["ok"]


def test_a_wrong_supervisor_pin_on_an_override_counts_towards_the_lockout(box_rig):
    rig = box_rig
    heavy_box(rig)
    for _ in range(5):
        reply = command(rig, "accept_box", reason=REASON, weight_g=10480,
                        supervisor_id="OP-MEERA", supervisor_pin="0000")
        assert reply["ok"] is False
    assert rig.service.tick().lockouts == {"OP-MEERA": 60}
    assert rig.store.current_open_carton().status == "weighing"


def test_an_operator_pin_is_no_supervisor_pin(box_rig):
    rig = box_rig
    rig.weigh_packs(2)
    reply = command(rig, "void", supervisor_id="OP-RAVI", supervisor_pin=RAVI_PIN)
    assert reply["error"] == "Ravi Shankar is not a supervisor"
    assert rig.store.current_open_carton() is not None


def test_override_accepts_the_steady_reading_and_prints_it(box_rig):
    rig = box_rig
    carton = heavy_box(rig)
    reply = command(rig, "accept_box", reason=REASON, weight_g=10480, **MEERA)
    assert reply["ok"], reply
    closed = rig.store.last_closed_carton()
    assert closed.code == carton.code
    assert closed.status == "closed"
    assert closed.gross_weight_g == 10480
    assert closed.box_override is True
    assert (closed.override_reason, closed.override_supervisor) == (REASON, "OP-MEERA")
    assert closed.closed_by_id == "OP-ASHA"
    assert closed.printed_at is not None
    assert "WEIGHT: 10.480 kg" in rig.printer.sent[-1].decode("ascii")
    events = [event for event in rig.store.events() if event[1] == "box_override"]
    assert [(event[2], event[3], event[4]) for event in events] == [
        ("OP-MEERA", carton.code, f"reading 10480 g, expected 10350 g (+-50 g): {REASON}")
    ]
    assert rig.service.tick().is_carton_closed


def test_override_without_a_reason_is_refused(box_rig):
    rig = box_rig
    heavy_box(rig)
    for reason in (None, "", "   ", "x" * 201):
        reply = command(rig, "accept_box", reason=reason, weight_g=10480, **MEERA)
        assert reply["ok"] is False, reason
    assert rig.store.current_open_carton().status == "weighing"
    assert command(rig, "accept_box", reason="x" * 200, weight_g=10480, **MEERA)["ok"]


def test_override_without_a_steady_box_is_refused(box_rig):
    rig = box_rig
    heavy_box(rig)
    rig.scale.set_weight(0)
    rig.service.tick()
    reply = command(rig, "accept_box", reason=REASON, weight_g=10480, **MEERA)
    assert reply == {"ok": False, "error": BOX_NOT_STEADY}
    assert rig.store.current_open_carton().status == "weighing"


def test_override_with_a_weight_that_no_longer_matches_is_refused(box_rig):
    rig = box_rig
    heavy_box(rig)
    rig.weigh_box(10230)
    reply = command(rig, "accept_box", reason=REASON, weight_g=10480, **MEERA)
    assert reply == {"ok": False, "error": BOX_CHANGED}
    reply = command(rig, "accept_box", reason=REASON, weight_g="10480", **MEERA)
    assert reply == {"ok": False, "error": BOX_CHANGED}
    assert rig.store.current_open_carton().status == "weighing"
    assert command(rig, "accept_box", reason=REASON, weight_g=10232, **MEERA)["ok"]
    assert rig.store.last_closed_carton().gross_weight_g == 10230


def test_override_when_no_box_waits_is_refused(box_rig):
    rig = box_rig
    rig.weigh_packs(3)
    reply = command(rig, "accept_box", reason=REASON, weight_g=10480, **MEERA)
    assert reply == {"ok": False, "error": BOX_NOT_WAITING}
    assert rig.store.current_open_carton().status == "open"


def test_an_operator_retries_an_unprinted_label_but_a_reprint_needs_a_supervisor(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter(), login=True)
    log_in(rig)
    rig.weigh_packs(10)
    command(rig, "close_carton")
    assert rig.service.tick().is_label_unprinted
    rig.printer.is_broken = False
    assert command(rig, "reprint")["ok"]  # the first label: the operator's own
    carton = rig.store.last_closed_carton()
    assert carton.printed_at is not None
    refused_for_a_supervisor(command(rig, "reprint"))
    assert rig.store.last_closed_carton().reprint_count == 0
    assert command(rig, "reprint", **MEERA)["ok"]
    assert rig.store.reprint_log(carton.id) == [("OP-MEERA",)]


def test_with_login_off_every_action_works_without_confirmation(tmp_path):
    rig = Rig(tmp_path, box=True)
    rig.weigh_packs(3)
    assert command(rig, "close_partial")["ok"]
    rig.weigh_box(3480)  # three packs: 3000 + 350 expected, 3480 is 130 g heavy
    assert command(rig, "accept_box", reason=REASON, weight_g=3480)["ok"]
    closed = rig.store.last_closed_carton()
    assert (closed.gross_weight_g, closed.box_override, closed.override_supervisor) == (
        3480, True, None)
    assert command(rig, "reprint")["ok"]
    assert command(rig, "scan_devices", bluetooth=False)["ok"]
    assert command(rig, "test_device", device="scale")["ok"]
    rig.scale.set_weight(0)
    rig.service.tick()
    rig.weigh_pack()
    assert command(rig, "void")["ok"]
    journal = {event[1]: event[2] for event in rig.store.events()}
    assert journal["box_override"] is None and journal["void"] is None


def test_login_off_is_logged_at_start(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    Rig(tmp_path)
    assert [record.getMessage() for record in caplog.records].count(LOGIN_OFF_NOTICE) == 1
    assert LOGIN_OFF_NOTICE == "Login is off: supervisor actions need no confirmation"
    caplog.clear()
    (tmp_path / "on").mkdir()
    Rig(tmp_path / "on", login=True)
    assert LOGIN_OFF_NOTICE not in caplog.text


def test_a_print_runner_that_cannot_start_frees_the_printer(tmp_path):
    rig = Rig(tmp_path, box=True)

    def broken_runner(job):
        raise RuntimeError("can't start new thread")

    rig.service = rig.build_service(print_runner=broken_runner)
    finish_packs(rig)
    state = rig.weigh_box(10350)
    closed = rig.store.last_closed_carton()
    assert closed.status == "closed" and closed.printed_at is None
    assert closed.gross_weight_g == 10350
    state = rig.service.tick()
    assert state.is_label_unprinted
    assert state.label_job["phase"] == "failed"
    assert command(rig, "reprint")["ok"]  # not "Printer is busy"
    assert rig.store.last_closed_carton().printed_at is not None


def test_a_label_that_prints_between_the_check_and_the_reprint_still_needs_a_supervisor(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter(), login=True)
    log_in(rig)
    rig.weigh_packs(10)
    command(rig, "close_carton")
    carton = rig.store.last_closed_carton()
    assert carton.printed_at is None
    rig.printer.is_broken = False
    service = rig.service
    checked = service._needs_supervisor

    def check_then_the_print_thread_finishes(name):
        answer = checked(name)
        with service._lock:  # the automatic print completes right after the check
            service._record_print_result(carton, None)
        return answer

    service._needs_supervisor = check_then_the_print_thread_finishes
    sent = len(rig.printer.sent)
    refused_for_a_supervisor(command(rig, "reprint"))
    assert len(rig.printer.sent) == sent
    assert rig.store.last_closed_carton().reprint_count == 0


@pytest.mark.parametrize("weight", [float("nan"), float("inf"), float("-inf")])
def test_override_with_a_weight_that_is_not_finite_is_refused(box_rig, weight):
    heavy_box(box_rig)
    reply = command(box_rig, "accept_box", reason=REASON, weight_g=weight, **MEERA)
    assert reply == {"ok": False, "error": BOX_CHANGED}
    assert box_rig.store.current_open_carton().status == "weighing"
