"""The service with operator login: counting, attribution, idle lock, handover, supervisor actions."""

import json

import pytest
from operator_fixtures import (
    ASHA,
    ASHA_BADGE,
    ASHA_PIN,
    MEERA,
    MEERA_BADGE,
    MEERA_PIN,
    RAVI,
    RAVI_PIN,
    TEAM,
    erp_reply,
    seed_team,
)
from rig import ITEM_CONFIG, FailingPrinter, Rig

from packstation.config import StationConfig
from packstation.service import LOG_IN_FIRST, LOGIN_MESSAGE, NO_OPERATORS_MESSAGE
from packstation.store import CartonStore
from packstation.sync import carton_payload

SECOND_ITEM = {**ITEM_CONFIG, "item": "ITEM-2", "item_name": "Cashews"}


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path, login=True)


def command(rig, name, **fields):
    return rig.service.handle_command({"cmd": name, **fields})


def log_in(rig, operator_id="OP-ASHA", pin=ASHA_PIN):
    reply = command(rig, "login", operator_id=operator_id, pin=pin)
    assert reply["ok"], reply
    return rig.service.tick()


def test_nobody_logged_in_shows_the_weight_but_counts_no_pack(rig):
    state = rig.weigh_pack()
    assert state.login_required and state.locked
    assert state.operator is None
    assert state.pack_count == 0
    assert rig.store.current_open_carton() is None
    rig.scale.set_weight(1000)
    state = rig.service.tick()
    assert state.weight_g == 1000
    assert state.verdict == "empty"
    assert state.message == LOGIN_MESSAGE


def test_the_login_screen_gets_names_but_never_a_hash(rig):
    state = rig.service.tick()
    assert state.operators == [
        {"id": "OP-ASHA", "name": "Asha Kumar", "supervisor": False},
        {"id": "OP-MEERA", "name": "Meera Iyer", "supervisor": True},
        {"id": "OP-RAVI", "name": "Ravi Shankar", "supervisor": False},
    ]
    text = state.to_json()
    for operator in TEAM:
        for secret in (operator.pin_hash, operator.pin_salt, operator.badge_hash):
            if secret:
                assert secret not in text


def test_a_fresh_station_says_to_connect_to_the_erp_once(tmp_path):
    rig = Rig(tmp_path, login=False, with_config=True)
    rig.config = StationConfig("PS-1", "http://erp", "key", "secret", tmp_path / "station.db",
                               login_required=True)
    rig.service = rig.build_service()
    state = rig.service.tick()
    assert state.locked
    assert state.operators == []
    assert state.login_message == NO_OPERATORS_MESSAGE == "No operators loaded - connect to ERP once"


def test_logging_in_starts_counting_and_records_the_operator(rig):
    state = log_in(rig)
    assert state.operator == {"id": "OP-ASHA", "name": "Asha Kumar", "role": "Operator"}
    assert not state.locked
    assert state.message is None
    rig.weigh_packs(2)
    carton = rig.store.current_open_carton()
    assert (carton.operator_id, carton.operator_name) == ("OP-ASHA", "Asha Kumar")
    assert command(rig, "close_partial", supervisor_id="OP-MEERA", supervisor_pin=MEERA_PIN)["ok"]
    closed = rig.store.last_closed_carton()
    assert closed.closed_by_id == "OP-ASHA"
    payload = carton_payload(closed, rig.config)
    assert (payload["operator_id"], payload["closed_by_id"]) == ("OP-ASHA", "OP-ASHA")


def test_a_pack_already_on_the_scale_at_login_must_be_lifted_first(rig):
    rig.scale.set_weight(1000)
    rig.service.tick()
    log_in(rig)
    rig.clock.advance(2)
    rig.service.tick()
    assert rig.service.tick().pack_count == 0
    rig.scale.set_weight(0)
    rig.service.tick()
    assert rig.weigh_pack().pack_count == 1


def test_wrong_pin_reply_tells_the_tries_left_and_the_state_shows_a_lockout(rig):
    reply = command(rig, "login", operator_id="OP-ASHA", pin="0000")
    assert reply == {"ok": False, "cmd": "login", "error": "Wrong PIN - 4 tries left",
                     "attempts_left": 4}
    for _ in range(4):
        reply = command(rig, "login", operator_id="OP-ASHA", pin="0000")
    assert reply["locked_s"] == 60
    assert rig.service.tick().lockouts == {"OP-ASHA": 60}
    assert command(rig, "login", operator_id="OP-ASHA", pin=ASHA_PIN)["ok"] is False


