"""The weight is read from across the table: it takes all the room the screen leaves."""

import pytest
from PySide6.QtGui import QFontMetrics
from test_ui import client, show, window  # noqa: F401  (fixtures)


def drawn(label):
    return label.drawn_size()


@pytest.mark.parametrize("grams", [48, 4520, 48000, -120])
def test_weight_fills_the_small_screen_without_clipping(window, client, grams):
    show(client, verdict="too_light", weight_g=grams, delta_g=10)

    width, height = drawn(window.weight_label)
    room = window.weight_label.contentsRect()

    assert width <= room.width() and height <= room.height()
    assert width >= 0.9 * room.width() or height >= 0.9 * room.height()
    assert height >= 140


def test_weight_shrinks_back_for_a_longer_reading(window, client):
    show(client, weight_g=48, verdict="too_light", delta_g=10)
    short = window.weight_label.font().pointSizeF()
    show(client, weight_g=148000, verdict="too_heavy", delta_g=-10)

    assert window.weight_label.font().pointSizeF() < short
    assert window.weight_label.text() == "148.000 kg"
