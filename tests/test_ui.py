import json
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from packstation.ipc import IpcServer
from packstation.service import BOX_CHANGED, OVERRIDE_REASONS, VOID_REASON, StationState
from packstation.ui import theme
from packstation.ui.app import SKIP_REASON, OperatorWindow, sync_text
from packstation.ui.client import StationClient
from packstation.ui.packets import WAITING_TEXT, PacketTable

BASE_STATE = StationState(
    verdict="empty",
    delta_g=0,
    hold_remaining_ms=0,
    weight_g=0,
    pack_count=0,
    packs_per_carton=10,
    carton_code=None,
    item_name="Basmati 4.5 kg",
    target_g=4500.0,
    tolerance_g=100.0,
    is_carton_closed=False,
    sync_pending=0,
    sync_failed=0,
    is_online=True,
    printer_error=None,
    message=None,
)


class FakeClient(QObject):
    state_received = Signal(object)
    connection_changed = Signal(bool)
    command_failed = Signal(str)
    reply_received = Signal(dict)

    def __init__(self):
        super().__init__()
        self.commands = []
        self.payloads = []

    def send_command(self, name, **fields):
        self.commands.append(name)
        self.payloads.append({"cmd": name, **fields})
        return True


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def window(qtbot, client):
    operator_window = OperatorWindow(client)
    qtbot.addWidget(operator_window)
    operator_window.resize(800, 480)
    operator_window.show()
    return operator_window


def show(client, **changes):
    client.state_received.emit(replace(BASE_STATE, **changes))


def settle(window, client, **changes):
    """Show a state, let the automatic close finish, and show the state again."""
    show(client, **changes)
    window.busy_timer.stop()
    show(client, **changes)


def test_in_range_state_is_green_with_hold_countdown(window, client):
    show(client, verdict="in_range", weight_g=4520, hold_remaining_ms=700, delta_g=-20)

    assert window.background == theme.GREEN
    assert window.status_label.text() == "In range - hold steady 1 s"
    assert window.weight_label.text() == "4.520 kg"


def test_too_light_text_says_add_grams(window, client):
    show(client, verdict="too_light", weight_g=4150, delta_g=350)

    assert window.background == theme.AMBER
    assert window.status_label.text() == "Too light - add about 350 g"


def test_too_heavy_text_says_remove_grams(window, client):
    show(client, verdict="too_heavy", weight_g=4830, delta_g=-330)

    assert window.background == theme.RED
    assert window.status_label.text() == "Too heavy - remove about 330 g"


def test_empty_is_grey_and_accepted_is_green_with_count(window, client):
    show(client)
    assert window.background == theme.GREY
    show(client, verdict="accepted", weight_g=4500, pack_count=3, items_per_pack=100, qty=300)

    assert window.background == theme.GREEN
    assert window.status_label.text() == "Pack 3 accepted - remove it"
    assert window.count_label.text() == "3 packs - 300 pieces"
    assert window.progress_bar.value() == 3
    assert window.progress_bar.maximum() == 10


def test_counter_uses_singular_for_one_pack(window, client):
    show(client, pack_count=1, qty=1)

    assert window.count_label.text() == "1 pack - 1 piece"


def test_scale_unavailable_shows_not_connected_and_disables_close(window, client):
    show(client, verdict="scale_unavailable", weight_g=None, pack_count=10)

    assert window.status_label.text() == "Scale not connected"
    assert window.weight_label.text() == "-- g"
    assert window.background == theme.SCALE_FAULT
    for button in (window.close_early_button, window.void_button):
        assert not button.isEnabled()


def test_a_full_carton_has_no_close_button_and_says_it_is_printing(window, client):
    show(client, verdict="carton_full", pack_count=10)

    assert not hasattr(window, "close_button")
    assert window.background == theme.BLUE
    assert window.status_label.text() == "Carton full - printing the label"
    assert client.commands == ["close_carton"]


def test_a_refused_close_is_sent_again(window, client, monkeypatch):
    monkeypatch.setattr("packstation.ui.app.AUTO_CLOSE_RETRY_S", 0.0)
    settle(window, client, verdict="carton_full", pack_count=10, carton_code="C1")

    assert client.commands == ["close_carton", "close_carton"]


def test_close_early_requires_confirmation(window, client):
    show(client, verdict="empty", pack_count=6)
    window.close_early_button.click()

    assert client.commands == []
    assert window.confirmation_overlay.isVisible()
    assert "6 of 10" in window.confirmation_text.text()
    window.confirm_button.click()
    assert client.commands == ["close_partial"]
    assert not window.confirmation_overlay.isVisible()


def test_cancelling_confirmation_sends_nothing(window, client):
    show(client, pack_count=6)
    window.void_button.click()
    window.cancel_button.click()

    assert client.commands == []
    assert not window.confirmation_overlay.isVisible()


def test_void_requires_confirmation_and_shows_count(window, client):
    show(client, pack_count=4)
    window.void_button.click()

    assert "4 packs" in window.confirmation_text.text()
    window.confirm_button.click()
    assert client.commands == ["void"]
    assert client.payloads[-1]["reason"] == "Voided at the station"


def test_close_early_and_void_disabled_for_empty_carton(window, client):
    show(client, pack_count=0)

    assert not window.close_early_button.isEnabled()
    assert not window.void_button.isEnabled()


def test_close_early_disabled_when_carton_full(window, client):
    settle(window, client, verdict="carton_full", pack_count=10)

    assert not window.close_early_button.isEnabled()
    assert window.void_button.isEnabled()


def test_closed_carton_shows_code_and_reprint(window, client):
    show(client, is_carton_closed=True, carton_code="CTN-ABC123")

    assert window.background == theme.CLOSED
    assert "CTN\u2011ABC123" in window.status_label.text(), "the code never wraps at its hyphen"
    assert "Remove the last pack, then start the next carton" in window.status_label.text()
    assert window.reprint_button.isVisibleTo(window.side_panel)
    window.reprint_button.click()
    assert client.commands == ["reprint"]


def test_scale_fault_wins_over_closed_carton(window, client):
    show(
        client,
        verdict="scale_unavailable",
        weight_g=None,
        is_carton_closed=True,
        carton_code="CTN-1",
        message="Serial port lost",
    )

    assert window.background == theme.SCALE_FAULT
    assert window.status_label.text() == "Scale not connected - Serial port lost"
    assert window.reprint_button.isEnabled()
    assert "off until the scale" in window.range_label.text()


def test_printer_error_shown_while_packing_with_reprint(window, client):
    show(client, verdict="too_light", delta_g=350, pack_count=2, printer_error="Out of paper")

    assert "Out of paper" in window.status_label.text()
    assert window.reprint_button.isVisibleTo(window.side_panel)


def test_double_tap_on_reprint_sends_one_command(window, client):
    show(client, is_carton_closed=True, carton_code="CTN-1")
    window.reprint_button.click()
    window.reprint_button.click()

    assert client.commands == ["reprint"]
    assert not window.reprint_button.isEnabled()


def test_tap_after_confirming_void_does_not_reopen_confirmation(window, client):
    show(client, pack_count=4)
    window.void_button.click()
    window.confirm_button.click()
    window.void_button.click()

    assert client.commands == ["void"]
    assert not window.confirmation_overlay.isVisible()


