"""Login screen, operator chip, supervisor confirmation and badge capture on the operator app."""

from dataclasses import replace

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget
from test_ui import BASE_STATE, FakeClient, assert_fits, assert_text_fits

from packstation.ui import theme
from packstation.ui.app import OperatorWindow

TILES = [
    {"id": "OP-ASHA", "name": "Asha Kumar", "supervisor": False},
    {"id": "OP-MEERA", "name": "Meera Iyer", "supervisor": True},
    {"id": "OP-RAVI", "name": "Ravi Shankar", "supervisor": False},
]
LOCKED = replace(BASE_STATE, login_required=True, locked=True, operators=TILES,
                 message="Log in to start packing - packs are not counted")
ASHA = {"id": "OP-ASHA", "name": "Asha Kumar", "role": "Operator"}
MEERA = {"id": "OP-MEERA", "name": "Meera Iyer", "role": "Supervisor"}
LOGGED_IN = replace(LOCKED, locked=False, operator=ASHA, message=None)
ITEMS = [
    {"item": "ITEM-1", "item_name": "Basmati 4.5 kg", "target_g": 4500.0, "tolerance_g": 100.0,
     "packs_per_carton": 10, "items_per_pack": 1},
    {"item": "ITEM-2", "item_name": "Cashews 1 kg", "target_g": 1000.0, "tolerance_g": 20.0,
     "packs_per_carton": 12, "items_per_pack": 1},
]
LONG_TILES = [
    {"id": f"OP-{index}", "name": f"Venkatanarasimha Rajuvaripeta Subramaniam {index}",
     "supervisor": index % 4 == 0}
    for index in range(14)
]
# Clearly fake test values.
TEST_PIN = "1357"
TEST_BADGE = "TEST-BADGE-ASHA"


class Clock:
    def __init__(self):
        self.now = 50.0

    def __call__(self):
        return self.now


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def clock():
    return Clock()


def make_window(qtbot, client, clock, size=(800, 480)):
    window = OperatorWindow(client, clock=clock)
    qtbot.addWidget(window)
    window.resize(*size)
    window.show()
    return window


@pytest.fixture
def window(qtbot, client, clock):
    return make_window(qtbot, client, clock)


def show(client, state=LOCKED, **changes):
    client.state_received.emit(replace(state, **changes))


def tile(panel, operator_id):
    return next(button for button in panel.tiles.buttons if button.operator_id == operator_id)


def type_pin(panel, pin):
    for digit in pin:
        panel.pad.digit_buttons[int(digit)].click()


def test_without_login_there_is_no_login_screen_and_no_operator_chip(window, client):
    show(client, BASE_STATE)
    assert not window.login_overlay.isVisible()
    assert not window.operator_button.isVisible()


def test_a_locked_station_shows_the_login_screen_with_a_tile_per_operator(window, client):
    show(client)
    assert window.login_overlay.isVisible()
    panel = window.login_overlay.panel
    assert [button.name_text for button in panel.tiles.buttons] == [
        "Asha Kumar", "Meera Iyer", "Ravi Shankar"]
    assert panel.pad.ok_button.isEnabled() is False


def test_tap_a_name_and_type_the_pin_to_log_in(window, client):
    show(client)
    panel = window.login_overlay.panel
    tile(panel, "OP-ASHA").click()
    assert panel.selected_name() == "Asha Kumar"
    type_pin(panel, "135")
    assert panel.pad.filled == 3
    assert not panel.pad.ok_button.isEnabled()
    panel.pad.digit_buttons[7].click()
    assert panel.pad.ok_button.isEnabled()
    panel.pad.ok_button.click()
    assert client.payloads[-1] == {"cmd": "login", "operator_id": "OP-ASHA", "pin": TEST_PIN}
    assert panel.pad.filled == 0