def test_login_replies_name_the_command(rig):
    assert command(rig, "login", operator_id="OP-ASHA", pin=ASHA_PIN) == {"ok": True, "cmd": "login"}
    assert command(rig, "logout") == {"ok": True, "cmd": "logout"}
    assert command(rig, "login_badge", code=ASHA_BADGE) == {"ok": True, "cmd": "login_badge"}


def test_badge_login_and_badge_takeover(rig):
    assert command(rig, "login_badge", code=ASHA_BADGE)["ok"]
    assert rig.service.tick().operator["id"] == "OP-ASHA"
    assert command(rig, "login_badge", code=MEERA_BADGE)["ok"]
    assert rig.service.tick().operator["id"] == "OP-MEERA"
    assert command(rig, "login_badge", code="TEST-BADGE-NOBODY")["error"] == "Badge not recognised"


@pytest.mark.parametrize("name", ["close_carton", "close_partial", "void", "reprint", "skip_label",
                                  "select_item", "retry_failed", "test_device", "set_device"])
def test_carton_and_device_commands_need_a_login(rig, name):
    reply = command(rig, name)
    assert reply["ok"] is False
    assert reply["error"] == LOG_IN_FIRST


@pytest.mark.parametrize("name", ["devices", "refresh_config", "activity", "logout"])
def test_some_commands_work_on_the_login_screen(rig, name):
    assert command(rig, name)["ok"]


def test_logout_locks_and_keeps_the_open_carton(rig):
    log_in(rig)
    rig.weigh_packs(2)
    assert command(rig, "logout")["ok"]
    state = rig.service.tick()
    assert state.locked
    assert state.carton_operator == {"id": "OP-ASHA", "name": "Asha Kumar"}
    assert state.pack_count == 2
    assert rig.weigh_pack().pack_count == 2


def test_idle_lock_after_fifteen_minutes_without_packs_or_touches(rig):
    log_in(rig)
    rig.clock.advance(14 * 60)
    assert not rig.service.tick().locked
    assert command(rig, "activity")["ok"]
    rig.clock.advance(14 * 60)
    rig.weigh_pack()  # a pack counts as activity
    rig.clock.advance(14 * 60)
    assert not rig.service.tick().locked
    rig.clock.advance(61)
    assert rig.service.tick().locked
    assert ("auto_lock", "OP-ASHA") in [event[1:3] for event in rig.store.events()]


def test_the_idle_time_is_configurable(tmp_path):
    rig = Rig(tmp_path, login=True, auto_lock_minutes=1)
    log_in(rig)
    rig.clock.advance(61)
    assert rig.service.tick().locked


def test_idle_lock_keeps_the_open_carton_for_the_original_operator(rig):
    log_in(rig)
    rig.weigh_packs(3)
    rig.clock.advance(15 * 60)
    state = rig.service.tick()
    assert state.locked
    assert state.carton_operator == {"id": "OP-ASHA", "name": "Asha Kumar"}
    assert rig.store.current_open_carton().operator_id == "OP-ASHA"


def test_the_next_operator_takes_over_the_open_carton_and_the_handover_is_journalled(rig):
    log_in(rig)
    rig.weigh_packs(3)
    command(rig, "logout")
    log_in(rig, "OP-RAVI", RAVI_PIN)
    state = rig.weigh_pack()
    assert state.pack_count == 4
    assert state.carton_operator == {"id": "OP-ASHA", "name": "Asha Kumar"}
    command(rig, "close_partial", supervisor_badge=MEERA_BADGE)
    closed = rig.store.last_closed_carton()
    assert (closed.operator_id, closed.closed_by_id) == ("OP-ASHA", "OP-RAVI")
    handovers = [event for event in rig.store.events() if event[1] == "handover"]
    assert [(e[2], e[3], e[4]) for e in handovers] == [("OP-RAVI", closed.code, "from OP-ASHA")]


def test_the_same_operator_coming_back_is_no_handover(rig):
    log_in(rig)
    rig.weigh_pack()
    command(rig, "logout")
    log_in(rig)
    assert not [event for event in rig.store.events() if event[1] == "handover"]


def test_a_restart_locks_the_screen_but_the_carton_keeps_its_operator(rig):
    log_in(rig)
    rig.weigh_packs(2)
    rig.service = rig.build_service()
    state = rig.service.tick()
    assert state.locked
    assert state.pack_count == 2
    assert state.carton_operator["id"] == "OP-ASHA"


