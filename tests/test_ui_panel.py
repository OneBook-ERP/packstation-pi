"""The actions live in a side panel; nothing sits in the footer."""

from PySide6.QtCore import QPoint, Qt
from test_ui import client, show, window  # noqa: F401  (fixtures)

ACTIONS = ("allow_button", "loose_button", "close_early_button", "void_button", "accept_box_button",
           "reprint_button", "skip_label_button", "connect_button")


def swipe(qtbot, widget, start_x, end_x, y=200):
    qtbot.mousePress(widget, Qt.MouseButton.LeftButton, pos=QPoint(start_x, y))
    qtbot.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=QPoint(end_x, y))


def test_actions_are_inside_the_closed_panel(window, client):
    show(client, verdict="accepted", pack_count=3)

    assert not window.side_panel.isVisible()
    for name in ACTIONS:
        button = getattr(window, name)
        assert window.side_panel.isAncestorOf(button), name
        assert not button.isVisible(), name


def test_swipe_right_to_left_opens_and_left_to_right_closes(window, client, qtbot):
    show(client, verdict="accepted", pack_count=3)

    swipe(qtbot, window.weight_label, 300, 100)
    assert window.side_panel.isVisible()
    assert window.void_button.isVisibleTo(window.side_panel)

    swipe(qtbot, window.side_panel, 100, 400)
    assert not window.side_panel.isVisible()


def test_a_tap_or_short_drag_does_not_open_the_panel(window, client, qtbot):
    show(client, verdict="accepted", pack_count=3)

    swipe(qtbot, window.weight_label, 200, 170)

    assert not window.side_panel.isVisible()


def test_edge_tab_opens_the_panel_and_back_closes_it(window, client):
    show(client, verdict="accepted", pack_count=3)

    window.panel_tab.click()
    assert window.side_panel.isVisible()

    window.side_panel.back_button.click()
    assert not window.side_panel.isVisible()


def test_choosing_an_action_closes_the_panel_and_asks_to_confirm(window, client):
    show(client, verdict="accepted", pack_count=3)
    window.panel_tab.click()

    window.void_button.click()

    assert not window.side_panel.isVisible()
    assert window.confirmation_overlay.isVisible()


def test_full_carton_prints_by_itself_once(window, client):
    show(client, verdict="carton_full", pack_count=10, carton_code="C1")
    show(client, verdict="carton_full", pack_count=10, carton_code="C1")

    assert client.commands == ["close_carton"]


def test_swipe_does_nothing_on_the_login_screen(window, client, qtbot):
    show(client, login_required=True, locked=True)

    swipe(qtbot, window.login_overlay, 300, 100)

    assert not window.side_panel.isVisible()
