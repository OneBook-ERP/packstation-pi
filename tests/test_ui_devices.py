"""Devices dialog on the operator screen (Task 17)."""

from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QScrollArea, QWidget
from rig import FakeClock
from test_label_sequence import job
from test_ui import BASE_STATE, OPERATOR, SUPERVISOR, FakeClient, assert_fits, assert_text_fits

from packstation.ui import theme
from packstation.ui.app import OperatorWindow

MAC = "AA:BB:CC:DD:EE:01"
BY_ID = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A50285BI-if00-port0"


def status(device, kind, port, state, reason=None):
    return {"device": device, "kind": kind, "port": port, "state": state, "reason": reason}


SIMULATED = [status("scale", "simulated", None, "simulated", "Simulated scale"),
             status("printer", "simulated", None, "simulated", "Simulated printer")]
SCALE_MISSING = [status("scale", "serial", "/dev/ttyUSB0", "not_found",
                        "Nothing connected at /dev/ttyUSB0"),
                 status("printer", "usb", "/dev/usb/lp0", "connected")]
PRINTER_ERROR = [status("scale", "serial", "/dev/ttyUSB0", "connected"),
                 status("printer", "bluetooth", MAC, "error", "Host is down")]
DEVICES_REPLY = {
    "ok": True, "cmd": "devices", "devices": SCALE_MISSING,
    "ports": {"scale": ["/dev/ttyUSB0", "/dev/ttyACM0", BY_ID], "printer": ["/dev/usb/lp0"],
              "bluetooth": []},
    "bluetooth": {"available": True, "reason": None, "command": None},
    "kinds": {"scale": ["serial", "bluetooth", "simulated"],
              "printer": ["usb", "bluetooth", "simulated"]},
}
NO_BLUETOOTH = {"available": False, "reason": "Bluetooth tools are not installed",
                "command": "sudo apt-get install -y bluez"}


@pytest.fixture
def client():
    return FakeClient()


def make_window(qtbot, client, size=(800, 480)):
    window = OperatorWindow(client)
    qtbot.addWidget(window)
    window.resize(*size)
    window.show()
    return window


@pytest.fixture
def window(qtbot, client):
    return make_window(qtbot, client)


def show(client, **changes):
    client.state_received.emit(replace(BASE_STATE, **changes))


def reply(client, **values):
    client.reply_received.emit(values)


def open_dialog(window, client, devices=SCALE_MISSING, **changes):
    show(client, devices=devices, **changes)
    if not window.devices_overlay.isVisible():
        window.scale_icon.clicked.emit()
    reply(client, **{**DEVICES_REPLY, "devices": devices})
    return window.devices_overlay


# --- opening -----------------------------------------------------------------------------------


def test_a_simulated_station_never_opens_the_dialog_by_itself(window, client):
    show(client, devices=SIMULATED, verdict="scale_unavailable", weight_g=None)

    assert not window.devices_overlay.isVisible()
    assert not window.connect_button.isVisibleTo(window.side_panel)


def test_a_missing_real_device_opens_the_dialog_once_at_start(window, client):
    show(client, devices=SCALE_MISSING, verdict="scale_unavailable", weight_g=None)

    assert window.devices_overlay.isVisible()
    assert client.commands[-1] == "devices"
    window.devices_overlay.close_button.click()
    show(client, devices=SCALE_MISSING, verdict="scale_unavailable", weight_g=None)
    assert not window.devices_overlay.isVisible()


def test_a_device_that_goes_missing_later_shows_the_connect_button(window, client):
    show(client, devices=SIMULATED)
    show(client, devices=PRINTER_ERROR)

    assert not window.devices_overlay.isVisible()
    assert window.connect_button.isVisibleTo(window.side_panel)
    window.connect_button.click()
    assert window.devices_overlay.isVisible()


def test_the_connect_button_shows_with_a_real_scale_missing(window, client):
    show(client, devices=SCALE_MISSING, verdict="scale_unavailable", weight_g=None)
    window.devices_overlay.close_button.click()

    assert window.connect_button.isVisibleTo(window.side_panel)
    assert window.connect_button.isEnabled()
    assert window.status_label.text().startswith("Scale not connected")