def test_an_operator_removed_by_a_config_pull_is_logged_out(rig):
    log_in(rig)
    seed_team(rig.store, [RAVI, MEERA])
    assert rig.service.tick().locked


def test_reprints_record_the_supervisor_who_confirmed(rig):
    log_in(rig)
    rig.weigh_packs(10)
    command(rig, "close_carton")
    command(rig, "logout")
    log_in(rig, "OP-RAVI", RAVI_PIN)
    assert command(rig, "reprint")["supervisor_needed"] is True
    assert command(rig, "reprint", supervisor_id="OP-MEERA", supervisor_pin=MEERA_PIN)["ok"]
    assert rig.store.reprint_log(rig.store.last_closed_carton().id) == [("OP-MEERA",)]
    command(rig, "logout")
    log_in(rig, "OP-MEERA", MEERA_PIN)
    assert command(rig, "reprint")["ok"]
    assert rig.store.reprint_log(rig.store.last_closed_carton().id)[-1] == ("OP-MEERA",)


def switchable(rig):
    rig.store.save_item_list([ITEM_CONFIG, SECOND_ITEM])
    rig.service.tick()


def test_an_operator_switches_items_between_cartons_without_a_supervisor(rig):
    switchable(rig)
    log_in(rig)
    reply = command(rig, "select_item", item="ITEM-2")
    assert reply["ok"], reply
    assert rig.service.tick().active_item == "ITEM-2"
    assert rig.store.item_switch_log()[-1][3] == "OP-ASHA"
    assert rig.service.tick().operator["id"] == "OP-ASHA"
    event = [e for e in rig.store.events() if e[1] == "item_switch"][-1]
    assert (event[2], event[4]) == ("OP-ASHA", "ITEM-1 -> ITEM-2")
    rig.weigh_pack()
    assert command(rig, "select_item", item="ITEM-1")["error"] == "Finish the open carton first"


def test_a_supervisor_badge_confirms_too(rig):
    log_in(rig)
    rig.weigh_packs(2)
    reply = command(rig, "close_partial", supervisor_badge=MEERA_BADGE)
    assert reply["ok"], reply


def test_a_logged_in_supervisor_switches_without_a_second_pin(rig):
    switchable(rig)
    log_in(rig, "OP-MEERA", MEERA_PIN)
    assert command(rig, "select_item", item="ITEM-2")["ok"]
    assert rig.store.item_switch_log()[-1][3] == "OP-MEERA"


def test_a_wrong_supervisor_pin_counts_towards_the_supervisor_lockout(rig):
    log_in(rig)
    rig.weigh_pack()
    for _ in range(5):
        command(rig, "void", supervisor_id="OP-MEERA", supervisor_pin="0000")
    assert rig.service.tick().lockouts == {"OP-MEERA": 60}


def unprinted_carton(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter(), login=True)
    log_in(rig)
    rig.weigh_packs(10)
    command(rig, "close_carton")
    assert rig.service.tick().is_label_unprinted
    return rig


def test_skip_label_needs_a_supervisor_and_records_who(tmp_path):
    rig = unprinted_carton(tmp_path)
    reply = command(rig, "skip_label", reason="by hand")
    assert reply["supervisor_needed"] is True
    reply = command(rig, "skip_label", reason="by hand", supervisor_id="OP-MEERA",
                    supervisor_pin=MEERA_PIN)
    assert reply["ok"], reply
    carton = rig.store.last_closed_carton()
    assert carton.label_skipped_by == "OP-MEERA"
    event = [e for e in rig.store.events() if e[1] == "skip_label"][-1]
    assert (event[2], event[3]) == ("OP-MEERA", carton.code)


def test_without_login_everything_works_as_before(tmp_path):
    rig = Rig(tmp_path)
    state = rig.weigh_pack()
    assert not state.login_required and not state.locked
    assert state.pack_count == 1
    assert rig.store.current_open_carton().operator_id is None
    switchable(rig)
    assert command(rig, "void")["ok"]
    assert command(rig, "select_item", item="ITEM-2")["ok"]
    assert command(rig, "login", operator_id="OP-ASHA", pin=ASHA_PIN)["ok"] is False


def test_the_label_shows_the_operator_only_when_configured(tmp_path):
    for show, expected in ((False, False), (True, True)):
        (tmp_path / str(show)).mkdir()
        rig = Rig(tmp_path / str(show), login=True, label_show_operator=show)
        log_in(rig)
        rig.weigh_packs(10)
        command(rig, "close_carton")
        assert (b"ASHA KUMAR" in rig.printer.sent[-1].upper()) is expected


