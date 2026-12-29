"""After the hold, a tick says the pack is counted and stays until it is taken off."""

import pytest
from rig import Rig
from test_allow_weight import lift, place
from test_ui import client, show, window  # noqa: F401  (fixtures)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_a_counted_pack_is_to_be_removed_until_the_scale_is_clear(rig):
    state = place(rig, 1000)
    assert (state.pack_count, state.remove_pack) == (1, True)

    assert rig.service.tick().remove_pack  # still on the scale
    rig.scale.set_weight(600)  # being lifted
    assert rig.service.tick().remove_pack
    assert not lift(rig).remove_pack


def test_a_pack_still_being_held_is_not_to_be_removed(rig):
    assert not place(rig, 1000, hold_s=0.2).remove_pack


def test_the_tick_takes_the_place_of_the_weight_until_the_pack_is_off(window, client):
    show(client, verdict="in_range", weight_g=1000, pack_count=3, remove_pack=True)

    assert window.tick_mark.isVisible() and not window.weight_label.isVisible()
    assert window.status_label.text() == "Pack 3 counted - take it off the scale"
    assert not window.hold_bar.isVisible()

    show(client, verdict="empty", weight_g=0, pack_count=3)

    assert window.weight_label.isVisible() and not window.tick_mark.isVisible()


def test_the_tick_draws_itself_and_does_not_restart_on_the_next_reading(window, client, qtbot):
    show(client, verdict="accepted", weight_g=1000, pack_count=1, remove_pack=True)
    assert window.tick_mark.progress < 1

    qtbot.waitUntil(lambda: window.tick_mark.progress == 1, timeout=2000)
    show(client, verdict="in_range", weight_g=1000, pack_count=1, remove_pack=True)

    assert window.tick_mark.progress == 1