@pytest.mark.parametrize("icon", ["scale_icon", "printer_icon"])
def test_the_status_icons_open_the_dialog(window, client, qtbot, icon):
    show(client, devices=SIMULATED)

    qtbot.mouseClick(getattr(window, icon), Qt.MouseButton.LeftButton)

    assert window.devices_overlay.isVisible()


# --- only a supervisor (or a station without login) reaches the devices (Task 13) ---------------


def show_failed_label(window, client, **login):
    """A carton label that failed, shown until the label overlay reaches its failed stage."""
    clock = FakeClock()
    window.label_overlay.sequence.clock = clock
    show(client, **login)
    failed = job("failed", error="Out of paper")
    for _ in range(3):
        show(client, label_job=failed, is_carton_closed=True, carton_code=failed["code"],
             is_label_unprinted=True, printer_error="Out of paper", **login)
        clock.advance(5)
        window.label_overlay.advance()
    assert window.label_overlay.retry_button.isVisible()


def test_operators_see_no_device_or_printer_setup_entry_points(window, client, qtbot):
    show(client, devices=SCALE_MISSING, verdict="scale_unavailable", weight_g=None, **OPERATOR)
    assert not window.devices_overlay.isVisible(), "no automatic opening for an operator"
    assert not window.connect_button.isVisibleTo(window.side_panel)
    assert window.status_label.text() == "Scale not connected - call a supervisor"
    assert window.scale_icon.isVisible() and window.scale_icon.is_fault

    for icon in (window.scale_icon, window.printer_icon):
        qtbot.mouseClick(icon, Qt.MouseButton.LeftButton)
    assert not window.devices_overlay.isVisible()
    assert "devices" not in client.commands

    show(client, devices=PRINTER_ERROR, **OPERATOR)
    assert not window.connect_button.isVisibleTo(window.side_panel)
    show_failed_label(window, client, devices=PRINTER_ERROR, **OPERATOR)
    assert not window.label_overlay.devices_button.isVisible()
    assert window.printer_icon.is_fault


@pytest.mark.parametrize("login", [SUPERVISOR, {}], ids=["supervisor", "login_off"])
def test_a_logged_in_supervisor_sees_them(window, client, qtbot, login):
    show(client, devices=SCALE_MISSING, verdict="scale_unavailable", weight_g=None, **login)
    assert window.devices_overlay.isVisible(), "opened once at start"
    window.devices_overlay.close_button.click()
    assert window.connect_button.isVisibleTo(window.side_panel)
    assert window.status_label.text() == "Scale not connected"

    qtbot.mouseClick(window.printer_icon, Qt.MouseButton.LeftButton)
    assert window.devices_overlay.isVisible()
    window.devices_overlay.close_button.click()
    show_failed_label(window, client, devices=PRINTER_ERROR, **login)
    assert window.label_overlay.devices_button.isVisible()


def test_login_off_shows_them(window, client, qtbot):
    show(client, devices=PRINTER_ERROR)
    assert window.connect_button.isVisibleTo(window.side_panel)
    window.connect_button.click()
    assert window.devices_overlay.isVisible()
    window.devices_overlay.close_button.click()
    qtbot.mouseClick(window.scale_icon, Qt.MouseButton.LeftButton)
    assert window.devices_overlay.isVisible()


def test_the_dialog_closes_when_the_supervisor_leaves(window, client):
    show(client, devices=SIMULATED, **SUPERVISOR)
    window.scale_icon.clicked.emit()
    assert window.devices_overlay.isVisible()

    show(client, devices=SIMULATED, **OPERATOR)

    assert not window.devices_overlay.isVisible()


def test_a_lost_connection_closes_the_dialog(window, client):
    open_dialog(window, client)

    client.connection_changed.emit(False)

    assert not window.devices_overlay.isVisible()


# --- overview ----------------------------------------------------------------------------------


def test_each_device_row_shows_its_state_connection_and_reason(window, client):
    dialog = open_dialog(window, client)

    scale, printer = dialog.rows["scale"], dialog.rows["printer"]
    assert scale.state_label.text() == "Not found"
    assert scale.connection_text == "USB serial (RS-232) - /dev/ttyUSB0"
    assert scale.detail_text == "Nothing connected at /dev/ttyUSB0"
    assert printer.state_label.text() == "Connected"
    assert printer.connection_text == "USB - /dev/usb/lp0"