def test_buttons_return_after_state_push_and_delay(window, client, qtbot):
    window.busy_milliseconds = 30
    show(client, is_carton_closed=True, carton_code="CTN-1")
    window.reprint_button.click()
    show(client, is_carton_closed=True, carton_code="CTN-1")
    assert not window.reprint_button.isEnabled()
    qtbot.waitUntil(window.reprint_button.isEnabled, timeout=2000)
    window.reprint_button.click()

    assert client.commands == ["reprint", "reprint"]


def test_buttons_wait_for_state_even_after_delay(window, client, qtbot):
    window.busy_milliseconds = 20
    show(client, is_carton_closed=True, carton_code="CTN-1")
    window.reprint_button.click()
    qtbot.wait(80)
    assert not window.reprint_button.isEnabled()
    show(client, is_carton_closed=True, carton_code="CTN-1")

    assert window.reprint_button.isEnabled()


def test_failure_notice_survives_state_push_then_expires(window, client, qtbot):
    window.notice_milliseconds = 60
    show(client)
    client.command_failed.emit("Printer offline")
    show(client)
    assert "Printer offline" in window.notice_label.text()
    qtbot.waitUntil(lambda: window.notice_label.text() == "", timeout=2000)


def test_stale_state_dismisses_confirmation_with_notice(window, client):
    show(client, pack_count=4)
    window.void_button.click()
    show(client, pack_count=0, is_carton_closed=True, carton_code="CTN-1")

    assert not window.confirmation_overlay.isVisible()
    assert "no longer available" in window.notice_label.text()


def test_open_confirmation_shows_updated_count(window, client):
    show(client, pack_count=4)
    window.close_early_button.click()
    show(client, pack_count=5)

    assert "5 of 10" in window.confirmation_text.text()


def test_reprint_hidden_while_packing(window, client):
    show(client, pack_count=2)

    assert not window.reprint_button.isVisibleTo(window.side_panel)


def test_printer_error_offers_reprint(window, client):
    show(client, is_carton_closed=True, carton_code="CTN-1", printer_error="Printer offline")

    assert window.reprint_button.isVisibleTo(window.side_panel)
    assert "Printer offline" in window.status_label.text()


def test_sync_status_is_shown_discreetly(window, client):
    show(client, sync_pending=3, sync_failed=1, is_online=False)

    text = window.sync_label.text()
    assert "Offline" in text
    assert "3 waiting" in text
    assert "1 need attention" in text


def test_sync_status_empty_when_all_is_well(window, client):
    show(client)

    assert window.sync_label.text() == ""


def test_connecting_overlay_until_state_arrives(window, client):
    assert window.connecting_overlay.isVisible()
    assert "Connecting to station..." in window.connecting_text.text()
    show(client)
    assert not window.connecting_overlay.isVisible()
    client.connection_changed.emit(False)

    assert window.connecting_overlay.isVisible()


def test_lost_connection_dismisses_confirmation(window, client):
    show(client, pack_count=4)
    window.void_button.click()
    client.connection_changed.emit(False)

    assert not window.confirmation_overlay.isVisible()


def test_command_failure_is_shown(window, client):
    show(client)
    client.command_failed.emit("Printer offline")

    assert "Printer offline" in window.notice_label.text()


def test_buttons_are_touch_sized(window):
    for button in (
        window.close_early_button,
        window.void_button,
        window.reprint_button,
        window.confirm_button,
        window.cancel_button,
    ):
        assert button.minimumHeight() >= 56


def test_message_shown_when_station_has_no_configuration(window, client):
    show(client, message="No station configuration yet", target_g=None, tolerance_g=None)

    assert window.status_label.text() == "No station configuration yet"


def socket_directory():
    return Path(tempfile.mkdtemp(prefix="ps"))


def test_client_receives_state_and_sends_commands_through_real_server(qtbot):
    received_commands = []

    def handler(request):
        received_commands.append(request)
        return {"ok": True}

    path = socket_directory() / "s.sock"
    server = IpcServer(path, handler, refresh_seconds=0.05)
    server.start()
    server.publish(replace(BASE_STATE, pack_count=2).to_json())
    client = StationClient(path, retry_delays_ms=(20,))
    try:
        with qtbot.waitSignal(client.state_received, timeout=3000) as received:
            client.start()
        assert received.args[0].pack_count == 2
        assert client.send_command("void")
        qtbot.waitUntil(lambda: received_commands == [{"cmd": "void"}], timeout=3000)
    finally:
        client.stop()
        server.stop()


def test_client_sends_extra_command_fields(qtbot):
    received_commands = []
    path = socket_directory() / "f.sock"
    server = IpcServer(path, lambda request: received_commands.append(request) or {"ok": True})
    server.start()
    client = StationClient(path, retry_delays_ms=(20,))
    try:
        with qtbot.waitSignal(client.connection_changed, timeout=3000):
            client.start()
        assert client.send_command("skip_label", reason="by hand")
        qtbot.waitUntil(
            lambda: received_commands == [{"cmd": "skip_label", "reason": "by hand"}],
            timeout=3000,
        )
    finally:
        client.stop()
        server.stop()


def test_client_reports_failed_command(qtbot):
    path = socket_directory() / "s.sock"
    server = IpcServer(path, lambda request: {"ok": False, "error": "Nothing to void"})
    server.start()
    server.publish(BASE_STATE.to_json())
    client = StationClient(path, retry_delays_ms=(20,))
    try:
        with qtbot.waitSignal(client.state_received, timeout=3000):
            client.start()
        with qtbot.waitSignal(client.command_failed, timeout=3000) as failed:
            client.send_command("void")
        assert failed.args == ["Nothing to void"]
    finally:
        client.stop()
        server.stop()


def test_client_reconnects_after_server_restart(qtbot):
    path = socket_directory() / "s.sock"
    first = IpcServer(path, lambda request: {"ok": True})
    first.start()
    first.publish(BASE_STATE.to_json())
    client = StationClient(path, retry_delays_ms=(20, 40))
    try:
        with qtbot.waitSignal(client.state_received, timeout=3000):
            client.start()
        with qtbot.waitSignal(client.connection_changed, timeout=3000) as lost:
            first.stop()
        assert lost.args == [False]
        second = IpcServer(path, lambda request: {"ok": True})
        second.start()
        second.publish(replace(BASE_STATE, pack_count=5).to_json())
        try:
            with qtbot.waitSignal(client.state_received, timeout=3000) as received:
                pass
            assert received.args[0].pack_count == 5
        finally:
            second.stop()
    finally:
        client.stop()


def test_client_assembles_line_split_across_reads(qtbot):
    path = socket_directory() / "s.sock"
    line = replace(BASE_STATE, pack_count=8).to_json().encode() + b"\n"
    local_server = QLocalServer()
    connections = []
    local_server.newConnection.connect(
        lambda: connections.append(local_server.nextPendingConnection())
    )
    local_server.listen(str(path))
    client = StationClient(path, retry_delays_ms=(20,))
    try:
        client.start()
        qtbot.waitUntil(lambda: bool(connections), timeout=3000)
        connections[0].write(line[:30])
        connections[0].flush()
        qtbot.wait(50)
        with qtbot.waitSignal(client.state_received, timeout=3000) as received:
            connections[0].write(line[30:])
        assert received.args[0].pack_count == 8
    finally:
        client.stop()
        local_server.close()


def test_client_backoff_grows_to_the_cap(qtbot):
    client = StationClient(socket_directory() / "s.sock", retry_delays_ms=(10, 20, 40))
    delays = []
    client.connection_changed.connect(lambda _connected: delays.append(client.retry_delay_ms))
    client.start()
    qtbot.waitUntil(lambda: len(delays) >= 6, timeout=3000)
    client.stop()

    assert delays[:3] == [10, 20, 40]
    assert max(delays) == 40


