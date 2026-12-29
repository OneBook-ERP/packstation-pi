"""Once the last pack is off, a box packing picture loops until the box is on the scale."""

from test_ui import client, show, window  # noqa: F401  (fixtures)

BOX = {"expected_g": 5100, "tolerance_g": 100, "net_g": 4400, "packing_g": 700, "steady_g": None,
       "waiting_since": None, "is_partial": False}


def box_step(client, verdict, weight_g=0, **changes):
    show(client, verdict=verdict, weight_g=weight_g, pack_count=10, box=BOX, **changes)


def test_the_animation_waits_for_the_box(window, client):
    box_step(client, "box_empty")

    assert window.box_packing.isVisible() and window.box_packing.is_running
    assert not window.weight_label.isVisible() and not window.tick_mark.isVisible()
    assert window.status_label.text() == "Put the closed box on the scale"


def test_the_weight_is_back_as_soon_as_the_box_is_on(window, client):
    box_step(client, "box_empty")
    box_step(client, "box_in_range", weight_g=5100)

    assert window.weight_label.isVisible()
    assert not window.box_packing.isVisible() and not window.box_packing.is_running


def test_the_last_pack_still_gets_the_tick_first(window, client):
    box_step(client, "box_clear", weight_g=440)

    assert window.tick_mark.isVisible() and not window.box_packing.isVisible()


def test_with_reduced_motion_the_picture_stands_still(window, client):
    box_step(client, "box_empty", reduce_motion=True)

    assert window.box_packing.isVisible() and not window.box_packing.is_running


def test_it_loops_and_draws_every_part_of_the_cycle(window, client, qtbot):
    box_step(client, "box_empty")
    assert window.box_packing.loop_count == -1

    for progress in (0.0, 0.3, 0.6, 0.9, 1.0):
        window.box_packing.progress = progress
        assert not window.box_packing.grab().isNull()