@pytest.mark.parametrize(
    ("state", "text"),
    [("connected", "Connected"), ("searching", "Searching"), ("not_found", "Not found"),
     ("error", "Error"), ("simulated", "Simulated")],
)
def test_state_words(window, client, state, text):
    dialog = open_dialog(window, client, devices=[status("scale", "serial", "/dev/ttyUSB0", state),
                                                  SIMULATED[1]])

    assert dialog.rows["scale"].state_label.text() == text


def test_the_scale_row_shows_the_live_reading(window, client):
    devices = [status("scale", "serial", "/dev/ttyUSB0", "connected"), SIMULATED[1]]
    dialog = open_dialog(window, client, devices=devices, weight_g=1234)

    assert dialog.rows["scale"].detail_text == "Reading now: 1.234 kg"
    show(client, devices=devices, weight_g=2500)
    assert dialog.rows["scale"].detail_text == "Reading now: 2.500 kg"


def test_testing_the_scale_sends_the_command_and_shows_the_reading(window, client):
    dialog = open_dialog(window, client)

    dialog.rows["scale"].test_button.click()
    reply(client, ok=True, cmd="test_device", device="scale", weight_g=1012, is_stable=False)

    assert client.payloads[-1] == {"cmd": "test_device", "device": "scale"}
    assert dialog.result_text == "Scale test: 1.012 kg (settling)"


def test_testing_the_printer_prints_a_test_label(window, client):
    dialog = open_dialog(window, client)

    dialog.rows["printer"].test_button.click()
    assert dialog.result_text == "Printing a test label..."
    reply(client, ok=True, cmd="test_device", device="printer", printed=True)

    assert client.payloads[-1] == {"cmd": "test_device", "device": "printer"}
    assert dialog.result_text == "Test label sent to the printer"


def test_a_simulated_printer_test_says_nothing_was_printed(window, client):
    dialog = open_dialog(window, client)

    dialog.rows["printer"].test_button.click()
    reply(client, ok=True, cmd="test_device", device="printer", printed=True, simulated=True)

    assert dialog.result_text == "Simulated printer: nothing printed"


def test_a_failed_test_shows_the_reason(window, client):
    dialog = open_dialog(window, client)

    dialog.rows["printer"].test_button.click()
    reply(client, ok=False, cmd="test_device", device="printer", error="Host is down")

    assert dialog.result_text == "Printer test failed: Host is down"


def test_the_printer_test_is_off_while_a_carton_label_waits(window, client):
    dialog = open_dialog(window, client, is_label_unprinted=True, is_carton_closed=True,
                         carton_code="S01-ABC", printer_error="Label not printed for S01-ABC")

    assert not dialog.rows["printer"].test_button.isEnabled()
    assert dialog.rows["printer"].detail_text == "Print the waiting label first"
    assert dialog.rows["scale"].test_button.isEnabled()


def test_reconnect_sends_the_same_choice_again(window, client):
    dialog = open_dialog(window, client)

    dialog.rows["scale"].reconnect_button.click()

    assert client.payloads[-1] == {"cmd": "set_device", "device": "scale", "kind": "serial",
                                   "port": "/dev/ttyUSB0"}


def test_reconnect_is_off_for_a_simulated_device(window, client):
    dialog = open_dialog(window, client, devices=SIMULATED)

    assert not dialog.rows["scale"].reconnect_button.isEnabled()


# --- choosing a connection ---------------------------------------------------------------------


def test_choosing_a_serial_port_for_the_scale(window, client):
    dialog = open_dialog(window, client)

    dialog.rows["scale"].change_button.click()
    setup = dialog.setup
    assert setup.isVisible()
    assert setup.selected_kind == "serial"
    assert [choice.value for choice in setup.choices] == ["/dev/ttyUSB0", "/dev/ttyACM0", BY_ID]
    assert setup.choices[0].isChecked()
    setup.choices[1].click()
    setup.apply_button.click()

    assert client.payloads[-1] == {"cmd": "set_device", "device": "scale", "kind": "serial",
                                   "port": "/dev/ttyACM0"}
    reply(client, ok=True, cmd="set_device", device="scale", kind="serial", port="/dev/ttyACM0")
    assert not setup.isVisible()
    assert dialog.result_text == "Scale set to USB serial (RS-232) - /dev/ttyACM0"