def test_client_retries_while_server_is_absent_and_ignores_bad_lines(qtbot):
    path = socket_directory() / "s.sock"
    client = StationClient(path, retry_delays_ms=(20,))
    client.start()
    qtbot.wait(100)
    garbage_then_state = (
        b"not json\n[1]\n"
        + json.dumps({"verdict": "empty"}).encode()
        + b"\n"
        + replace(BASE_STATE, pack_count=7).to_json().encode()
        + b"\n"
    )
    local_server = QLocalServer()
    local_server.newConnection.connect(
        lambda: local_server.nextPendingConnection().write(garbage_then_state)
    )
    local_server.listen(str(path))
    try:
        with qtbot.waitSignal(client.state_received, timeout=3000) as received:
            pass
        assert received.args[0].pack_count == 7
    finally:
        client.stop()
        local_server.close()


LONG_CODE = "S01-ABCDEFGHJKLMNPQRSTUV9"
FIT_STATES = {
    "empty": {},
    "too_light": {"verdict": "too_light", "delta_g": 350, "weight_g": 4150, "pack_count": 3},
    "too_heavy": {"verdict": "too_heavy", "delta_g": -3330, "weight_g": 7830, "pack_count": 3},
    "in_range": {
        "verdict": "in_range",
        "hold_remaining_ms": 900,
        "weight_g": 4510,
        "pack_count": 3,
    },
    "accepted": {"verdict": "accepted", "weight_g": 4500, "pack_count": 10},
    "carton_full": {"verdict": "carton_full", "pack_count": 10},
    "closed": {
        "is_carton_closed": True,
        "carton_code": LONG_CODE,
        "pack_weights_g": [14999] * 10,
        "total_weight_g": 149990,
        "items_per_pack": 10000,
        "qty": 100000,
    },
    "printer_error": {
        "is_carton_closed": True,
        "carton_code": LONG_CODE,
        "printer_error": "Printer is not responding",
    },
    "scale_fault_closed": {
        "verdict": "scale_unavailable",
        "weight_g": None,
        "is_carton_closed": True,
        "carton_code": LONG_CODE,
        "message": "Serial port lost",
    },
    "offline_sync": {"sync_pending": 120, "sync_failed": 15, "is_online": False},
    "label_unprinted": {
        "is_carton_closed": True,
        "carton_code": LONG_CODE,
        "is_label_unprinted": True,
        "printer_error": f"Label not printed for {LONG_CODE}",
    },
    "three_accepted": {
        "verdict": "too_light",
        "delta_g": 350,
        "weight_g": 4150,
        "pack_count": 3,
        "pack_weights_g": [4512, 4498, 4507],
        "total_weight_g": 13517,
        "config_age_s": 3599,
        "sync_pending": 120,
        "sync_failed": 15,
        "is_online": False,
    },
    "full_heavy_packs": {
        "verdict": "carton_full",
        "pack_count": 10,
        "pack_weights_g": [14999] * 10,
        "total_weight_g": 149990,
        "printer_error": "Printer is not responding",
    },
    "twenty_packs_full": {
        "verdict": "carton_full",
        "pack_count": 20,
        "packs_per_carton": 20,
        "pack_weights_g": [14999] * 20,
        "total_weight_g": 299980,
        "items_per_pack": 10000,
        "qty": 200000,
        "printer_error": "Printer is not responding",
        "sync_pending": 120,
        "sync_failed": 15,
        "is_online": False,
    },
    "twenty_packs_closed": {
        "is_carton_closed": True,
        "carton_code": LONG_CODE,
        "packs_per_carton": 20,
        "pack_weights_g": [14999] * 20,
        "total_weight_g": 299980,
        "items_per_pack": 10000,
        "qty": 200000,
    },
    "twelve_packs_packing": {
        "verdict": "in_range",
        "hold_remaining_ms": 900,
        "weight_g": 14999,
        "pack_count": 11,
        "packs_per_carton": 12,
        "pack_weights_g": [14999] * 11,
        "total_weight_g": 164989,
        "items_per_pack": 10000,
        "qty": 110000,
    },
}


@pytest.fixture
def wide_window(qtbot, client, monkeypatch):
    monkeypatch.setattr(theme, "FONT_SCALE", 1.3)
    operator_window = OperatorWindow(client)
    qtbot.addWidget(operator_window)
    operator_window.resize(800, 480)
    operator_window.show()
    return operator_window


def assert_fits(window, qtbot):
    window.layout().activate()
    qtbot.wait(20)
    bounds = window.rect()
    assert window.minimumSizeHint().width() <= bounds.width()
    assert window.minimumSizeHint().height() <= bounds.height()
    for widget in window.findChildren(QWidget):
        if not widget.isVisible() or widget.window() is not window:
            continue
        top_left = widget.mapTo(window, widget.rect().topLeft())
        assert bounds.contains(top_left), widget
        assert bounds.contains(widget.mapTo(window, widget.rect().bottomRight())), widget
    for label in window.findChildren(QLabel):
        if label.isVisible() and label.text():
            if not label.wordWrap():
                assert label.sizeHint().width() <= bounds.width(), label.text()
            assert label.heightForWidth(label.width()) <= label.height(), label.text()


@pytest.mark.parametrize("name", FIT_STATES)
def test_every_state_fits_the_display_with_wide_fonts(wide_window, client, qtbot, name):
    show(
        client,
        item_name="Premium Extra Long Grain Aged Basmati Rice 4.5 kg Family Pack",
        **FIT_STATES[name],
    )
    assert_fits(wide_window, qtbot)


def test_confirmation_fits_the_display_with_wide_fonts(wide_window, client, qtbot):
    show(client, pack_count=10, packs_per_carton=10, verdict="empty")
    wide_window.void_button.click()
    assert wide_window.confirmation_overlay.isVisible()
    assert_fits(wide_window, qtbot)


UNPRINTED = {"is_carton_closed": True, "carton_code": "CTN-1", "is_label_unprinted": True,
             "printer_error": "Label not printed for CTN-1"}


def test_skip_label_is_offered_only_while_a_label_is_unprinted(window, client):
    show(client, is_carton_closed=True, carton_code="CTN-1")
    assert not window.skip_label_button.isVisibleTo(window.side_panel)
    show(client, printer_error="Out of paper", is_carton_closed=True, carton_code="CTN-1")
    assert not window.skip_label_button.isVisibleTo(window.side_panel)
    show(client, **UNPRINTED)

    assert window.skip_label_button.isVisibleTo(window.side_panel)
    assert window.skip_label_button.isEnabled()
    assert window.reprint_button.isVisibleTo(window.side_panel)


def test_skipping_a_label_needs_two_confirmations_naming_the_carton(window, client):
    show(client, **UNPRINTED)
    window.skip_label_button.click()

    assert "CTN-1" in window.confirmation_text.text()
    window.confirm_button.click()
    assert client.commands == []
    assert window.confirmation_overlay.isVisible()
    assert "NO label" in window.confirmation_text.text()
    assert "CTN-1" in window.confirmation_text.text()
    window.confirm_button.click()

    assert client.payloads == [{"cmd": "skip_label", "reason": SKIP_REASON}]
    assert not window.confirmation_overlay.isVisible()


