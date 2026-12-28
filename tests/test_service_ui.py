import pytest
from PySide6.QtCore import QObject, Signal
from rig import FailingPrinter, Rig

from packstation.ui.app import OperatorWindow


class FakeClient(QObject):
    state_received = Signal(object)
    connection_changed = Signal(bool)
    command_failed = Signal(str)
    reply_received = Signal(dict)

    def __init__(self):
        super().__init__()
        self.service = None

    def send_command(self, name, **fields):
        self.reply_received.emit(self.service.handle_command({"cmd": name, **fields}))
        return True


class Screen:
    """The real service state rendered by the real operator window."""

    def __init__(self, qtbot, rig, client):
        self.rig = rig
        client.service = rig.service
        self.window = OperatorWindow(client)
        qtbot.addWidget(self.window)
        self.window.resize(800, 480)
        self.window.show()

    def look(self):
        self.window.show_state(self.rig.service.tick())
        return self.window.status_label.text()

    def put(self, grams):
        self.rig.scale.set_weight(grams)
        return self.look()


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def screen(qtbot, tmp_path, client):
    return Screen(qtbot, Rig(tmp_path), client)


def close_full_carton(screen):
    """A full carton closes by itself once the screen sees it."""
    screen.rig.weigh_packs(10)
    screen.put(1000)
    return screen.look()


def test_first_pack_after_a_close_gets_live_guidance(screen):
    assert "Carton closed" in close_full_carton(screen)
    assert "Place a pack" in screen.put(0)

    assert screen.put(650) == "Too light - add about 350 g"
    assert screen.window.count_label.text() == "0 packs - 0 pieces"
    assert "hold steady" in screen.put(1000)


def test_closed_screen_stays_while_the_pack_is_still_on_the_platform(screen):
    assert "Carton closed" in close_full_carton(screen)
    assert "Carton closed" in screen.put(1000)
    assert "Place a pack" in screen.put(0)


def test_first_pack_after_a_restart_gets_live_guidance(screen):
    close_full_carton(screen)
    screen.put(0)
    screen.rig.service = screen.rig.build_service()

    assert screen.put(650) == "Too light - add about 350 g"


def test_closed_screen_stays_while_a_label_is_unprinted(qtbot, tmp_path, client):
    printer = FailingPrinter()
    screen = Screen(qtbot, Rig(tmp_path, printer=printer), client)
    screen.rig.weigh_packs(10)
    screen.put(1000)
    screen.put(0)

    assert "Label not printed" in screen.put(650)
    assert screen.window.background == "#1f8a8a"


def test_closing_with_an_empty_platform_keeps_the_closed_screen_until_a_pack_arrives(screen):
    screen.rig.weigh_packs(10)
    screen.put(0)

    assert "Carton closed" in screen.look()
    assert screen.put(650) == "Too light - add about 350 g"


def test_reprint_stays_offered_after_the_closed_screen_ends(screen):
    close_full_carton(screen)
    screen.put(0)

    assert screen.window.reprint_button.isVisibleTo(screen.window.side_panel)
    screen.put(1000)
    screen.rig.service.tick()
    screen.rig.clock.advance(1.1)
    screen.rig.service.tick()
    screen.look()
    assert not screen.window.reprint_button.isVisibleTo(screen.window.side_panel)


def test_supervisor_skips_a_label_the_printer_cannot_print(qtbot, tmp_path, client):
    screen = Screen(qtbot, Rig(tmp_path, printer=FailingPrinter()), client)
    screen.rig.weigh_packs(10)
    screen.put(1000)
    screen.put(0)
    window = screen.window
    assert "Label not printed" in window.status_label.text()
    assert window.skip_label_button.isVisibleTo(window.side_panel)

    window.busy_timer.stop()  # the automatic close has finished
    screen.look()
    window.skip_label_button.click()
    window.confirm_button.click()
    window.confirm_button.click()

    assert screen.look() == "Place a pack on the scale"
    assert not window.skip_label_button.isVisibleTo(window.side_panel)
    stored = screen.rig.store.last_closed_carton()
    assert stored.label_skipped_reason == "Supervisor: label handled manually"
    assert screen.rig.weigh_pack().pack_count == 1