def test_a_refused_choice_stays_on_the_setup_page_with_the_reason(window, client):
    dialog = open_dialog(window, client)
    dialog.rows["printer"].change_button.click()

    dialog.setup.kind_buttons["simulated"].click()
    dialog.setup.apply_button.click()
    reply(client, ok=False, cmd="set_device", device="printer",
          error="Refusing to change to a simulated printer: labels are unprinted")

    assert dialog.setup.isVisible()
    assert dialog.setup.message_text.startswith("Refusing to change")
    assert client.payloads[-1] == {"cmd": "set_device", "device": "printer", "kind": "simulated"}


def test_no_port_found_says_what_to_do_and_apply_is_off(window, client):
    dialog = open_dialog(window, client)
    reply(client, **{**DEVICES_REPLY, "ports": {"scale": [], "printer": [], "bluetooth": []}})

    dialog.rows["printer"].change_button.click()

    assert dialog.setup.choices == []
    assert "No USB printer found" in dialog.setup.message_text
    assert not dialog.setup.apply_button.isEnabled()
    dialog.setup.refresh_button.click()
    assert client.commands[-1] == "devices"


def test_bluetooth_scan_lists_names_and_pairs_only_the_chosen_one(window, client):
    dialog = open_dialog(window, client)
    dialog.rows["printer"].change_button.click()

    dialog.setup.kind_buttons["bluetooth"].click()
    assert dialog.setup.refresh_button.text() == "Scan"
    dialog.setup.refresh_button.click()
    assert client.payloads[-1] == {"cmd": "scan_devices"}
    assert dialog.setup.message_text.startswith("Searching")
    reply(client, ok=True, cmd="scan_devices", ports=DEVICES_REPLY["ports"], bluetooth=[
        {"address": "AA:BB:CC:DD:EE:02", "name": "Helett H30C", "paired": True},
        {"address": MAC, "name": "HL-Scale 30K", "paired": False},
    ], bluetooth_error=None, bluetooth_command=None)

    assert [choice.text() for choice in dialog.setup.choices] == [
        "Helett H30C  (paired)", "HL-Scale 30K"]
    dialog.setup.choices[1].click()
    dialog.setup.apply_button.click()
    assert client.payloads[-1] == {"cmd": "set_device", "device": "printer", "kind": "bluetooth",
                                   "port": MAC}
    assert dialog.setup.message_text.startswith("Pairing")


def test_bluetooth_that_cannot_be_used_shows_the_installer_command(window, client):
    dialog = open_dialog(window, client)
    reply(client, **{**DEVICES_REPLY, "bluetooth": NO_BLUETOOTH})
    dialog.rows["scale"].change_button.click()

    dialog.setup.kind_buttons["bluetooth"].click()

    assert "Bluetooth tools are not installed" in dialog.setup.message_text
    assert "sudo apt-get install -y bluez" in dialog.setup.message_text
    assert not dialog.setup.refresh_button.isEnabled()
    assert not dialog.setup.apply_button.isEnabled()


def test_simulated_needs_no_port(window, client):
    dialog = open_dialog(window, client)
    dialog.rows["scale"].change_button.click()

    dialog.setup.kind_buttons["simulated"].click()

    assert dialog.setup.choices == []
    assert dialog.setup.apply_button.isEnabled()
    dialog.setup.apply_button.click()
    assert client.payloads[-1] == {"cmd": "set_device", "device": "scale", "kind": "simulated"}


def test_back_returns_to_the_overview_without_sending(window, client):
    dialog = open_dialog(window, client)
    dialog.rows["scale"].change_button.click()
    sent = len(client.payloads)

    dialog.setup.back_button.click()

    assert not dialog.setup.isVisible()
    assert dialog.rows["scale"].isVisible()
    assert len(client.payloads) == sent


# --- fit ---------------------------------------------------------------------------------------


@pytest.fixture
def wide_fonts(monkeypatch):
    monkeypatch.setattr(theme, "FONT_SCALE", 1.3)