def test_cancelling_the_second_confirmation_sends_nothing(window, client):
    show(client, **UNPRINTED)
    window.skip_label_button.click()
    window.confirm_button.click()
    window.cancel_button.click()

    assert client.commands == []
    assert not window.confirmation_overlay.isVisible()
    window.skip_label_button.click()
    assert "NO label" not in window.confirmation_text.text()


def test_confirmation_closes_if_the_label_gets_printed_meanwhile(window, client):
    show(client, **UNPRINTED)
    window.skip_label_button.click()
    show(client, is_carton_closed=True, carton_code="CTN-1")

    assert not window.confirmation_overlay.isVisible()


def test_a_label_failure_is_worded_once(window, client):
    show(client, **UNPRINTED)
    text = window.status_label.text()
    assert text.count("Label not printed") == 1
    assert text == "Label not printed for CTN-1 - tap Print label"
    show(client, is_carton_closed=True, carton_code="CTN-1", printer_error="Out of paper")

    assert window.status_label.text() == "Label not printed (Out of paper) - tap Reprint label"


def test_a_label_in_progress_is_not_reported_as_printed(window, client):
    show(client, is_carton_closed=True, carton_code="CTN-1",
         message="Printing the label for CTN-1...")

    assert window.status_label.text() == "Printing the label for CTN-1..."


def test_screen_shows_station_not_responding_when_no_state_arrives(window, client, qtbot):
    window.stale_milliseconds = 80
    show(client, pack_count=4)
    assert not window.stale_overlay.isVisible()

    qtbot.waitUntil(window.stale_overlay.isVisible, timeout=2000)
    assert "Station not responding" in window.stale_text.text()
    for button in (window.void_button, window.reprint_button,
                   window.skip_label_button):
        assert not button.isEnabled()
    show(client, pack_count=4)

    assert not window.stale_overlay.isVisible()


def test_stale_overlay_waits_for_a_first_state_and_yields_to_the_connecting_screen(
    window, client, qtbot
):
    window.stale_milliseconds = 50
    qtbot.wait(150)
    assert not window.stale_overlay.isVisible()
    show(client)
    qtbot.waitUntil(window.stale_overlay.isVisible, timeout=2000)
    client.connection_changed.emit(False)

    assert not window.stale_overlay.isVisible()
    assert window.connecting_overlay.isVisible()


@pytest.mark.parametrize("steps", [1, 2])
def test_skip_confirmations_fit_the_display_with_wide_fonts(wide_window, client, qtbot, steps):
    show(client, **{**UNPRINTED, "carton_code": LONG_CODE})
    wide_window.skip_label_button.click()
    for _ in range(steps - 1):
        wide_window.confirm_button.click()
    assert wide_window.confirmation_overlay.isVisible()
    assert_fits(wide_window, qtbot)


WEIGHTS = [4512, 4498, 4507]
PACKING = {"verdict": "too_light", "delta_g": 350, "weight_g": 4150, "pack_count": 3,
           "pack_weights_g": WEIGHTS, "total_weight_g": sum(WEIGHTS), "qty": 3}
REFRESH_FAILED = "Config not refreshed - using the saved config"


@pytest.fixture
def large_window(qtbot, client):
    operator_window = OperatorWindow(client)
    qtbot.addWidget(operator_window)
    operator_window.resize(1024, 600)
    operator_window.show()
    return operator_window


def test_packet_table_lists_accepted_waiting_and_later_slots(qtbot):
    table = PacketTable()
    qtbot.addWidget(table)
    table.set_packs(WEIGHTS, 10, WAITING_TEXT)

    assert table.row_texts() == [
        ["1", "4.512 kg", "✓"],
        ["2", "4.498 kg", "✓"],
        ["3", "4.507 kg", "✓"],
        ["4", "Waiting for stable in-range weight"],
        *[[str(number), "-"] for number in range(5, 11)],
    ]
    assert table.count_footer.text() == "Total packets: 3 / 10"
    assert table.weight_footer.text() == "Total weight: 13.517 kg"


def test_a_full_carton_has_no_waiting_slot(qtbot):
    table = PacketTable(compact=True)
    qtbot.addWidget(table)
    table.set_packs([4500] * 10, 10, WAITING_TEXT)

    assert table.slot_states() == ["accepted"] * 10
    assert table.count_footer.text() == "Total packets: 10 / 10"
    assert table.weight_footer.text() == "Total weight: 45.000 kg"


def test_large_display_shows_the_packet_table_beside_the_weight(large_window, client, qtbot):
    show(client, **PACKING)
    qtbot.wait(20)

    assert large_window.packet_table.isVisible()
    assert not large_window.packet_strip.isVisible()
    weight = large_window.weight_label.geometry()
    table = large_window.packet_table.geometry()
    assert table.left() >= weight.right()
    assert large_window.packet_table.row_texts()[3] == ["4", WAITING_TEXT]
    assert large_window.weight_label.font().pointSizeF() > theme.font(60).pointSizeF()


def test_small_display_shows_a_compact_strip_with_every_slot(window, client, qtbot):
    show(client, **PACKING)
    qtbot.wait(20)

    assert window.packet_strip.isVisible()
    assert not window.packet_table.isVisible()
    assert window.packet_strip.slot_states() == ["accepted"] * 3 + ["waiting"] + ["later"] * 6
    chips = window.packet_strip.chips
    assert len(chips) == 10
    assert all(chip.isVisible() for chip in chips)
    assert window.packet_strip.count_footer.text() == "Total packets: 3 / 10 - 3 pieces"


def test_the_layout_follows_the_window_width(window, client, qtbot):
    show(client, **PACKING)
    window.resize(1024, 600)
    qtbot.wait(20)
    assert window.packet_table.isVisible()
    window.resize(800, 480)
    qtbot.wait(20)

    assert window.packet_strip.isVisible()
    assert not window.packet_table.isVisible()


def test_packet_totals_follow_the_state(window, client):
    show(client, **PACKING)
    show(client, verdict="accepted", pack_count=4, pack_weights_g=[*WEIGHTS, 4501],
         total_weight_g=sum(WEIGHTS) + 4501, items_per_pack=100, qty=400)

    for packets in (window.packet_strip, window.packet_table):
        assert packets.count_footer.text() == "Total packets: 4 / 10 - 400 pieces"
        assert packets.weight_footer.text() == "Total weight: 18.018 kg"


def test_a_closed_carton_lists_its_packs_without_a_waiting_slot(window, client):
    show(client, is_carton_closed=True, carton_code="CTN-1", pack_weights_g=[4500] * 10,
         total_weight_g=45000, items_per_pack=100, qty=1000)

    assert window.packet_strip.slot_states() == ["accepted"] * 10
    assert window.packet_strip.count_footer.text() == "Total packets: 10 / 10 - 1000 pieces"
    assert window.count_label.text() == "10 packs - 1000 pieces"
    assert "Carton closed: 10 packs - 1000 pieces" in window.status_label.text()


def test_device_icons_show_scale_and_printer_faults(window, client):
    show(client)
    assert not window.scale_icon.is_fault
    assert not window.printer_icon.is_fault
    show(client, verdict="scale_unavailable", weight_g=None)
    assert window.scale_icon.is_fault
    assert not window.printer_icon.is_fault
    show(client, printer_error="Printer is not responding")

    assert window.printer_icon.is_fault
    assert not window.scale_icon.is_fault
    assert window.printer_icon.colour() == theme.ICON_FAULT
    assert window.scale_icon.colour() == theme.ICON_OK