def test_the_operator_list_is_pulled_with_the_config(tmp_path):
    from test_sync import FakeErp

    from packstation.sync import SyncWorker

    erp = FakeErp()
    try:
        erp.operators_message = erp_reply()
        store = CartonStore(tmp_path / "s.db")
        worker = SyncWorker(store, StationConfig("S1", erp.url, "k", "s", tmp_path / "s.db"))
        assert worker.pull_config_now()
        assert store.get_operators() == TEAM
        pulls = [request for request in erp.requests if request[0].endswith("get_station_operators")]
        assert pulls and all(body == {} for _path, _auth, body in pulls)  # POST only: hashes inside
        erp.operators_status = 500
        assert worker.pull_config_now()  # the item config still counts as refreshed
        assert store.get_operators() == TEAM  # a failed operator pull keeps the cache
        erp.operators_status = 200
        erp.operators_message = erp_reply([MEERA])
        worker.pull_config_now()
        assert store.get_operators() == [MEERA]
    finally:
        erp.stop()


def test_journal_and_logs_never_hold_a_pin(rig, caplog):
    caplog.set_level("DEBUG")
    command(rig, "login", operator_id="OP-ASHA", pin="9999")
    log_in(rig)
    command(rig, "login_badge", code=MEERA_BADGE)
    text = caplog.text + json.dumps(rig.store.events())
    for secret in ("9999", ASHA_PIN, MEERA_BADGE):
        assert secret not in text
    assert ASHA.pin_hash not in text


def test_the_same_operator_scanning_their_badge_again_mid_carton_changes_nothing(rig):
    assert command(rig, "login_badge", code=ASHA_BADGE)["ok"]
    rig.weigh_packs(2)
    rig.scale.set_weight(1000)
    rig.service.tick()  # a pack is going on the scale
    assert command(rig, "login_badge", code=ASHA_BADGE) == {"ok": True, "cmd": "login_badge"}
    rig.clock.advance(1.1)
    assert rig.service.tick().pack_count == 3  # the pack still counts: no weight reset
    assert [event[1] for event in rig.store.events()].count("login") == 1


def test_a_station_error_while_locking_shows_the_login_screen(rig, monkeypatch):
    log_in(rig)
    rig.clock.advance(15 * 60)

    def broken_read():
        raise OSError("scale gone")

    monkeypatch.setattr(rig.scale, "read", broken_read)
    state = rig.service.tick()
    assert state.message == "Station error: OSError"
    assert state.locked
    assert state.operator is None
    assert [entry["id"] for entry in state.operators] == ["OP-ASHA", "OP-MEERA", "OP-RAVI"]


def test_a_badge_flood_pauses_badges_with_a_clear_reply_and_pins_still_work(rig):
    for index in range(10):
        reply = command(rig, "login_badge", code=f"TEST-BADGE-UNKNOWN-{index}")
    assert reply["ok"] is False
    assert reply["badge_locked_s"] == 60
    assert reply["error"] == "Too many unknown badges - badge login paused for 60 s, use your PIN"
    assert command(rig, "login_badge", code=ASHA_BADGE)["badge_locked_s"] == 60
    assert command(rig, "login", operator_id="OP-ASHA", pin=ASHA_PIN)["ok"]


def test_a_void_is_journalled_with_the_operator_the_carton_and_the_reason(tmp_path):
    rig = Rig(tmp_path, login=True)
    command(rig, "login", operator_id="OP-ASHA", pin=ASHA_PIN)
    rig.weigh_packs(3)
    code = rig.store.current_open_carton().code

    assert command(rig, "void", reason="Wrong item packed")["supervisor_needed"] is True
    assert command(rig, "void", reason="Wrong item packed", supervisor_id="OP-MEERA",
                   supervisor_pin=MEERA_PIN)["ok"]

    events = [event for event in rig.store.events() if event[1] == "void"]
    assert [(event[2], event[3]) for event in events] == [("OP-MEERA", code)]
    assert events[0][4] == "3 packs: Wrong item packed (for OP-ASHA)"


def test_a_void_without_login_or_reason_is_still_journalled(tmp_path):
    rig = Rig(tmp_path)
    rig.weigh_pack()
    code = rig.store.current_open_carton().code

    assert command(rig, "void")["ok"]

    events = [event for event in rig.store.events() if event[1] == "void"]
    assert [(event[2], event[3]) for event in events] == [(None, code)]
    assert "1 pack" in events[0][4] and "Voided at the station" in events[0][4]