def test_the_keypad_takes_at_most_six_digits_and_deletes(window, client):
    show(client)
    panel = window.login_overlay.panel
    tile(panel, "OP-ASHA").click()
    type_pin(panel, "12345678")
    assert panel.pad.filled == 6
    panel.pad.delete_button.click()
    assert panel.pad.filled == 5


def test_the_keypad_waits_for_a_name(window, client):
    show(client)
    panel = window.login_overlay.panel
    assert not panel.pad.digit_buttons[1].isEnabled()
    assert "Tap your name" in panel.status_text()


def test_a_wrong_pin_shakes_and_says_how_many_tries_are_left(window, client):
    show(client)
    panel = window.login_overlay.panel
    tile(panel, "OP-ASHA").click()
    type_pin(panel, "0000")
    panel.pad.ok_button.click()
    client.reply_received.emit({"ok": False, "cmd": "login", "error": "Wrong PIN - 4 tries left",
                                "attempts_left": 4})
    assert panel.status_text() == "Wrong PIN - 4 tries left"
    assert panel.pad.shakes == 1
    assert panel.pad.filled == 0


def test_no_shake_with_reduce_motion(window, client):
    show(client, reduce_motion=True)
    panel = window.login_overlay.panel
    tile(panel, "OP-ASHA").click()
    client.reply_received.emit({"ok": False, "cmd": "login", "error": "Wrong PIN - 4 tries left"})
    assert panel.pad.shakes == 0
    assert panel.status_text() == "Wrong PIN - 4 tries left"


def test_a_locked_out_operator_sees_the_countdown_and_cannot_type(window, client):
    show(client, lockouts={"OP-ASHA": 42})
    panel = window.login_overlay.panel
    tile(panel, "OP-ASHA").click()
    assert panel.status_text() == "Too many wrong PINs - try again in 42 s"
    assert not panel.pad.digit_buttons[1].isEnabled()
    show(client, lockouts={"OP-ASHA": 41})
    assert panel.status_text() == "Too many wrong PINs - try again in 41 s"
    show(client, lockouts={})
    assert panel.pad.digit_buttons[1].isEnabled()
    assert panel.status_text() == "Enter your PIN"


def test_no_operators_loaded_says_so_and_offers_a_refresh(window, client):
    show(client, operators=[], login_message="No operators loaded - connect to ERP once")
    overlay = window.login_overlay
    assert "No operators loaded - connect to ERP once" in overlay.info_text()
    assert overlay.refresh_button.isVisible()
    overlay.refresh_button.click()
    assert client.commands[-1] == "refresh_config"


def test_the_login_screen_shows_the_weight_and_that_packs_are_not_counted(window, client):
    show(client, weight_g=1234)
    assert "1.234 kg" in window.login_overlay.info_text()
    assert "not counted" in window.login_overlay.info_text()


def test_the_login_screen_names_the_open_carton_and_its_packer(window, client):
    show(client, pack_count=3, carton_code="S01-ABC", carton_operator={"id": "OP-ASHA", "name": "Asha Kumar"})
    assert "S01-ABC" in window.login_overlay.info_text()
    assert "Asha Kumar" in window.login_overlay.info_text()


def test_locked_screen_names_the_carton_waiting_for_its_box(window, client):
    box = {"expected_g": 10350, "tolerance_g": 50, "net_g": 10000, "packing_g": 350,
           "steady_g": None, "waiting_since": "10:15", "is_partial": False}
    show(client, pack_count=10, carton_code="S01-ABC", box=box,
         carton_operator={"id": "OP-ASHA", "name": "Asha Kumar"})
    text = window.login_overlay.info_text()
    assert text.startswith("Carton S01-ABC is waiting for its box weight")
    assert " open:" not in text


def test_logging_in_hides_the_login_screen_and_shows_the_operator_chip(window, client):
    show(client)
    show(client, LOGGED_IN)
    assert not window.login_overlay.isVisible()
    assert window.operator_button.isVisible()
    assert window.operator_button.name_text == "Asha Kumar"
    assert window.operator_button.hint_text == "Log out"
    window.operator_button.click()
    assert "logout" not in client.commands  # one stray tap never logs out
    assert window.operator_button.hint_text == "Tap again to log out"
    window.operator_button.click()
    assert client.commands[-1] == "logout"