def test_sync_label_sits_in_the_top_bar(window, client):
    show(client, sync_pending=3, sync_failed=1, is_online=False)

    assert window.sync_label.text() == "Offline  |  3 waiting to sync  |  1 need attention"
    assert window.top_bar.isAncestorOf(window.sync_label)


@pytest.mark.parametrize(("age", "text"), [
    (None, "Config never updated"),
    (20, "Config updated just now"),
    (600, "Config updated 10 min ago"),
    (7300, "Config updated 2 h ago"),
    (200000, "Config updated 2 days ago"),
])
def test_config_age_is_shown(window, client, age, text):
    show(client, config_age_s=age)

    assert window.config_label.text() == text


def test_refresh_button_sends_refresh_config(window, client):
    show(client, verdict="scale_unavailable", weight_g=None)
    assert window.refresh_button.isVisible()
    assert window.refresh_button.isEnabled()
    assert window.refresh_button.minimumHeight() >= 44
    window.refresh_button.click()

    assert client.commands == ["refresh_config"]
    assert not window.refresh_button.isEnabled()
    assert window.refresh_button.text() == "Refreshing..."


def test_refresh_success_brings_the_button_back_without_a_notice(window, client, qtbot):
    show(client, config_age_s=600)
    window.refresh_button.click()
    client.reply_received.emit({"ok": True, "refreshed": True})
    show(client, config_age_s=0)
    qtbot.wait(window.busy_milliseconds + 50)

    assert window.refresh_button.isEnabled()
    assert window.refresh_button.text() == "Refresh"
    assert window.config_label.text() == "Config updated just now"
    assert window.notice_label.text() == ""


def test_refresh_that_fails_shows_a_notice_and_keeps_the_age(window, client):
    show(client, config_age_s=600)
    window.refresh_button.click()
    client.reply_received.emit({"ok": True, "refreshed": False})

    assert window.notice_label.text() == REFRESH_FAILED
    assert window.config_label.text() == "Config updated 10 min ago"
    assert window.refresh_button.text() == "Refresh"


def test_refresh_refused_by_the_station_shows_a_notice(window, client):
    show(client)
    window.refresh_button.click()
    client.command_failed.emit("Unknown command: refresh_config")
    client.reply_received.emit({"ok": False, "error": "Unknown command: refresh_config"})

    assert window.notice_label.text().startswith("Config not refreshed")
    assert window.refresh_button.text() == "Refresh"


def test_other_replies_do_not_end_a_refresh(window, client):
    show(client)
    window.refresh_button.click()
    client.reply_received.emit({"ok": True})

    assert window.refresh_button.text() == "Refreshing..."


def test_a_lost_connection_ends_a_refresh(window, client):
    show(client)
    window.refresh_button.click()
    client.connection_changed.emit(False)

    assert window.refresh_button.text() == "Refresh"


def test_client_reports_every_reply(qtbot):
    path = socket_directory() / "s.sock"
    server = IpcServer(path, lambda request: {"ok": True, "refreshed": True})
    server.start()
    client = StationClient(path)
    replies = []
    client.reply_received.connect(replies.append)
    client.start()
    try:
        qtbot.waitUntil(lambda: client.send_command("refresh_config"), timeout=3000)
        qtbot.waitUntil(lambda: bool(replies), timeout=3000)
        assert replies[0] == {"ok": True, "refreshed": True}
    finally:
        client.stop()
        server.stop()


@pytest.mark.parametrize("name", FIT_STATES)
def test_every_state_fits_a_large_display_with_wide_fonts(wide_window, client, qtbot, name):
    wide_window.resize(1024, 600)
    show(
        client,
        item_name="Premium Extra Long Grain Aged Basmati Rice 4.5 kg Family Pack",
        **FIT_STATES[name],
    )
    assert wide_window.packet_table.isVisible()
    assert_fits(wide_window, qtbot)


def test_chip_and_cell_text_is_never_clipped_with_wide_fonts(wide_window, client, qtbot):
    show(client, **FIT_STATES["full_heavy_packs"])
    assert_text_fits(wide_window, qtbot, wide_window.packet_strip)
    assert_text_fits(wide_window, qtbot, wide_window.top_bar)
    wide_window.resize(1024, 600)
    show(client, **FIT_STATES["three_accepted"])
    assert_text_fits(wide_window, qtbot, wide_window.packet_table)
    assert_text_fits(wide_window, qtbot, wide_window.top_bar)


def assert_text_fits(window, qtbot, container):
    window.layout().activate()
    qtbot.wait(20)
    for label in container.findChildren(QLabel):
        if label.isVisible() and label.text() and not label.wordWrap():
            width = max(QFontMetrics(label.font()).horizontalAdvance(line)
                        for line in label.text().split("\n"))
            assert width <= label.contentsRect().width(), label.text()


@pytest.mark.parametrize("name", ["three_accepted", "carton_full", "closed"])
def test_a_refresh_failure_notice_fits_with_wide_fonts(wide_window, client, qtbot, name):
    settle(wide_window, client, **FIT_STATES[name])
    wide_window.refresh_button.click()
    client.reply_received.emit({"ok": True, "refreshed": False})
    show(client, **FIT_STATES[name])

    assert wide_window.notice_label.text() == REFRESH_FAILED
    assert_fits(wide_window, qtbot)


@pytest.mark.parametrize("name", ["twenty_packs_full", "twenty_packs_closed"])
def test_more_than_ten_packs_wrap_to_a_second_chip_row_that_fits(wide_window, client, qtbot, name):
    show(client, item_name="Premium Extra Long Grain Aged Basmati Rice 4.5 kg Family Pack",
         **FIT_STATES[name])
    strip = wide_window.packet_strip
    assert_fits(wide_window, qtbot)
    assert len(strip.chips) == 20 and all(chip.isVisible() for chip in strip.chips)
    rows = sorted({chip.mapTo(wide_window, chip.rect().topLeft()).y() for chip in strip.chips})
    assert len(rows) == 2
    assert_text_fits(wide_window, qtbot, strip)
    assert "200000 pieces" in strip.count_footer.text()


BOX = {"expected_g": 10350, "tolerance_g": 50, "net_g": 10000, "packing_g": 350,
       "steady_g": None, "waiting_since": "10:15", "is_partial": False}
STILL_WRONG = "Still wrong after checking? A supervisor can accept the box"


def show_box(client, **changes):
    box = {**BOX, **changes.pop("box", {})}
    show(client, pack_count=10, pack_weights_g=[1000] * 10, total_weight_g=10000, box=box,
         **changes)


def test_hold_countdown_shows_whole_seconds_and_a_filling_bar(window, client):
    show(client, verdict="in_range", weight_g=1000, pack_count=3, hold_remaining_ms=6200,
         hold_total_ms=10000)

    assert window.status_label.text() == "In range - hold steady 7 s"
    assert window.hold_bar.isVisible()
    assert window.hold_bar.height() == 10
    assert (window.hold_bar.minimum(), window.hold_bar.maximum()) == (0, 10000)
    assert window.hold_bar.value() == 3800


def test_hold_bar_hides_when_the_reading_leaves_the_window(window, client):
    show(client, verdict="in_range", weight_g=1000, hold_remaining_ms=6200, hold_total_ms=10000)
    assert window.hold_bar.isVisible()

    show(client, verdict="too_light", weight_g=900, delta_g=100)

    assert not window.hold_bar.isVisible()


