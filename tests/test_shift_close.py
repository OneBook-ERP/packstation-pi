"""Boxes are numbered within a shift; Close shift ends the count and the next one starts at 001."""

from datetime import datetime, timedelta

import pytest
from operator_fixtures import ASHA_PIN
from rig import FailingPrinter, Rig


class Wall:
    """Local wall clock that the test moves."""

    def __init__(self, hour, minute=0):
        self.now = datetime(2026, 12, 29, hour, minute).astimezone()

    def __call__(self):
        return self.now

    def at(self, hour, minute=0, days=0):
        self.now = datetime(2026, 12, 29, hour, minute).astimezone() + timedelta(days=days)


def build(tmp_path, wall, **values):
    rig = Rig(tmp_path, store_clock=wall, **values)
    rig.service = rig.build_service(wall_clock=wall)
    return rig


def box(rig):
    rig.weigh_packs(10)
    return rig.service.close_carton()


def command(rig, cmd, **fields):
    return rig.service.handle_command({"cmd": cmd, **fields})


def shift(rig):
    return rig.service.tick().shift


def test_boxes_are_numbered_from_one_in_a_shift(tmp_path):
    rig = build(tmp_path, Wall(10))

    assert [box(rig).box_no, box(rig).box_no] == [1, 2]
    assert (shift(rig)["name"], shift(rig)["boxes"], shift(rig)["packs"]) == ("Day", 2, 20)


def test_closing_the_shift_sums_it_and_the_next_one_starts_at_one(tmp_path):
    wall = Wall(10)
    rig = build(tmp_path, wall)
    box(rig)
    box(rig)
    rig.weigh_packs(3)
    wall.at(20, 0)

    assert command(rig, "close_shift") == {"ok": True}

    closed = rig.service.tick().shift_closed
    assert (closed["name"], closed["boxes"], closed["packs"], closed["grams"]) == ("Day", 2, 20, 20000)
    assert (closed["open_packs"], closed["first_box"], closed["last_box"]) == (3, 1, 2)
    assert (shift(rig)["name"], shift(rig)["boxes"]) == ("Night", 0)
    rig.weigh_packs(7)
    assert rig.service.close_carton().box_no == 1  # the half box counts where it is finished


def test_closing_early_still_moves_on_to_the_next_shift(tmp_path):
    rig = build(tmp_path, Wall(19, 40))
    box(rig)
    command(rig, "close_shift")

    assert shift(rig)["name"] == "Night"


def test_a_shift_with_no_boxes_cannot_be_closed(tmp_path):
    rig = build(tmp_path, Wall(10))

    assert command(rig, "close_shift") == {"ok": False, "error": "No boxes in this shift yet"}


def test_the_count_runs_on_until_someone_closes_and_the_screen_reminds(tmp_path):
    wall = Wall(19)
    rig = build(tmp_path, wall)
    box(rig)
    assert not shift(rig)["overdue"]
    wall.at(20, 30)

    assert shift(rig)["overdue"]
    assert box(rig).box_no == 2


def test_the_first_login_an_hour_late_closes_the_forgotten_shift(tmp_path):
    wall = Wall(19)
    rig = build(tmp_path, wall, login=True)
    assert command(rig, "login", operator_id="OP-ASHA", pin=ASHA_PIN)["ok"]
    box(rig)
    command(rig, "logout")
    wall.at(21, 30)

    assert command(rig, "login", operator_id="OP-ASHA", pin=ASHA_PIN)["ok"]

    assert (shift(rig)["name"], shift(rig)["boxes"]) == ("Night", 0)
    assert rig.store.unsynced_shifts()[0]["auto"]


def test_closing_logs_the_operator_out_and_logout_keeps_the_count(tmp_path):
    rig = build(tmp_path, Wall(10), login=True)
    command(rig, "login", operator_id="OP-ASHA", pin=ASHA_PIN)
    box(rig)
    command(rig, "logout")
    command(rig, "login", operator_id="OP-ASHA", pin=ASHA_PIN)
    assert shift(rig)["boxes"] == 1

    command(rig, "close_shift")

    state = rig.service.tick()
    assert state.locked and state.shift_closed["boxes"] == 1
    assert command(rig, "dismiss_shift") == {"ok": True}
    assert rig.service.tick().shift_closed is None


def test_waiting_labels_do_not_block_closing(tmp_path):
    rig = build(tmp_path, Wall(10), printer=FailingPrinter())
    box(rig)

    assert command(rig, "close_shift") == {"ok": True}
    assert rig.service.tick().shift_closed["queued"] == 1


def test_the_label_and_the_job_carry_the_box_number(tmp_path):
    rig = build(tmp_path, Wall(10))
    box(rig)

    assert b"BOX 001 - DAY" in rig.printer.sent[0]
    assert rig.service.tick().label_job["box_no"] == 1


def test_the_reprint_count_starts_again_after_a_close(tmp_path):
    wall = Wall(10)
    rig = build(tmp_path, wall)
    rig.store.save_limits({"reprint_limit_per_shift": 1, "shifts": []})
    box(rig)
    rig.service.reprint_last()
    assert rig.service.tick().reprints_left == 0
    wall.at(11)

    command(rig, "close_shift")

    assert rig.service.tick().reprints_left == 1


@pytest.mark.parametrize("hour, name", [(9, "Day"), (19, "Day"), (20, "Night"), (3, "Night")])
def test_the_two_floor_shifts_apply_when_the_erp_sends_none(tmp_path, hour, name):
    assert shift(build(tmp_path, Wall(hour)))["name"] == name


def test_the_small_label_on_site_shows_the_box_number_too(tmp_path):
    rig = build(tmp_path, Wall(10), label_width_mm=50, label_height_mm=25)
    box(rig)

    printed = rig.printer.sent[0]
    for text in (b"BOX 001", b"10 pcs", b"10 packs", b"10.000 kg"):
        assert text in printed


def test_the_erp_shift_names_are_used(tmp_path):
    rig = build(tmp_path, Wall(10))
    rig.store.save_limits({"shifts": [["9:00:00", "20:00:00"], ["20:00:00", "9:00:00"]],
                           "shift_names": ["Morning", "Evening"], "reprint_limit_per_shift": 0})

    assert shift(rig)["name"] == "Morning"
    assert box(rig).shift_name == "Morning"