def test_a_second_tap_after_three_seconds_asks_again(window, client, clock):
    show(client, LOGGED_IN)
    window.operator_button.click()
    clock.now += 3.5
    window.operator_button.click()
    assert "logout" not in client.commands
    assert window.operator_button.hint_text == "Tap again to log out"
    clock.now += 1
    window.operator_button.click()
    assert client.commands[-1] == "logout"


def test_the_logout_question_goes_away_on_its_own(window, client, qtbot):
    show(client, LOGGED_IN)
    window.operator_button.click()
    qtbot.waitUntil(lambda: window.operator_button.hint_text == "Log out", timeout=4000)


def test_the_operator_chip_waits_while_the_station_is_not_responding(window, client):
    show(client, LOGGED_IN)
    assert window.operator_button.isEnabled()
    window._on_state_overdue()
    assert not window.operator_button.isEnabled()
    show(client, LOGGED_IN)  # a fresh state
    assert window.operator_button.isEnabled()
    window.operator_button.click()
    window.operator_button.click()
    assert client.commands[-1] == "logout"


def test_a_supervisor_chip_says_so(window, client):
    show(client, LOGGED_IN, operator=MEERA)
    assert window.operator_button.hint_text == "Supervisor - Log out"


def test_locking_closes_dialogs_and_clears_a_half_typed_pin(window, client):
    show(client, LOGGED_IN, items=ITEMS, active_item="ITEM-1")
    window._ask("void")
    show(client, LOGGED_IN, items=ITEMS, active_item="ITEM-1", pack_count=2, verdict="empty")
    show(client)
    assert window.login_overlay.isVisible()
    assert not window.confirmation_overlay.isVisible()
    assert not window.devices_overlay.isVisible()
    panel = window.login_overlay.panel
    tile(panel, "OP-ASHA").click()
    type_pin(panel, "13")
    show(client, LOGGED_IN)
    show(client)
    assert panel.pad.filled == 0
    assert panel.selected_name() == ""


def test_the_devices_dialog_waits_for_a_supervisor_login(window, client):
    missing = [{"device": "scale", "kind": "serial", "port": None, "state": "not_found",
                "reason": "No port"},
               {"device": "printer", "kind": "simulated", "port": None, "state": "simulated",
                "reason": None}]
    show(client, devices=missing)
    assert not window.devices_overlay.isVisible()
    show(client, LOGGED_IN, devices=missing)
    assert not window.devices_overlay.isVisible(), "an operator never gets the devices"
    show(client, LOGGED_IN, operator=MEERA, devices=missing)
    assert window.devices_overlay.isVisible()


def test_the_login_screen_is_opaque(window, client, qtbot):
    show(client, verdict="in_range", weight_g=4520, pack_count=3)
    qtbot.wait(20)
    image = window.grab().toImage()
    band = [image.pixelColor(x, 2).name() for x in range(0, window.width(), 7)]
    assert set(band) == {QColor(theme.OVERLAY).name()}


# --- supervisor confirmation -------------------------------------------------------------------


def switch_item(window, client, state=LOGGED_IN):
    show(client, state, items=ITEMS, active_item="ITEM-1")
    window.item_button.click()
    window._choose_item("ITEM-2")
    window.confirm_button.click()


def void_carton(window, client, state=LOGGED_IN):
    """An operator voids the open carton: the confirmation, then the supervisor prompt."""
    show(client, state, pack_count=4)
    window.void_button.click()
    window.confirm_button.click()


def test_item_picker_works_for_an_operator_without_a_supervisor(window, client):
    switch_item(window, client)
    assert not window.supervisor_overlay.isVisible()
    assert client.payloads[-1] == {"cmd": "select_item", "item": "ITEM-2"}