def test_hold_bar_needs_a_hold_length(window, client):
    show(client, verdict="in_range", weight_g=1000, hold_remaining_ms=500, hold_total_ms=0)

    assert not window.hold_bar.isVisible()


@pytest.mark.parametrize(
    ("verdict", "changes", "text", "colour"),
    [
        ("box_clear", {},
         "Carton complete - clear the scale, close the box, then put the box on the scale",
         theme.BLUE),
        ("box_empty", {"weight_g": 0}, "Put the closed box on the scale", theme.GREY),
        ("box_too_light", {"delta_g": 120, "weight_g": 10230},
         "Box too light by 120 g - check the box and weigh again", theme.AMBER),
        ("box_too_heavy", {"delta_g": -130, "weight_g": 10480},
         "Box too heavy by 130 g - check the box and weigh again", theme.RED),
        ("box_in_range", {"weight_g": 10350, "hold_remaining_ms": 1200, "hold_total_ms": 3000},
         "Box OK - hold steady 2 s", theme.GREEN),
        ("box_accepted", {"weight_g": 10350}, "", theme.GREEN),
    ],
)
def test_box_step_texts(window, client, verdict, changes, text, colour):
    show_box(client, verdict=verdict, **changes)

    assert window.status_label.text() == text
    assert window.background == colour


def test_a_steady_wrong_box_points_to_the_supervisor(window, client):
    show_box(client, verdict="box_too_light", delta_g=120, weight_g=10230,
             box={"steady_g": 10230})

    assert window.status_label.text() == (
        f"Box too light by 120 g - check the box and weigh again\n{STILL_WRONG}"
    )
    show_box(client, verdict="box_too_light", delta_g=120, weight_g=10230)
    assert STILL_WRONG not in window.status_label.text()


def test_box_range_line_shows_expected_net_and_packing(window, client):
    show_box(client, verdict="box_empty", weight_g=0)

    assert window.range_label.text() == (
        "Box 10.350 kg = packs 10.000 kg + packing 350 g   (accept 10.300 kg - 10.400 kg)"
        "   waiting since 10:15"
    )
    show_box(client, verdict="box_empty", weight_g=0, box={"is_partial": True})
    assert window.range_label.text().endswith("   PARTIAL   waiting since 10:15")


@pytest.mark.parametrize("verdict", ["box_clear", "box_empty", "box_too_light", "box_in_range"])
def test_no_close_or_print_button_during_the_box_step(window, client, verdict):
    show_box(client, verdict=verdict, weight_g=10300, delta_g=50, hold_total_ms=3000)

    for button in (window.close_early_button, window.reprint_button):
        assert not button.isVisible(), button.text()


def test_void_stays_on_in_the_box_step_while_the_scale_is_unavailable(window, client):
    show_box(client, verdict="scale_unavailable", weight_g=None,
             message="box weigh waits for the scale - carton kept with 10 packs")

    assert window.void_button.isVisibleTo(window.side_panel)
    assert window.void_button.isEnabled()
    assert not window.accept_box_button.isVisibleTo(window.side_panel)
    assert window.range_label.text() == (
        "Box waiting since 10:15 - only Void carton works until the scale is connected again"
    )
    window.void_button.click()
    assert window.confirmation_overlay.isVisible()


def test_void_stays_off_during_a_scale_fault_while_packing(window, client):
    show(client, verdict="scale_unavailable", weight_g=None, pack_count=3)

    assert not window.void_button.isEnabled()


def test_the_box_step_shows_since_when_the_box_waits(window, client):
    show_box(client, verdict="box_empty", weight_g=0)

    assert window.range_label.text().endswith("   waiting since 10:15")
    show_box(client, verdict="box_empty", weight_g=0, box={"waiting_since": None})
    assert "waiting since" not in window.range_label.text()


def test_close_early_stays_beside_a_full_carton_without_box_weigh(window, client, monkeypatch):
    monkeypatch.setattr("packstation.ui.app.SHOW_CLOSE_EARLY", True)
    settle(window, client, verdict="carton_full", pack_count=10)

    assert client.commands == ["close_carton"]
    assert window.close_early_button.isVisibleTo(window.side_panel)


def test_closed_text_after_a_box_weigh(window, client):
    show(client, is_carton_closed=True, carton_code="CTN-1", pack_count=0,
         pack_weights_g=[1000] * 10, label_job={"id": "a-1", "kind": "close", "phase": "printed",
                                                "code": "CTN-1", "box_weighed": True})

    text = window.status_label.text()
    assert text.endswith("Take the box off the scale, then start the next carton")
    assert "Remove the last pack" not in text


def test_closed_text_without_a_box_weigh_is_unchanged(window, client):
    show(client, is_carton_closed=True, carton_code="CTN-1",
         label_job={"id": "a-1", "kind": "close", "phase": "printed", "code": "CTN-1",
                    "box_weighed": False})

    assert "Remove the last pack, then start the next carton" in window.status_label.text()


BOX_FIT_STATES = {
    "box_clear": {"verdict": "box_clear", "weight_g": 10350},
    "box_steady_wrong": {"verdict": "box_too_heavy", "delta_g": -1130, "weight_g": 11480,
                         "box": {"steady_g": 11480, "is_partial": True}},
    "box_in_range": {"verdict": "box_in_range", "weight_g": 10350, "hold_remaining_ms": 2100,
                     "hold_total_ms": 3000},
    "box_scale_unavailable": {"verdict": "scale_unavailable", "weight_g": None,
                              "message": "box weigh waits for the scale - carton kept with 10 packs"},
}


@pytest.mark.parametrize("name", BOX_FIT_STATES)
def test_box_step_fits_the_display_with_wide_fonts(wide_window, client, qtbot, name):
    show_box(client, item_name="Premium Extra Long Grain Aged Basmati Rice 4.5 kg Family Pack",
             **BOX_FIT_STATES[name])
    assert_fits(wide_window, qtbot)


# --- supervisor-only actions and the box override (Task 13) ------------------------------------

TILES = [{"id": "OP-ASHA", "name": "Asha Kumar", "supervisor": False},
         {"id": "OP-MEERA", "name": "Meera Iyer", "supervisor": True}]
ASHA = {"id": "OP-ASHA", "name": "Asha Kumar", "role": "Operator"}
MEERA = {"id": "OP-MEERA", "name": "Meera Iyer", "role": "Supervisor"}
OPERATOR = {"login_required": True, "operators": TILES, "operator": ASHA}
SUPERVISOR = {**OPERATOR, "operator": MEERA}
OVERRIDE_TEXT = ("Accept this box at 10.480 kg?\nExpected 10.350 kg - the box is 130 g heavy."
                 "\nThe label will print 10.480 kg.")


def confirm_as_meera(window):
    overlay = window.supervisor_overlay
    next(b for b in overlay.panel.tiles.buttons if b.operator_id == "OP-MEERA").click()
    for digit in "975310":
        overlay.panel.pad.digit_buttons[int(digit)].click()
    overlay.panel.pad.ok_button.click()


def show_heavy_box(client, **changes):
    show_box(client, verdict="box_too_heavy", delta_g=-130, weight_g=10480,
             box={"steady_g": 10480}, **changes)


