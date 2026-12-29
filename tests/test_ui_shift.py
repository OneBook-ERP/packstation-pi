"""Header icons, clock and box count; the Close shift screens."""

from datetime import datetime

from test_ui import client, show, window  # noqa: F401  (fixtures)

SHIFT = {"name": "Day", "boxes": 12, "packs": 120, "pieces": 120, "grams": 52800, "queued": 0,
         "open_packs": 0, "overdue": False}
CLOSED = {"name": "Day", "date": "2026-12-29", "boxes": 42, "packs": 420, "pieces": 420,
          "grams": 210400, "first_box": 1, "last_box": 42, "queued": 3, "open_packs": 6}
ASHA = {"login_required": True, "locked": False,
        "operator": {"id": "OP-ASHA", "name": "Asha Kumar", "role": "Operator"}}


def test_the_header_shows_the_time_and_the_shift_count(window, client):
    window.wall_clock = lambda: datetime(2026, 12, 29, 14, 35)
    show(client, shift=SHIFT)

    assert window.clock_label.text() == "2:35 PM"
    for hour, text in ((0, "12:05 AM"), (9, "9:05 AM"), (12, "12:05 PM"), (22, "10:05 PM")):
        window.wall_clock = lambda hour=hour: datetime(2026, 12, 29, hour, 5)
        show(client, shift=SHIFT)
        assert window.clock_label.text() == text
    assert window.shift_label.text() == "Day · 12 boxes"


def test_refresh_and_logout_are_icons(window, client):
    show(client, shift=SHIFT, **ASHA)

    assert window.refresh_button.width() <= 60
    assert window.operator_button.width() <= 90
    assert window.operator_button.name_text == "Asha Kumar"


def test_an_ended_shift_asks_to_be_closed(window, client):
    show(client, shift={**SHIFT, "overdue": True})

    assert window.shift_label.text() == "Close Day shift · 12 boxes"


def test_close_shift_is_confirmed_first(window, client):
    show(client, shift={**SHIFT, "queued": 2, "open_packs": 4})
    window.close_shift_button.click()
    overlay = window.shift_overlay

    assert overlay.isVisible() and overlay.title_text == "Close Day shift?"
    assert "12 boxes" in overlay.detail_text and "52.800 kg" in overlay.detail_text
    assert "2 labels waiting" in overlay.detail_text and "4 packs" in overlay.detail_text
    assert "close_shift" not in client.commands
    overlay.close_button.click()
    assert client.commands[-1] == "close_shift"


def test_back_leaves_the_shift_running(window, client):
    show(client, shift=SHIFT)
    window.close_shift_button.click()
    window.shift_overlay.back_button.click()

    assert not window.shift_overlay.isVisible()
    assert "close_shift" not in client.commands


def test_close_shift_is_off_with_no_boxes(window, client):
    show(client, shift={**SHIFT, "boxes": 0})

    assert not window.close_shift_button.isEnabled()


def test_the_summary_covers_the_login_screen_until_tapped(window, client):
    show(client, shift={**SHIFT, "name": "Night", "boxes": 0}, shift_closed=CLOSED,
         login_required=True, locked=True)
    overlay = window.shift_overlay
    overlay.finish_count()

    assert overlay.isVisible() and overlay.title_text == "Day shift closed"
    assert overlay.count_label.text() == "42 boxes"
    assert "210.400 kg" in overlay.detail_text and "001 to 042" in overlay.detail_text
    assert "3 labels waiting" in overlay.detail_text and "1 open box (6 packs)" in overlay.detail_text
    assert overlay.done_button.text() == "Log in"
    assert not overlay.close_button.isVisible()
    overlay.done_button.click()
    assert client.commands[-1] == "dismiss_shift"

    show(client, shift=SHIFT, login_required=True, locked=True)
    assert not overlay.isVisible() and window.login_overlay.isVisible()


def test_the_drawer_fits_with_every_box_weigh_action(window, client):
    show(client, shift=SHIFT)
    window.side_panel.open()
    buttons = (window.accept_box_button, window.loose_button, window.close_shift_button,
               window.close_early_button, window.void_button, window.connect_button)
    for button in buttons:
        button.show()
    window.side_panel.layout().activate()

    lowest = max(button.mapTo(window, button.rect().bottomLeft()).y() for button in buttons)
    back = window.side_panel.back_button
    assert lowest < back.mapTo(window, back.rect().topLeft()).y()
    assert back.mapTo(window, back.rect().bottomLeft()).y() < 480


def test_close_early_and_loose_count_are_hidden_for_now(window, client):
    show(client, shift={**SHIFT, "open_packs": 3}, pack_count=3, carton_code="PS-1-A")
    window.side_panel.open()

    assert not window.close_early_button.isVisible()
    assert not window.loose_button.isVisible()
    assert window.void_button.isVisible() and window.close_shift_button.isVisible()

    window.side_panel.hide()
    window.close_shift_button.click()
    assert not window.shift_overlay.loose_button.isVisible()
    assert "Loose" not in window.shift_overlay.detail_text