LONG_ERROR = ("Cannot write to printer device /dev/usb/lp0: [Errno 13] Permission denied while"
              " sending the label")


def assert_dialog_fits(window, qtbot):
    """Everything is on screen, except list rows, which scroll inside a visible viewport."""
    window.layout().activate()
    qtbot.wait(20)
    bounds = window.rect()
    scrolled = [area.widget() for area in window.findChildren(QScrollArea)]
    for widget in window.findChildren(QWidget):
        if not widget.isVisible() or any(content.isAncestorOf(widget) or content is widget
                                          for content in scrolled):
            continue
        rect = widget.rect()
        assert bounds.contains(widget.mapTo(window, rect.topLeft())), widget
        assert bounds.contains(widget.mapTo(window, rect.bottomRight())), widget
    for label in window.findChildren(QLabel):
        if label.isVisible() and label.text() and label.wordWrap():
            assert label.heightForWidth(label.width()) <= label.height(), label.text()
    dialog = window.devices_overlay
    if dialog.setup.isVisible() and dialog.setup.choices:
        viewport = dialog.setup.list_area.viewport()
        assert viewport.height() >= dialog.setup.choices[0].height()
        for choice in dialog.setup.choices:
            assert choice.fontMetrics().horizontalAdvance(choice.text()) <= choice.width() - 20


@pytest.mark.parametrize("size", [(800, 480), (1024, 600)])
def test_the_dialog_fits_with_wide_fonts(qtbot, client, wide_fonts, size):
    window = make_window(qtbot, client, size)
    devices = [status("scale", "serial", BY_ID, "error", "Could not open port " + BY_ID),
               status("printer", "bluetooth", MAC, "error", LONG_ERROR)]
    dialog = open_dialog(window, client, devices=devices, weight_g=None, verdict="scale_unavailable")
    dialog.rows["printer"].test_button.click()
    reply(client, ok=False, cmd="test_device", device="printer", error=LONG_ERROR)

    assert_dialog_fits(window, qtbot)
    assert_text_fits(window, qtbot, dialog)
    for row in dialog.rows.values():
        for button in (row.test_button, row.reconnect_button, row.change_button):
            assert button.height() >= theme.TOUCH_HEIGHT

    dialog.rows["scale"].change_button.click()
    assert_dialog_fits(window, qtbot)
    assert_text_fits(window, qtbot, dialog)
    assert all(choice.height() >= theme.TOUCH_HEIGHT for choice in dialog.setup.choices)

    reply(client, **{**DEVICES_REPLY, "bluetooth": NO_BLUETOOTH})
    dialog.setup.kind_buttons["bluetooth"].click()
    assert_dialog_fits(window, qtbot)
    assert_text_fits(window, qtbot, dialog)
    assert dialog.setup.message_label.heightForWidth(dialog.setup.message_label.width()) <= (
        dialog.setup.message_label.height())


@pytest.mark.parametrize("size", [(800, 480), (1024, 600)])
def test_the_connect_button_fits_beside_the_carton_buttons(qtbot, client, wide_fonts, size):
    window = make_window(qtbot, client, size)
    show(client, devices=PRINTER_ERROR, verdict="in_range", pack_count=3, weight_g=4510,
         hold_remaining_ms=900, item_name="Premium Extra Long Grain Aged Basmati Rice 4.5 kg")

    assert window.connect_button.isVisibleTo(window.side_panel)
    assert_fits(window, qtbot)
    assert window.connect_button.height() >= theme.TOUCH_HEIGHT


def test_long_bluetooth_names_fit_the_list(qtbot, client, wide_fonts):
    window = make_window(qtbot, client)
    dialog = open_dialog(window, client)
    dialog.rows["printer"].change_button.click()
    dialog.setup.kind_buttons["bluetooth"].click()
    reply(client, ok=True, cmd="scan_devices", ports=DEVICES_REPLY["ports"], bluetooth=[
        {"address": f"AA:BB:CC:DD:EE:{index:02}", "name": "Helett H30C Pro Thermal Label Printer "
         f"Warehouse Bay {index}", "paired": index == 0} for index in range(8)
    ], bluetooth_error=None, bluetooth_command=None)

    assert_dialog_fits(window, qtbot)
    assert_text_fits(window, qtbot, dialog)