def test_accept_box_appears_only_for_a_steady_out_of_range_box(window, client):
    show_box(client, verdict="box_too_heavy", delta_g=-130, weight_g=10480)
    assert not window.accept_box_button.isVisibleTo(window.side_panel)

    show_heavy_box(client)
    assert window.accept_box_button.isVisibleTo(window.side_panel)
    assert window.accept_box_button.isEnabled()
    assert window.accept_box_button.text() == "Accept box (supervisor)"

    show_box(client, verdict="box_in_range", weight_g=10350, hold_remaining_ms=900,
             hold_total_ms=3000)
    assert not window.accept_box_button.isVisibleTo(window.side_panel)
    show(client, verdict="too_heavy", delta_g=-30, weight_g=4630, pack_count=3)
    assert not window.accept_box_button.isVisibleTo(window.side_panel)


def test_override_asks_reason_then_supervisor_then_sends_the_reading(window, client):
    show_heavy_box(client, **OPERATOR)
    window.accept_box_button.click()

    assert window.reason_overlay.isVisible()
    assert [button.text() for button in window.reason_buttons] == list(OVERRIDE_REASONS)
    window.reason_buttons[2].click()
    assert not window.reason_overlay.isVisible()
    assert window.confirmation_overlay.isVisible()
    assert window.confirmation_text.text() == OVERRIDE_TEXT
    window.confirm_button.click()

    assert window.supervisor_overlay.isVisible()
    assert "accept_box" not in client.commands
    confirm_as_meera(window)
    assert client.payloads[-1] == {"cmd": "accept_box", "reason": "Packs re-checked by hand",
                                   "weight_g": 10480, "supervisor_id": "OP-MEERA",
                                   "supervisor_pin": "975310"}
    assert not window.supervisor_overlay.isVisible()

    client.command_failed.emit(BOX_CHANGED)
    show_heavy_box(client, **OPERATOR)
    assert window.notice_label.text() == BOX_CHANGED


@pytest.mark.parametrize("login", [SUPERVISOR, {}], ids=["supervisor", "login_off"])
def test_a_logged_in_supervisor_overrides_without_a_pin(window, client, login):
    show_heavy_box(client, **login)
    window.accept_box_button.click()
    window.reason_buttons[0].click()
    window.confirm_button.click()

    assert not window.supervisor_overlay.isVisible()
    assert client.payloads == [{"cmd": "accept_box", "reason": OVERRIDE_REASONS[0],
                                "weight_g": 10480}]


def test_a_light_box_override_says_light(window, client):
    show_box(client, verdict="box_too_light", delta_g=120, weight_g=10230,
             box={"steady_g": 10230})
    window.accept_box_button.click()
    window.reason_buttons[1].click()

    assert window.confirmation_text.text() == (
        "Accept this box at 10.230 kg?\nExpected 10.350 kg - the box is 120 g light."
        "\nThe label will print 10.230 kg.")


@pytest.mark.parametrize("steady_g", [10400, 10350], ids=["window_edge", "no_difference"])
def test_an_override_of_a_box_inside_its_window_says_it_is_at_the_edge(window, client, steady_g):
    """A steady reading that keeps crossing the window edge offers the override in the window."""
    show_box(client, verdict="box_in_range", weight_g=steady_g, hold_remaining_ms=900,
             hold_total_ms=3000, box={"steady_g": steady_g})
    assert window.accept_box_button.isVisibleTo(window.side_panel)
    window.accept_box_button.click()
    window.reason_buttons[2].click()

    weight = f"{steady_g / 1000:.3f} kg"
    assert window.confirmation_text.text() == (
        f"Accept this box at {weight}?\nExpected 10.350 kg"
        " - the box is at the edge of the accepted range."
        f"\nThe label will print {weight}.")


def test_cancel_on_the_reasons_sends_nothing(window, client):
    show_heavy_box(client)
    window.accept_box_button.click()
    window.reason_cancel_button.click()

    assert not window.reason_overlay.isVisible()
    assert not window.confirmation_overlay.isVisible()
    assert client.commands == []


def test_the_override_closes_when_the_box_step_ends(window, client):
    show_heavy_box(client)
    window.accept_box_button.click()
    show(client, is_carton_closed=True, carton_code="CTN-1")

    assert not window.reason_overlay.isVisible()
    assert "no longer available" in window.notice_label.text()


def test_the_override_confirmation_keeps_the_last_steady_reading(window, client):
    show_heavy_box(client)
    window.accept_box_button.click()
    window.reason_buttons[0].click()
    show_box(client, verdict="box_too_heavy", delta_g=-140, weight_g=10490)
    assert window.confirmation_text.text() == OVERRIDE_TEXT
    window.confirm_button.click()

    assert client.payloads[-1]["weight_g"] == 10480


@pytest.mark.parametrize(
    ("button", "payload"),
    [("close_early_button", {"cmd": "close_partial"}),
     ("void_button", {"cmd": "void", "reason": VOID_REASON})],
)
def test_close_early_and_void_ask_a_supervisor(window, client, button, payload):
    show(client, pack_count=4, **OPERATOR)
    assert window.close_early_button.text() == "Close early (supervisor)"
    assert window.void_button.text() == "Void carton (supervisor)"
    getattr(window, button).click()
    window.confirm_button.click()

    assert window.supervisor_overlay.isVisible()
    assert payload["cmd"] not in client.commands
    confirm_as_meera(window)
    assert client.payloads[-1] == {**payload, "supervisor_id": "OP-MEERA",
                                   "supervisor_pin": "975310"}


def test_a_logged_in_supervisor_closes_early_without_a_pin(window, client):
    show(client, pack_count=4, **SUPERVISOR)
    window.close_early_button.click()
    window.confirm_button.click()

    assert not window.supervisor_overlay.isVisible()
    assert client.payloads == [{"cmd": "close_partial"}]


def test_reprint_of_a_printed_label_asks_a_supervisor_but_print_label_does_not(
    window, client, qtbot
):
    window.busy_milliseconds = 20
    show(client, **UNPRINTED, **OPERATOR)
    assert window.reprint_button.text() == "Print label"
    window.reprint_button.click()
    assert client.payloads == [{"cmd": "reprint"}]
    assert not window.supervisor_overlay.isVisible()

    show(client, is_carton_closed=True, carton_code="CTN-1", can_reprint=True, **OPERATOR)
    qtbot.waitUntil(window.reprint_button.isEnabled, timeout=2000)
    assert window.reprint_button.text() == "Reprint label (supervisor)"
    window.reprint_button.click()
    assert window.supervisor_overlay.isVisible()
    assert client.commands == ["reprint"]
    confirm_as_meera(window)
    assert client.payloads[-1] == {"cmd": "reprint", "supervisor_id": "OP-MEERA",
                                   "supervisor_pin": "975310"}


def test_a_label_still_printing_is_not_a_reprint(window, client):
    show(client, is_carton_closed=True, carton_code="CTN-1", **OPERATOR,
         label_job={"id": "a-1", "kind": "close", "phase": "printing", "code": "CTN-1"})

    assert window.reprint_button.text() == "Print label"


def test_operator_fault_lines_say_call_a_supervisor(window, client):
    show(client, verdict="scale_unavailable", weight_g=None, **OPERATOR)
    assert window.status_label.text() == "Scale not connected - call a supervisor"
    show(client, verdict="scale_unavailable", weight_g=None, message="Serial port lost",
         **OPERATOR)
    assert window.status_label.text() == "Scale not connected - Serial port lost - call a supervisor"
    show(client, **UNPRINTED, **OPERATOR)
    assert window.status_label.text() == (
        "Label not printed for CTN-1 - tap Print label or call a supervisor")
    show(client, is_carton_closed=True, carton_code="CTN-1", printer_error="Out of paper",
         **OPERATOR)
    assert window.status_label.text() == "Label not printed (Out of paper) - call a supervisor"


