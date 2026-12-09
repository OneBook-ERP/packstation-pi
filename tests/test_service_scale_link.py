"""Task 12 service side: a scale that drops mid-carton, and the Bluetooth pairing PIN request."""

import json
import logging
import threading
import time

import pytest
from rig import Rig
from test_service_devices import MAC, SIMULATE_BOTH, DeviceRig

from packstation.devices import DeviceChoice, scale_status


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


# --- the scale drops in the middle of a carton --------------------------------------------------


def test_a_scale_that_drops_mid_carton_keeps_the_carton_and_says_packing_resumes(rig):
    rig.weigh_packs(2)
    code = rig.service.tick().carton_code

    rig.scale.disconnect()
    state = rig.service.tick()

    assert state.verdict == "scale_unavailable"
    assert state.carton_code == code
    assert state.pack_count == 2
    assert state.pack_weights_g == [1000, 1000]
    assert "kept" in state.message
    assert "resumes" in state.message
    assert rig.store.current_open_carton().code == code


def test_packing_resumes_on_the_same_carton_once_the_scale_is_back(rig):
    rig.weigh_packs(2)
    code = rig.service.tick().carton_code
    rig.scale.disconnect()
    rig.service.tick()
    rig.clock.advance(5)
    rig.service.tick()

    rig.scale.set_weight(0)
    assert rig.service.tick().message is None
    state = rig.weigh_pack()

    assert state.verdict == "accepted"
    assert state.carton_code == code
    assert state.pack_count == 3


def test_a_pack_left_on_the_platform_across_a_drop_is_not_counted_twice(rig):
    rig.weigh_packs(1)
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(1.1)
    assert rig.service.tick().pack_count == 2  # accepted, still on the platform

    rig.scale.disconnect()
    rig.service.tick()
    rig.scale.set_weight(1000)
    rig.service.tick()
    rig.clock.advance(3)
    state = rig.service.tick()

    assert state.pack_count == 2


def test_a_drop_without_an_open_carton_has_no_carton_message(rig):
    rig.scale.disconnect()

    assert rig.service.tick().message is None


def test_the_devices_row_follows_the_bluetooth_link_state(tmp_path):
    rig = DeviceRig(tmp_path, options=SIMULATE_BOTH,
                    scale_choice=DeviceChoice("bluetooth", MAC))
    rig.service = rig.build_service()
    rig.scale.link_state = "not_found"
    rig.scale.last_error = "Host is down"

    entry = rig.service.tick().devices[0]

    assert entry == scale_status(DeviceChoice("bluetooth", MAC), None, "Host is down",
                                 link_state="not_found")
    assert entry["state"] == "not_found"


# --- pairing PIN ---------------------------------------------------------------------------------


class PinBluetooth:
    """Pairs by asking for a PIN, like a legacy scale; records what the agent was given."""

    def __init__(self, kind="pin"):
        self.kind = kind
        self.given = []

    def problem(self):
        return None

    def pair(self, address, ask_pin=None):
        pin = ask_pin(self.kind)
        self.given.append(pin)
        if pin is None:
            raise ValueError("Pairing cancelled")


@pytest.fixture
def pin_rig(tmp_path):
    rig = DeviceRig(tmp_path, options=SIMULATE_BOTH)
    rig.bluetooth = PinBluetooth()
    rig.service = rig.build_service()
    rig.service.pin_timeout_s = 5
    return rig


def start_pairing(rig):
    replies = []
    worker = threading.Thread(
        target=lambda: replies.append(
            rig.command(cmd="set_device", device="scale", kind="bluetooth", port=MAC)
        )
    )
    worker.start()
    deadline = time.monotonic() + 3
    while rig.service.tick().pairing is None and time.monotonic() < deadline:
        time.sleep(0.01)
    return worker, replies