def test_an_operator_voiding_needs_a_supervisor_pin(window, client):
    void_carton(window, client)
    overlay = window.supervisor_overlay
    assert overlay.isVisible()
    assert [button.operator_id for button in overlay.panel.tiles.buttons] == ["OP-MEERA"]
    assert "void" not in client.commands
    tile(overlay.panel, "OP-MEERA").click()
    type_pin(overlay.panel, "975310")
    overlay.panel.pad.ok_button.click()
    assert client.payloads[-1] == {"cmd": "void", "reason": "Voided at the station",
                                   "supervisor_id": "OP-MEERA", "supervisor_pin": "975310"}
    assert not overlay.isVisible()


def test_a_logged_in_supervisor_switches_without_a_second_pin(window, client):
    switch_item(window, client, replace(LOGGED_IN, operator=MEERA))
    assert not window.supervisor_overlay.isVisible()
    assert client.payloads[-1] == {"cmd": "select_item", "item": "ITEM-2"}


def test_without_login_an_item_switch_needs_no_supervisor(window, client):
    switch_item(window, client, BASE_STATE)
    assert client.payloads[-1] == {"cmd": "select_item", "item": "ITEM-2"}


def test_skip_label_asks_twice_then_for_a_supervisor(window, client):
    show(client, LOGGED_IN, is_carton_closed=True, is_label_unprinted=True, carton_code="S01-X",
         printer_error="Label not printed for S01-X")
    window.skip_label_button.click()
    window.confirm_button.click()
    window.confirm_button.click()
    overlay = window.supervisor_overlay
    assert overlay.isVisible()
    tile(overlay.panel, "OP-MEERA").click()
    type_pin(overlay.panel, "975310")
    overlay.panel.pad.ok_button.click()
    payload = client.payloads[-1]
    assert payload["cmd"] == "skip_label"
    assert (payload["supervisor_id"], payload["supervisor_pin"]) == ("OP-MEERA", "975310")
    assert payload["reason"]


def test_no_supervisor_at_this_station_says_whom_to_ask(window, client):
    no_supervisor = [entry for entry in TILES if not entry["supervisor"]]
    void_carton(window, client, replace(LOGGED_IN, operators=no_supervisor))
    overlay = window.supervisor_overlay
    assert overlay.isVisible()
    assert overlay.panel.tiles.buttons == []
    assert overlay.panel.status_text() == (
        "No supervisor is available at this station - ask the line manager")


def test_the_login_screen_still_asks_to_tap_a_name(window, client):
    show(client)
    assert window.login_overlay.panel.status_text() == "Tap your name, or scan your badge"


def test_cancel_closes_the_supervisor_confirmation_without_a_command(window, client):
    void_carton(window, client)
    window.supervisor_overlay.cancel_button.click()
    assert not window.supervisor_overlay.isVisible()
    assert "void" not in client.commands


def test_the_supervisor_confirmation_closes_when_the_action_is_gone(window, client):
    void_carton(window, client)
    show(client, LOGGED_IN, pack_count=0, is_carton_closed=True, carton_code="S01-X")
    assert not window.supervisor_overlay.isVisible()


# --- badge scanner and activity -----------------------------------------------------------------


def scan(window, clock, code, step=0.01):
    for character in code:
        QTest.keyClick(window, character)
        clock.now += step
    QTest.keyClick(window, Qt.Key.Key_Return)


def test_a_badge_scan_logs_in(window, client, clock):
    show(client)
    scan(window, clock, TEST_BADGE)
    assert client.payloads[-1] == {"cmd": "login_badge", "code": TEST_BADGE}


def test_a_refused_badge_says_why_on_the_login_screen(window, client, qtbot):
    show(client)
    panel = window.login_overlay.panel
    paused = "Too many unknown badges - badge login paused for 60 s, use your PIN"
    client.reply_received.emit({"ok": False, "cmd": "login_badge", "error": paused,
                                "badge_locked_s": 60})
    assert panel.status_text() == paused
    show(client)  # the next state push keeps it
    assert panel.status_text() == paused
    panel.badge_notice_timer.timeout.emit()
    assert panel.status_text() == "Tap your name, or scan your badge"