def test_the_override_dialogs_fit_with_wide_fonts(wide_window, client, qtbot):
    show_box(client, verdict="box_too_heavy", delta_g=-1130, weight_g=11480,
             box={"steady_g": 11480}, **OPERATOR)
    wide_window.accept_box_button.click()
    assert_fits(wide_window, qtbot)
    assert_text_fits(wide_window, qtbot, wide_window.reason_overlay)
    for button in wide_window.reason_buttons + [wide_window.reason_cancel_button]:
        assert button.height() >= theme.TOUCH_HEIGHT
    wide_window.reason_buttons[3].click()
    assert_fits(wide_window, qtbot)
    wide_window.confirm_button.click()
    assert wide_window.supervisor_overlay.isVisible()
    assert_fits(wide_window, qtbot)


def test_supervisor_buttons_fit_with_wide_fonts(wide_window, client, qtbot):
    show(client, pack_count=4, verdict="too_light", delta_g=350, weight_g=4150, **OPERATOR)
    assert_fits(wide_window, qtbot)
    show_box(client, verdict="box_too_heavy", delta_g=-1130, weight_g=11480,
             box={"steady_g": 11480}, **OPERATOR)
    assert_fits(wide_window, qtbot)


@pytest.mark.parametrize("button", ["close_early_button", "void_button", "reprint_button"])
def test_supervisor_prompts_fit_with_wide_fonts(wide_window, client, qtbot, button):
    if button == "reprint_button":
        show(client, is_carton_closed=True, carton_code=LONG_CODE, can_reprint=True, **OPERATOR)
    else:
        show(client, pack_count=4, carton_code=LONG_CODE, **OPERATOR)
    getattr(wide_window, button).click()
    if wide_window.confirmation_overlay.isVisible():
        wide_window.confirm_button.click()
    assert wide_window.supervisor_overlay.isVisible()
    assert_fits(wide_window, qtbot)


def test_a_skipped_label_prompt_fits_with_wide_fonts(wide_window, client, qtbot):
    show(client, **{**UNPRINTED, "carton_code": LONG_CODE}, **OPERATOR)
    wide_window.skip_label_button.click()
    wide_window.confirm_button.click()
    wide_window.confirm_button.click()
    assert wide_window.supervisor_overlay.isVisible()
    assert_fits(wide_window, qtbot)


def assert_button_text_fits(button):
    """The text as drawn (one or two lines) fits the button."""
    shown = QPushButton.text(button).split("\n")
    metrics = QFontMetrics(button.font())
    assert max(metrics.horizontalAdvance(line) for line in shown) <= button.width() - 24, shown
    assert metrics.lineSpacing() * len(shown) <= button.height(), shown


def test_the_reprint_button_text_is_fitted_when_it_changes(wide_window, client, qtbot):
    show(client, **{**UNPRINTED, "carton_code": LONG_CODE}, **OPERATOR)
    assert_fits(wide_window, qtbot)
    show(client, is_carton_closed=True, carton_code=LONG_CODE, can_reprint=True, **OPERATOR)
    button = wide_window.reprint_button
    assert button.text() == "Reprint label (supervisor)"
    assert_fits(wide_window, qtbot)
    assert_button_text_fits(button)


@pytest.mark.parametrize("name", ["closed", "full_heavy_packs", "three_accepted"])
def test_supervisor_button_texts_fit_with_wide_fonts(wide_window, client, qtbot, name):
    show(client, **FIT_STATES[name], **OPERATOR)
    assert_fits(wide_window, qtbot)
    for button in (wide_window.close_early_button, wide_window.void_button,
                   wide_window.reprint_button):
        if button.isVisible():
            assert_button_text_fits(button)
    show_heavy_box(client, **OPERATOR)
    assert_fits(wide_window, qtbot)
    assert_button_text_fits(wide_window.accept_box_button)


@pytest.mark.parametrize("changes, text", [
    ({"offline_since": None, "offline_s": None}, "Offline"),
    ({"offline_since": "14:20", "offline_s": 20}, "Offline since 14:20 (under 1 min)"),
    ({"offline_since": "14:20", "offline_s": 35 * 60}, "Offline since 14:20 (35 min)"),
    ({"offline_since": "14:20", "offline_s": 2 * 3600 + 300}, "Offline since 14:20 (2 h 5 min)"),
    ({"offline_since": "27 Dec 14:20", "offline_s": 3 * 86400}, "Offline since 27 Dec 14:20 (3 days)"),
])
def test_offline_indicator_says_how_long(changes, text):
    assert sync_text(replace(BASE_STATE, is_online=False, **changes)) == text


OFFERED = {"verdict": "too_heavy", "weight_g": 1025, "pack_count": 3, "allow_left": 2,
           "allow_weight_g": 1025, "roll_batch": "R-001"}


def test_the_allow_button_is_hidden_until_the_erp_turns_it_on(window, client):
    show(client, verdict="accepted", pack_count=3)

    assert not window.allow_button.isVisibleTo(window.side_panel)


def test_the_allow_button_shows_what_is_left_and_why_it_is_off(window, client):
    show(client, **{**OFFERED, "allow_weight_g": None})
    assert window.allow_button.text() == "Allow weight (2 left)"
    assert not window.allow_button.isEnabled()

    show(client, **{**OFFERED, "roll_batch": None, "allow_weight_g": None})
    assert window.allow_button.text() == "Allow weight (no roll open)"


def test_allowing_a_weight_asks_why_confirms_and_sends_it(window, client):
    show(client, **OFFERED)
    window.allow_button.click()
    assert window.reason_title.text() == "Why allow this weight?"
    window.reason_buttons[0].click()
    assert "Count this pack at 1.025 kg?" in window.confirmation_text.text()
    window.confirm_button.click()

    assert client.commands == ["allow_weight"]


def test_the_reprint_button_says_how_many_are_left(window, client):
    closed = {"is_carton_closed": True, "carton_code": "C1", "can_reprint": True}
    show(client, **closed, reprints_left=1)
    assert window.reprint_button.text() == "Reprint label (1 left)"
    assert window.reprint_button.isEnabled()

    show(client, **closed, reprints_left=0)
    assert not window.reprint_button.isEnabled()


def test_the_loose_count_weighs_packs_then_pieces_and_sends_both(window, client):
    show(client, verdict="empty", weight_g=0)
    window.loose_button.click()
    assert window.loose_overlay.isVisible()
    assert not window.loose_save_button.isEnabled()

    window.busy_timer.stop()
    show(client, verdict="empty", weight_g=350, loose_active=True)
    assert window.loose_title.text() == "Put the loose packs on the scale"
    window.loose_save_button.click()
    window.busy_timer.stop()
    show(client, verdict="empty", weight_g=0, loose_active=True)
    assert window.loose_title.text() == "Put the loose pieces on the scale"
    window.loose_none_button.click()

    assert client.commands[0] == "loose_begin"
    assert client.commands[-1] == "save_loose"
    assert not window.loose_overlay.isVisible()


def test_the_opening_loose_balance_is_shown_before_the_first_pack(window, client):
    show(client, verdict="empty", opening_loose={"packs_g": 350, "pieces_g": 40, "at": "29 Dec 19:55"})

    assert window.range_label.text() == "Opening loose (29 Dec 19:55): packs 350 g, pieces 40 g"