def test_a_pin_request_is_shown_and_the_pin_goes_to_the_agent(pin_rig, caplog):
    caplog.set_level(logging.DEBUG)
    worker, replies = start_pairing(pin_rig)

    request = pin_rig.service.tick().pairing
    assert request["device"] == "scale"
    assert request["address"] == MAC
    assert request["kind"] == "pin"
    assert 0 < request["seconds_left"] <= 5

    answer = pin_rig.command(cmd="pairing_pin", pin="8642")
    worker.join(3)

    assert answer == {"ok": True, "cmd": "pairing_pin"}
    assert pin_rig.bluetooth.given == ["8642"]
    assert replies[0]["ok"] is True
    state = pin_rig.service.tick()
    assert state.pairing is None
    assert "8642" not in state.to_json()
    assert "8642" not in caplog.text
    assert "8642" not in json.dumps(pin_rig.saved())
    events = [tuple(row) for row in pin_rig.store._connection.execute("SELECT * FROM operator_events")]
    assert "8642" not in repr(events)


def test_cancelling_the_pin_cancels_the_pairing_and_changes_nothing(pin_rig):
    worker, replies = start_pairing(pin_rig)

    assert pin_rig.command(cmd="pairing_cancel")["ok"] is True
    worker.join(3)

    assert pin_rig.bluetooth.given == [None]
    assert replies[0] == {"ok": False, "cmd": "set_device", "device": "scale",
                          "error": "Pairing cancelled"}
    assert pin_rig.service.tick().pairing is None
    assert "scale_kind" not in pin_rig.saved()


def test_an_unanswered_pin_request_times_out(pin_rig):
    pin_rig.service.pin_timeout_s = 0.2
    worker, replies = start_pairing(pin_rig)
    worker.join(3)

    assert pin_rig.bluetooth.given == []
    assert replies[0]["ok"] is False
    assert replies[0]["error"] == "No PIN entered in time - pairing cancelled"
    assert pin_rig.service.tick().pairing is None


@pytest.mark.parametrize("pin", ["", "12a4", "1234567890123456789", None, 1234, " 1234"])
def test_a_malformed_pin_is_refused_and_the_request_stays(pin_rig, pin):
    worker, _replies = start_pairing(pin_rig)
    try:
        reply = pin_rig.command(cmd="pairing_pin", pin=pin)

        assert reply["ok"] is False
        assert "digits" in reply["error"]
        assert pin_rig.service.tick().pairing is not None
    finally:
        pin_rig.command(cmd="pairing_cancel")
        worker.join(3)


def test_a_passkey_must_be_at_most_six_digits(tmp_path):
    rig = DeviceRig(tmp_path, options=SIMULATE_BOTH)
    rig.bluetooth = PinBluetooth(kind="passkey")
    rig.service = rig.build_service()
    worker, replies = start_pairing(rig)

    assert rig.service.tick().pairing["kind"] == "passkey"
    assert rig.command(cmd="pairing_pin", pin="1234567")["ok"] is False
    assert rig.command(cmd="pairing_pin", pin="012345")["ok"] is True
    worker.join(3)

    assert rig.bluetooth.given == ["012345"]
    assert replies[0]["ok"] is True


def test_a_pin_without_a_request_is_refused(pin_rig):
    reply = pin_rig.command(cmd="pairing_pin", pin="0000")

    assert reply == {"ok": False, "cmd": "pairing_pin", "error": "No device is asking for a PIN"}


def test_a_pin_answer_never_echoes_the_pin(pin_rig):
    worker, _replies = start_pairing(pin_rig)
    reply = pin_rig.command(cmd="pairing_pin", pin="97531")
    worker.join(3)

    assert "97531" not in json.dumps(reply)


# --- the configured stability band reaches the counter -----------------------------------------


def test_the_configured_stability_band_reaches_the_counter(tmp_path):
    rig = Rig(tmp_path, scale_stable_band_g=4)
    rig.scale.set_weight(1000)
    rig.service.tick()

    assert rig.service._counter.stable_band_g == 4


def test_a_pack_that_drifts_during_the_hold_is_not_counted(rig):
    for grams in range(990, 1016, 2):  # 2 g per tick, 0.1 s apart: 20 g/s
        rig.scale.set_weight(grams)
        rig.clock.advance(0.1)
        state = rig.service.tick()

    assert state.pack_count == 0
