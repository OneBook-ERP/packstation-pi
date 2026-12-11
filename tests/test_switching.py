"""Product switching at carton boundaries (Task 16)."""

import logging

import pytest
from rig import ITEM_CONFIG, FailingPrinter, Rig

# Box weigh off and the 1 s pack hold of the test items (the listed entries come out complete).
BOX_OFF = {"packing_weight_g": 0, "box_tolerance_g": 0, "pack_hold_s": 1, "box_hold_s": 3}
BEANS = {
    "item": "ITEM-2",
    "item_name": "Beans",
    "target_g": 500,
    "tolerance_g": 10,
    "packs_per_carton": 4,
    "items_per_pack": 24,
    **BOX_OFF,
}
PEANUTS_ENTRY = {**ITEM_CONFIG, "items_per_pack": 1, **BOX_OFF}
REFUSED_OPEN = {"ok": False, "error": "Finish the open carton first"}


@pytest.fixture
def rig(tmp_path):
    rig = Rig(tmp_path)
    rig.store.save_item_list([ITEM_CONFIG, BEANS])
    rig.service.tick()
    return rig


def select(rig, item):
    return rig.service.handle_command({"cmd": "select_item", "item": item})


def settings(carton):
    return (carton.item, carton.item_name, carton.target_g, carton.tolerance_g,
            carton.packs_per_carton, carton.items_per_pack)


def test_state_lists_the_items_and_the_active_one(rig):
    state = rig.service.tick()

    assert state.items == [PEANUTS_ENTRY, BEANS]
    assert state.active_item == "ITEM-1"
    assert state.item_switch_blocked is None
    assert state.item_notice is None


def test_a_station_with_one_item_lists_only_that_item(tmp_path):
    state = Rig(tmp_path).service.tick()

    assert state.items == [PEANUTS_ENTRY]
    assert state.active_item == "ITEM-1"


def test_switching_with_an_open_carton_is_refused(rig):
    rig.weigh_pack()

    assert select(rig, "ITEM-2") == REFUSED_OPEN
    state = rig.service.tick()
    assert state.active_item == "ITEM-1"
    assert state.target_g == 1000
    assert state.item_switch_blocked == "Finish the carton to switch"