def test_slow_typing_is_not_a_badge_and_enter_never_presses_a_button(window, client, clock):
    show(client, LOGGED_IN, verdict="accepted", pack_count=3)
    window.panel_tab.click()
    window.void_button.setFocus()
    scan(window, clock, "1357", step=0.5)
    assert client.commands == []


def test_a_supervisor_badge_confirms_the_pending_action(window, client, clock):
    void_carton(window, client)
    scan(window, clock, "TEST-BADGE-MEERA")
    assert client.payloads[-1] == {"cmd": "void", "reason": "Voided at the station",
                                   "supervisor_badge": "TEST-BADGE-MEERA"}


def press(window):
    event = QMouseEvent(QEvent.Type.MouseButtonPress, QPoint(5, 5).toPointF(),
                        window.mapToGlobal(QPoint(5, 5)).toPointF(), Qt.MouseButton.LeftButton,
                        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(window, event)


def test_touches_tell_the_station_about_activity_at_most_every_twenty_seconds(window, client, clock):
    show(client, LOGGED_IN)
    press(window)
    assert client.commands.count("activity") == 1
    clock.now += 10
    press(window)
    assert client.commands.count("activity") == 1
    clock.now += 11
    press(window)
    assert client.commands.count("activity") == 2


def test_no_activity_is_sent_without_a_login(window, client, clock):
    show(client)
    press(window)
    show(client, BASE_STATE)
    clock.now += 30
    press(window)
    assert "activity" not in client.commands


# --- fit ---------------------------------------------------------------------------------------


@pytest.fixture
def wide_fonts(monkeypatch):
    monkeypatch.setattr(theme, "FONT_SCALE", 1.3)


FIT_CASES = {
    "tiles": {"operators": LONG_TILES},
    "lockout": {"operators": LONG_TILES, "lockouts": {"OP-1": 59}},
    "no-operators": {"operators": [], "login_message": "No operators loaded - connect to ERP once"},
    "carton-open": {"operators": LONG_TILES, "pack_count": 7, "weight_g": 123456,
                    "carton_code": "STATION01-261208-0000123",
                    "carton_operator": {"id": "OP-1", "name": LONG_TILES[1]["name"]}},
}


def assert_overlay_fits(window, overlay, qtbot):
    """Everything of the overlay is on screen; name tiles scroll inside the tile viewport."""
    window.layout().activate()
    qtbot.wait(20)
    bounds = window.rect()
    assert overlay.geometry() == bounds
    tiles = overlay.panel.tiles
    scrolled = tiles.widget()
    for widget in overlay.findChildren(QWidget):
        if not widget.isVisible() or widget is scrolled or scrolled.isAncestorOf(widget):
            continue
        rect = widget.rect()
        assert bounds.contains(widget.mapTo(window, rect.topLeft())), widget
        assert bounds.contains(widget.mapTo(window, rect.bottomRight())), widget
    for label in overlay.findChildren(QLabel):
        if label.isVisible() and label.text() and label.wordWrap():
            assert label.heightForWidth(label.width()) <= label.height(), label.text()
    if tiles.buttons and tiles.isVisible():
        assert tiles.viewport().height() >= tiles.buttons[0].height()
        for button in tiles.buttons:
            assert_text_fits(window, qtbot, button)
            assert button.name_label.text(), button.operator_id


def assert_touch_targets(container):
    for button in container.findChildren(QPushButton):
        if button.isVisible():
            assert button.height() >= theme.TOUCH_HEIGHT, button.text()


@pytest.mark.parametrize("size", [(800, 480), (1024, 600)])
@pytest.mark.parametrize("name", FIT_CASES)
def test_the_login_screen_fits_with_wide_fonts(qtbot, client, clock, wide_fonts, size, name):
    window = make_window(qtbot, client, clock, size)
    show(client, **FIT_CASES[name])
    panel = window.login_overlay.panel
    if panel.tiles.buttons:
        panel.tiles.buttons[1].click()
    assert_overlay_fits(window, window.login_overlay, qtbot)
    assert_text_fits(window, qtbot, window.login_overlay)
    assert_touch_targets(window.login_overlay)


@pytest.mark.parametrize("size", [(800, 480), (1024, 600)])
def test_the_supervisor_confirmation_fits_with_wide_fonts(qtbot, client, clock, wide_fonts, size):
    window = make_window(qtbot, client, clock, size)
    void_carton(window, client, replace(LOGGED_IN, operators=LONG_TILES))
    window.supervisor_overlay.panel.tiles.buttons[0].click()
    assert window.supervisor_overlay.isVisible()
    assert_overlay_fits(window, window.supervisor_overlay, qtbot)
    assert_text_fits(window, qtbot, window.supervisor_overlay)
    assert_touch_targets(window.supervisor_overlay)


@pytest.mark.parametrize("size", [(800, 480), (1024, 600)])
def test_the_operator_chip_fits_the_top_bar(qtbot, client, clock, wide_fonts, size):
    window = make_window(qtbot, client, clock, size)
    show(client, LOGGED_IN, items=ITEMS, active_item="ITEM-1", sync_pending=12, is_online=False,
         operator={"id": "X", "name": LONG_TILES[0]["name"], "role": "Supervisor"})
    assert window.operator_button.isVisible()
    assert_fits(window, qtbot)
    assert_text_fits(window, qtbot, window.top_bar)


def test_refreshing_from_the_login_screen_shows_progress_and_a_failure(window, client):
    show(client, operators=[], login_message="No operators loaded - connect to ERP once")
    overlay = window.login_overlay
    overlay.refresh_button.click()
    show(client, operators=[], login_message="No operators loaded - connect to ERP once")
    assert overlay.refresh_button.text() == "Refreshing..."
    assert not overlay.refresh_button.isEnabled()
    client.reply_received.emit({"ok": True, "refreshed": False})
    show(client, operators=[], login_message="No operators loaded - connect to ERP once")
    assert overlay.refresh_button.text() == "Refresh from ERP"
    assert "Could not reach the ERP" in overlay.info_text()


@pytest.mark.parametrize("size", [(800, 480), (1024, 600)])
def test_the_no_supervisor_and_badge_pause_texts_fit_with_wide_fonts(qtbot, client, clock,
                                                                       wide_fonts, size):
    window = make_window(qtbot, client, clock, size)
    no_supervisor = [entry for entry in TILES if not entry["supervisor"]]
    void_carton(window, client, replace(LOGGED_IN, operators=no_supervisor))
    qtbot.wait(20)
    assert window.supervisor_overlay.isVisible()
    assert_status_fits(window.supervisor_overlay.panel)
    show(client)
    client.reply_received.emit({"ok": False, "cmd": "login_badge", "badge_locked_s": 60,
                                "error": "Too many unknown badges - badge login paused for 60 s,"
                                         " use your PIN"})
    qtbot.wait(20)
    assert_status_fits(window.login_overlay.panel)


def assert_status_fits(panel):
    label = panel.status_label
    assert label.isVisible()
    assert label.heightForWidth(label.width()) <= label.height(), label.text()


def test_login_overlay_shows_the_onebook_logo_and_survives_a_missing_file(window, client, qtbot, monkeypatch):
    from packstation.ui import login

    show(client)
    assert window.login_overlay.isVisible()
    logo = window.login_overlay.logo_label
    assert logo.isVisible()
    assert not logo.pixmap().isNull()
    assert logo.accessibleName() == "Onebook"
    assert_fits(window, qtbot)
    monkeypatch.setattr(login, "LOGO_PATH", login.LOGO_PATH.with_name("missing.png"))
    assert login.make_logo_label().isHidden()