# --- top bar contrast (Task 16 review M6) --------------------------------------------------------


def luminance(colour: QColor) -> float:
    def channel(value):
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(colour.red()) + 0.7152 * channel(colour.green()) + 0.0722 * channel(
        colour.blue())


def contrast(first: QColor, second: QColor) -> float:
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def button_colours(button):
    """Background and the most contrasting (text) colour of the button as drawn on the window."""
    window = button.window()
    image = window.grab(QRect(button.mapTo(window, QPoint(0, 0)), button.size())).toImage()
    background = image.pixelColor(QPoint(6, image.height() // 2))
    colours = [image.pixelColor(QPoint(x, y)) for x in range(image.width())
               for y in range(image.height())]
    text = max(colours, key=lambda colour: contrast(colour, background))
    return background, text


TWO_ITEMS = {
    "items": [
        {"item": "A", "item_name": "Basmati 4.5 kg", "target_g": 4500, "tolerance_g": 100,
         "packs_per_carton": 10, "items_per_pack": 1},
        {"item": "B", "item_name": "Beans 1 kg", "target_g": 1000, "tolerance_g": 20,
         "packs_per_carton": 4, "items_per_pack": 1},
    ],
    "active_item": "A",
}


@pytest.mark.parametrize("background", [theme.GREY, theme.GREEN, theme.AMBER, theme.SCALE_FAULT])
def test_enabled_bar_buttons_stand_out_from_disabled_ones(qtbot, client, background):
    enabled_window = make_window(qtbot, client)
    show(client, devices=SIMULATED, **TWO_ITEMS)
    disabled_window = make_window(qtbot, FakeClient())
    disabled_window._client.state_received.emit(replace(
        BASE_STATE, devices=SIMULATED, pack_count=2, item_switch_blocked="Finish the carton to switch",
        **TWO_ITEMS))
    for each in (enabled_window, disabled_window):
        each._apply_background(background)
    qtbot.wait(20)
    assert enabled_window.item_button.isEnabled()
    assert not disabled_window.item_button.isEnabled()

    on_back, on_text = button_colours(enabled_window.item_button)
    off_back, off_text = button_colours(disabled_window.item_button)
    refresh_back, refresh_text = button_colours(enabled_window.refresh_button)

    assert contrast(on_back, on_text) >= 7
    assert contrast(refresh_back, refresh_text) >= 7
    assert contrast(on_back, off_back) >= 3
    assert contrast(off_back, off_text) < contrast(on_back, on_text) / 2


def test_a_scan_list_is_dropped_when_bluetooth_becomes_unusable(window, client):
    dialog = open_dialog(window, client)
    dialog.rows["scale"].change_button.click()
    dialog.setup.kind_buttons["bluetooth"].click()
    reply(client, ok=True, cmd="scan_devices", ports=DEVICES_REPLY["ports"],
          bluetooth=[{"address": MAC, "name": "HL-Scale 30K", "paired": False}],
          bluetooth_error=None, bluetooth_command=None)

    reply(client, **{**DEVICES_REPLY, "bluetooth": NO_BLUETOOTH})

    assert dialog.setup.choices == []
    assert "sudo apt-get install -y bluez" in dialog.setup.message_text


def test_a_simulated_device_says_what_simulated_means(qtbot, client, wide_fonts):
    window = make_window(qtbot, client)
    dialog = open_dialog(window, client, devices=SIMULATED, weight_g=None)
    window.layout().activate()
    qtbot.wait(20)
    for row in dialog.rows.values():
        assert row.detail_label.text() == row.detail_text, "shortened at 800x480"

    assert dialog.rows["scale"].detail_text == "Weights from sim_weight.py"
    assert dialog.rows["printer"].detail_text == "Labels are not printed"


# --- simulated only on a simulation station, supervisor for a change (I1) ----------------------


REAL_STATION_REPLY = {
    **DEVICES_REPLY,
    "unavailable_kinds": {"scale": {"simulated": "Only on a station started in simulation mode"},
                          "printer": {"simulated": "Only on a station started in simulation mode"}},
}


def test_a_real_station_offers_no_simulated_printer_and_says_why(window, client):
    show(client, devices=SCALE_MISSING)
    window.scale_icon.clicked.emit()
    reply(client, **REAL_STATION_REPLY)
    dialog = window.devices_overlay

    dialog.rows["printer"].change_button.click()
    simulated = dialog.setup.kind_buttons["simulated"]

    assert simulated.isVisible()
    assert not simulated.isEnabled()
    assert "simulation" in simulated.text().lower() or "simulation" in simulated.toolTip().lower()
    simulated.click()
    assert dialog.setup.selected_kind == "usb"


def test_a_simulation_station_still_offers_simulated(window, client):
    dialog = open_dialog(window, client)
    dialog.rows["printer"].change_button.click()

    assert dialog.setup.kind_buttons["simulated"].isEnabled()


SUPERVISOR_TILES = [
    {"id": "OP-ASHA", "name": "Asha Kumar", "supervisor": False},
    {"id": "OP-MEERA", "name": "Meera Iyer", "supervisor": True},
]


def test_a_device_change_refused_for_want_of_a_supervisor_asks_for_one(window, client):
    # Only a supervisor opens the dialog; a refusal (the service saw no supervisor, e.g. the
    # login just timed out there) still asks for one.
    dialog = open_dialog(window, client, login_required=True, operators=SUPERVISOR_TILES,
                         operator={"id": "OP-MEERA", "name": "Meera Iyer", "role": "Supervisor"})
    dialog.rows["scale"].change_button.click()
    dialog.setup.choices[1].click()
    dialog.setup.apply_button.click()

    reply(client, ok=False, cmd="set_device", device="scale",
          error="A supervisor must confirm this", supervisor_needed=True)
    overlay = window.supervisor_overlay
    assert overlay.isVisible()
    assert "scale" in overlay.title_label.text().lower()
    next(b for b in overlay.panel.tiles.buttons if b.operator_id == "OP-MEERA").click()
    for digit in "975310":
        overlay.panel.pad.digit_buttons[int(digit)].click()
    overlay.panel.pad.ok_button.click()

    assert client.payloads[-1] == {"cmd": "set_device", "device": "scale", "kind": "serial",
                                   "port": "/dev/ttyACM0", "supervisor_id": "OP-MEERA",
                                   "supervisor_pin": "975310"}
    assert not overlay.isVisible()
    reply(client, ok=True, cmd="set_device", device="scale", kind="serial", port="/dev/ttyACM0")
    assert dialog.result_text == "Scale set to USB serial (RS-232) - /dev/ttyACM0"


def test_the_device_supervisor_prompt_stays_while_the_dialog_is_open(window, client):
    state = {"login_required": True, "operators": SUPERVISOR_TILES,
             "operator": {"id": "OP-MEERA", "name": "Meera Iyer", "role": "Supervisor"}}
    dialog = open_dialog(window, client, **state)
    dialog.rows["scale"].reconnect_button.click()
    reply(client, ok=False, cmd="set_device", device="scale",
          error="A supervisor must confirm this", supervisor_needed=True)

    show(client, devices=SCALE_MISSING, **state)
    assert window.supervisor_overlay.isVisible()
    dialog.hide()
    show(client, devices=SCALE_MISSING, **state)
    assert not window.supervisor_overlay.isVisible()


# --- pairing PIN keypad (Task 12) ---------------------------------------------------------------

PIN_REQUEST = {"device": "scale", "address": MAC, "kind": "pin", "seconds_left": 58}


def start_bluetooth_pairing(window, client):
    dialog = open_dialog(window, client)
    dialog.rows["scale"].change_button.click()
    dialog.setup.kind_buttons["bluetooth"].click()
    reply(client, ok=True, cmd="scan_devices", ports=DEVICES_REPLY["ports"],
          bluetooth=[{"address": MAC, "name": "OPAL004", "paired": False}])
    dialog.setup.choices[0].click()
    dialog.setup.apply_button.click()
    return dialog


def type_pin(pad, digits):
    for digit in digits:
        pad.digit_buttons[int(digit)].click()


def test_a_pin_request_opens_the_keypad_with_the_device_name(window, client):
    dialog = start_bluetooth_pairing(window, client)

    show(client, devices=SCALE_MISSING, pairing=PIN_REQUEST)

    assert dialog.pin_page.isVisible()
    assert "OPAL004" in dialog.pin_page.title_label.text()
    assert "58 s" in dialog.pin_page.timer_label.text()
    assert not dialog.setup.isVisible()


def test_the_pin_is_typed_on_the_keypad_and_sent_to_the_station(window, client):
    dialog = start_bluetooth_pairing(window, client)
    show(client, devices=SCALE_MISSING, pairing=PIN_REQUEST)
    pad = dialog.pin_page.pad

    type_pin(pad, "0000")
    assert pad.dots.filled == 4
    pad.ok_button.click()

    assert client.payloads[-1] == {"cmd": "pairing_pin", "pin": "0000"}
    assert pad.filled == 0


def test_cancel_sends_pairing_cancel_and_clears_the_digits(window, client):
    dialog = start_bluetooth_pairing(window, client)
    show(client, devices=SCALE_MISSING, pairing=PIN_REQUEST)
    type_pin(dialog.pin_page.pad, "12")

    dialog.pin_page.cancel_button.click()

    assert client.payloads[-1] == {"cmd": "pairing_cancel"}
    assert dialog.pin_page.pad.filled == 0
    assert not any("12" == payload.get("pin") for payload in client.payloads)


def test_the_keypad_closes_when_the_request_ends_and_pairing_continues(window, client):
    dialog = start_bluetooth_pairing(window, client)
    show(client, devices=SCALE_MISSING, pairing=PIN_REQUEST)
    type_pin(dialog.pin_page.pad, "99")

    show(client, devices=SCALE_MISSING, pairing=None)

    assert not dialog.pin_page.isVisible()
    assert dialog.setup.isVisible()
    assert dialog.pin_page.pad.filled == 0
    assert "Pairing" in dialog.setup.message_text


def test_a_passkey_needs_six_digits(window, client):
    dialog = start_bluetooth_pairing(window, client)
    show(client, devices=SCALE_MISSING, pairing={**PIN_REQUEST, "kind": "passkey"})
    pad = dialog.pin_page.pad

    type_pin(pad, "12345")
    assert not pad.ok_button.isEnabled()
    type_pin(pad, "67")
    assert pad.filled == 6
    assert pad.ok_button.isEnabled()
    assert "passkey" in dialog.pin_page.hint_label.text().lower()


def test_a_refused_pin_is_shown_and_the_keypad_stays(window, client):
    dialog = start_bluetooth_pairing(window, client)
    show(client, devices=SCALE_MISSING, pairing=PIN_REQUEST)

    reply(client, ok=False, cmd="pairing_pin", error="A PIN is 1 to 16 digits")

    assert dialog.pin_page.isVisible()
    assert "digits" in dialog.pin_page.message_label.text()


def test_waiting_for_a_pin_keeps_the_reply_timer_alive(window, client):
    dialog = start_bluetooth_pairing(window, client)
    dialog.reply_timer.stop()

    show(client, devices=SCALE_MISSING, pairing=PIN_REQUEST)

    assert dialog.reply_timer.isActive()


def test_the_keypad_has_touch_sized_keys_and_no_text_field(window, client):
    dialog = start_bluetooth_pairing(window, client)
    show(client, devices=SCALE_MISSING, pairing=PIN_REQUEST)
    page = dialog.pin_page

    from PySide6.QtWidgets import QLineEdit

    assert page.findChildren(QLineEdit) == []
    for button in [*page.pad.digit_buttons.values(), page.pad.ok_button, page.pad.delete_button,
                   page.cancel_button]:
        assert button.height() >= theme.TOUCH_HEIGHT


@pytest.mark.parametrize("size", [(800, 480), (1024, 600)])
def test_the_keypad_fits_with_wide_fonts(qtbot, client, wide_fonts, size):
    window = make_window(qtbot, client, size)
    dialog = start_bluetooth_pairing(window, client)
    show(client, devices=SCALE_MISSING, pairing=PIN_REQUEST)

    assert dialog.pin_page.isVisible()
    assert_dialog_fits(window, qtbot)
    assert_text_fits(window, qtbot, dialog)