def test_switching_with_an_unprinted_label_is_refused(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.store.save_item_list([ITEM_CONFIG, BEANS])
    rig.weigh_pack()
    carton = rig.service.close_partial()

    assert select(rig, "ITEM-2") == {"ok": False, "error": f"Print the label for {carton.code} first"}
    state = rig.service.tick()
    assert state.active_item == "ITEM-1"
    assert state.item_switch_blocked == "Print the label to switch"


def test_a_switch_sets_the_next_cartons_target_and_the_old_carton_keeps_its_own(rig):
    rig.weigh_packs(2)
    old = rig.service.close_partial()

    assert select(rig, "ITEM-2") == {"ok": True}
    state = rig.service.tick()
    assert (state.active_item, state.item_name) == ("ITEM-2", "Beans")
    assert (state.target_g, state.tolerance_g, state.packs_per_carton) == (500, 10, 4)
    assert rig.weigh_pack(1000).verdict == "too_heavy"
    assert rig.weigh_pack(500).verdict == "accepted"

    new = rig.store.current_open_carton()
    assert settings(new) == ("ITEM-2", "Beans", 500, 10, 4, 24)
    assert settings(rig.store.last_closed_carton()) == settings(old)
    assert settings(old) == ("ITEM-1", "Masala Peanuts", 1000, 20, 10, 1)
    for _ in range(3):
        rig.weigh_pack(500)
    rig.scale.set_weight(500)
    assert rig.service.tick().verdict == "carton_full"
    closed = rig.service.close_carton()
    assert (len(closed.packs), closed.qty) == (4, 96)


def test_the_chosen_item_survives_a_restart(rig):
    select(rig, "ITEM-2")

    rig.service = rig.build_service()
    state = rig.service.tick()

    assert (state.active_item, state.target_g) == ("ITEM-2", 500)
    assert rig.weigh_pack(500).verdict == "accepted"
    assert rig.store.current_open_carton().item == "ITEM-2"


def test_each_switch_is_recorded_and_logged_with_old_and_new_item(rig, caplog):
    caplog.set_level(logging.INFO, logger="packstation.service")
    select(rig, "ITEM-2")
    select(rig, "ITEM-1")

    switches = [switch[1:] for switch in rig.store.item_switches()]
    assert switches[-2:] == [("ITEM-1", "ITEM-2"), ("ITEM-2", "ITEM-1")]
    assert all(switch[0] for switch in rig.store.item_switches())
    assert "Active item changed from ITEM-1 to ITEM-2" in caplog.text


def test_selecting_an_item_that_is_not_listed_is_refused(rig):
    assert select(rig, "NOPE") == {"ok": False, "error": "Item NOPE is not set up for this station"}
    assert select(rig, None)["ok"] is False
    assert rig.service.tick().active_item == "ITEM-1"


def test_selecting_the_active_item_again_logs_nothing(rig):
    before = rig.store.item_switches()

    assert select(rig, "ITEM-1") == {"ok": True}
    assert rig.store.item_switches() == before


def test_a_pack_on_the_scale_during_a_switch_must_be_removed_first(rig):
    rig.scale.set_weight(500)
    rig.service.tick()
    select(rig, "ITEM-2")
    rig.service.tick()
    rig.clock.advance(1.1)

    assert rig.service.tick().pack_count == 0
    rig.scale.set_weight(0)
    rig.service.tick()
    assert rig.weigh_pack(500).verdict == "accepted"


def test_a_config_refresh_keeps_the_chosen_item_and_takes_its_new_settings(rig):
    select(rig, "ITEM-2")
    new_default = {**ITEM_CONFIG, "item": "ITEM-3", "item_name": "Cashews"}
    rig.store.save_item_config(new_default)
    rig.store.save_item_list([new_default, ITEM_CONFIG, {**BEANS, "target_g": 520}])

    state = rig.service.tick()

    assert (state.active_item, state.target_g, state.item_notice) == ("ITEM-2", 520, None)
    assert [entry["item"] for entry in state.items] == ["ITEM-3", "ITEM-1", "ITEM-2"]


def test_a_station_that_never_chose_keeps_its_item_when_the_erp_default_changes(rig):
    new_default = {**ITEM_CONFIG, "item": "ITEM-3", "item_name": "Cashews"}
    rig.store.save_item_config(new_default)
    rig.store.save_item_list([new_default, ITEM_CONFIG, BEANS])

    assert rig.service.tick().active_item == "ITEM-1"


def test_an_item_removed_while_its_carton_is_open_is_kept_until_the_carton_closes(rig):
    select(rig, "ITEM-2")
    rig.weigh_pack(500)
    rig.store.save_item_list([ITEM_CONFIG])

    state = rig.service.tick()
    assert (state.active_item, state.target_g, state.item_notice) == ("ITEM-2", 500, None)
    assert rig.weigh_pack(500).pack_count == 2
    closed = rig.service.close_partial()

    state = rig.service.tick()
    assert (state.active_item, state.target_g) == ("ITEM-1", 1000)
    assert state.item_notice == "Beans is no longer set up - now packing Masala Peanuts"
    assert settings(closed)[:3] == ("ITEM-2", "Beans", 500)
    assert [switch[1:] for switch in rig.store.item_switches()][-1] == ("ITEM-2", "ITEM-1")


def test_an_item_removed_while_idle_falls_back_to_the_default_with_a_notice(rig):
    select(rig, "ITEM-2")
    rig.store.save_item_list([ITEM_CONFIG])

    state = rig.service.tick()

    assert state.active_item == "ITEM-1"
    assert state.item_notice.startswith("Beans is no longer set up")


def test_an_item_removed_while_a_label_is_pending_is_kept_until_it_prints(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.store.save_item_list([ITEM_CONFIG, BEANS])
    select(rig, "ITEM-2")
    rig.weigh_pack(500)
    rig.service.close_partial()
    rig.store.save_item_list([ITEM_CONFIG])

    assert rig.service.tick().active_item == "ITEM-2"
    rig.printer.is_broken = False
    rig.service.reprint_last()
    assert rig.service.tick().active_item == "ITEM-1"


def test_the_fallback_notice_stays_through_the_first_carton_until_it_closes(rig):
    select(rig, "ITEM-2")
    rig.store.save_item_list([ITEM_CONFIG])
    rig.service.tick()

    rig.service = rig.build_service()
    assert rig.service.tick().item_notice is not None
    rig.weigh_pack(1000)
    assert rig.service.tick().item_notice is not None
    rig.service = rig.build_service()
    assert rig.service.tick().item_notice is not None  # kept across a restart
    rig.service.close_partial()
    assert rig.service.tick().item_notice is None


def test_the_fallback_notice_can_be_dismissed(rig):
    select(rig, "ITEM-2")
    rig.store.save_item_list([ITEM_CONFIG])
    assert rig.service.tick().item_notice is not None
    rig.weigh_pack(1000)

    assert rig.service.handle_command({"cmd": "dismiss_notice"})["ok"] is True

    assert rig.service.tick().item_notice is None
    assert rig.store.get_item_notice() is None


def test_selecting_an_item_clears_the_fallback_notice(rig):
    select(rig, "ITEM-2")
    rig.store.save_item_list([ITEM_CONFIG, {**BEANS, "item": "ITEM-4"}])
    assert rig.service.tick().item_notice is not None

    select(rig, "ITEM-4")
    assert rig.service.tick().item_notice is None


def test_the_open_carton_shows_its_own_item_name(rig):
    select(rig, "ITEM-2")
    rig.weigh_pack(500)
    rig.store.save_item_list([ITEM_CONFIG, {**BEANS, "item_name": "Beans (renamed)"}])

    assert rig.service.tick().item_name == "Beans"
