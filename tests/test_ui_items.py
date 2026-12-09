"""Item picker on the operator screen (Task 16)."""

from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QScrollArea
from test_ui import BASE_STATE, FakeClient, assert_fits, assert_text_fits

from packstation.ui import theme
from packstation.ui.app import OperatorWindow, switch_text
from packstation.ui.items import elide_keeping_end

LONG_NAME = "Premium Extra Long Grain Aged Basmati Rice 4.5 kg Family Pack WWWW MMMM"


def entry(item, name, target=4500, tolerance=100, packs=10, per_pack=1):
    return {"item": item, "item_name": name, "target_g": target, "tolerance_g": tolerance,
            "packs_per_carton": packs, "items_per_pack": per_pack}


RICE = entry("RICE-4500", "Basmati 4.5 kg")
BEANS = entry("BEANS-1000", "Kidney Beans 1 kg", 1000, 20, 4, 12)
TWO_ITEMS = {"items": [RICE, BEANS], "active_item": "RICE-4500"}
MANY_ITEMS = {
    "items": [entry(f"CODE-{index:02}", f"{LONG_NAME} variant {index}", 4500 + index, 100)
              for index in range(14)],
    "active_item": "CODE-00",
    "item_name": f"{LONG_NAME} variant 0",
}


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


@pytest.fixture
def wide_window(qtbot, client, monkeypatch):
    monkeypatch.setattr(theme, "FONT_SCALE", 1.3)
    return make_window(qtbot, client)


def show(client, **changes):
    client.state_received.emit(replace(BASE_STATE, **changes))


def choice_for(window, item):
    return next(choice for choice in window.item_choices if choice.item == item)


def test_a_station_with_one_item_shows_no_picker(window, client):
    show(client, items=[RICE], active_item="RICE-4500")
    assert not window.item_button.isVisible()
    show(client)
    assert not window.item_button.isVisible()


def test_the_picker_shows_the_active_item_in_the_top_bar(window, client):
    show(client, **TWO_ITEMS)

    assert window.item_button.isVisible()
    assert window.item_button.isEnabled()
    assert window.item_button.name_text == "Basmati 4.5 kg"
    assert window.item_button.hint_text == "Change item"
    assert window.top_bar.isAncestorOf(window.item_button)


@pytest.mark.parametrize("reason", ["Finish the carton to switch", "Print the label to switch"])
def test_the_picker_is_disabled_with_a_short_reason(window, client, reason):
    show(client, item_switch_blocked=reason, pack_count=2, **TWO_ITEMS)

    assert window.item_button.isVisible()
    assert not window.item_button.isEnabled()
    assert window.item_button.hint_text == reason
    window.item_button.click()
    assert not window.item_overlay.isVisible()


def test_tapping_the_picker_lists_every_item_with_its_target(window, client):
    show(client, **TWO_ITEMS)
    window.item_button.click()

    assert window.item_overlay.isVisible()
    assert [choice.item for choice in window.item_choices] == ["RICE-4500", "BEANS-1000"]
    beans = choice_for(window, "BEANS-1000")
    assert beans.name_text == "Kidney Beans 1 kg"
    assert beans.detail_text == "Target 1.000 kg +- 0.020 - 4 packs of 12"
    assert choice_for(window, "RICE-4500").detail_text.startswith("Now packing - Target 4.500 kg")
    assert all(choice.height() >= theme.TOUCH_HEIGHT for choice in window.item_choices)
    assert client.commands == []


def test_choosing_an_item_asks_for_confirmation_then_sends_select_item(window, client):
    show(client, **TWO_ITEMS)
    window.item_button.click()
    choice_for(window, "BEANS-1000").click()

    assert not window.item_overlay.isVisible()
    assert window.confirmation_overlay.isVisible()
    assert window.confirmation_text.text() == "Switch to Kidney Beans 1 kg?\nTarget 1.000 kg +- 0.020"
    assert client.commands == []
    window.confirm_button.click()
    assert client.payloads == [{"cmd": "select_item", "item": "BEANS-1000"}]


def test_switch_text_names_the_item_with_target_and_tolerance():
    assert switch_text(RICE) == "Switch to Basmati 4.5 kg?\nTarget 4.500 kg +- 0.100"


def test_cancelling_the_switch_sends_nothing(window, client):
    show(client, **TWO_ITEMS)
    window.item_button.click()
    choice_for(window, "BEANS-1000").click()
    window.cancel_button.click()

    assert client.commands == []
    assert not window.confirmation_overlay.isVisible()


def test_choosing_the_active_item_just_closes_the_list(window, client):
    show(client, **TWO_ITEMS)
    window.item_button.click()
    choice_for(window, "RICE-4500").click()

    assert not window.item_overlay.isVisible()
    assert not window.confirmation_overlay.isVisible()
    assert client.commands == []


def test_the_list_can_be_closed_without_a_choice(window, client):
    show(client, **TWO_ITEMS)
    window.item_button.click()
    window.item_cancel_button.click()

    assert not window.item_overlay.isVisible()
    assert client.commands == []


def test_a_carton_started_meanwhile_closes_the_list_and_the_confirmation(window, client):
    show(client, **TWO_ITEMS)
    window.item_button.click()
    show(client, item_switch_blocked="Finish the carton to switch", pack_count=1, **TWO_ITEMS)
    assert not window.item_overlay.isVisible()

    show(client, **TWO_ITEMS)
    window.item_button.click()
    choice_for(window, "BEANS-1000").click()
    show(client, item_switch_blocked="Finish the carton to switch", pack_count=1, **TWO_ITEMS)
    assert not window.confirmation_overlay.isVisible()
    assert window.notice_label.text() == "That action is no longer available"
    window.confirm_button.click()
    assert client.commands == []


def test_a_lost_connection_closes_the_list(window, client):
    show(client, **TWO_ITEMS)
    window.item_button.click()
    client.connection_changed.emit(False)

    assert not window.item_overlay.isVisible()


def test_the_fallback_notice_is_shown(window, client):
    notice = "Kidney Beans 1 kg is no longer set up - now packing Basmati 4.5 kg"
    show(client, item_notice=notice, **TWO_ITEMS)
    assert window.notice_label.text() == f"{notice} - tap to hide"
    show(client, **TWO_ITEMS)
    assert window.notice_label.text() == ""


def test_a_long_list_scrolls_and_keeps_touch_sized_rows(window, client, qtbot):
    show(client, **MANY_ITEMS)
    window.item_button.click()
    qtbot.wait(20)

    scroll = window.item_overlay.findChild(QScrollArea)
    assert scroll.verticalScrollBar().maximum() > 0
    assert scroll.verticalScrollBar().width() >= 24
    assert all(choice.height() >= theme.TOUCH_HEIGHT for choice in window.item_choices)
    scroll.ensureWidgetVisible(window.item_choices[-1])
    qtbot.wait(20)
    window.item_choices[-1].click()
    assert window.confirmation_text.text().startswith(f"Switch to {LONG_NAME} variant 13?")


def assert_list_fits(window, qtbot):
    """The list overlay and its fixed parts are on screen; rows scroll inside the viewport."""
    window.layout().activate()
    qtbot.wait(20)
    bounds = window.rect()
    overlay = window.item_overlay
    assert overlay.geometry() == bounds
    for widget in (window.item_list, window.item_list.viewport(), window.item_cancel_button,
                   *overlay.findChildren(QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly)):
        rect = widget.rect()
        assert bounds.contains(widget.mapTo(window, rect.topLeft())), widget
        assert bounds.contains(widget.mapTo(window, rect.bottomRight())), widget
    title = overlay.findChildren(QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly)[0]
    assert title.heightForWidth(title.width()) <= title.height()
    assert window.item_list.viewport().height() >= window.item_choices[0].height()
    assert window.item_cancel_button.height() >= theme.TOUCH_HEIGHT


def assert_choices_fit(window, qtbot):
    window.layout().activate()
    qtbot.wait(20)
    for choice in window.item_choices:
        assert_text_fits(window, qtbot, choice)
        for line in choice.name_lines():
            assert line, choice.item


@pytest.mark.parametrize("size", [(800, 480), (1024, 600)])
def test_long_item_names_fit_the_bar_list_and_confirmation_with_wide_fonts(
    wide_window, client, qtbot, size
):
    wide_window.resize(*size)
    for blocked in (None, "Finish the carton to switch"):
        show(client, item_switch_blocked=blocked, sync_pending=120, sync_failed=15,
             is_online=False, config_age_s=3599, **MANY_ITEMS)
        assert_fits(wide_window, qtbot)
        assert_text_fits(wide_window, qtbot, wide_window.item_button)
        shown = wide_window.item_button.name_label.text()
        assert "…" in shown and shown.endswith("variant 0"), shown
    show(client, item_notice=f"{LONG_NAME} is no longer set up - now packing {LONG_NAME} 2",
         **MANY_ITEMS)
    assert_fits(wide_window, qtbot)
    shown = wide_window.notice_label.text()
    assert "…" in shown and shown.endswith(f"{LONG_NAME} 2"[-6:] + " - tap to hide"), shown

    wide_window.item_button.click()
    assert_list_fits(wide_window, qtbot)
    assert_choices_fit(wide_window, qtbot)
    names = [" ".join(choice.name_lines()) for choice in wide_window.item_choices]
    assert all(name.endswith(f"variant {index}") for index, name in enumerate(names)), names
    wide_window.item_choices[3].click()
    assert wide_window.confirmation_overlay.isVisible()
    assert_fits(wide_window, qtbot)


def test_similar_long_names_stay_distinguishable_in_the_list(wide_window, client, qtbot):
    show(client, **MANY_ITEMS)
    wide_window.item_button.click()
    qtbot.wait(20)

    shown = [" ".join(choice.name_lines()) for choice in wide_window.item_choices]
    assert len(set(shown)) == len(shown)


def test_eliding_keeps_the_distinguishing_end_of_a_name(qtbot):
    from PySide6.QtGui import QFontMetrics

    metrics = QFontMetrics(theme.font(12))
    for name in ("Plastic Container Rect 750ML W/T", "Plastic Container Rect 750ML G/T"):
        short = elide_keeping_end(name, metrics, metrics.horizontalAdvance(name) // 2)
        assert short.endswith(name.split()[-1]) and "…" in short, short
        assert metrics.horizontalAdvance(short) <= metrics.horizontalAdvance(name) // 2
    assert elide_keeping_end("Short", metrics, 400) == "Short"



def test_an_empty_sync_summary_leaves_the_bar_to_the_config_age(window, client, qtbot):
    show(client, config_age_s=3599, **TWO_ITEMS)
    window.layout().activate()
    qtbot.wait(20)

    assert not window.sync_label.isVisible()
    assert window.config_label.font().pointSizeF() == theme.font(12).pointSizeF()
    show(client, sync_pending=2, **TWO_ITEMS)
    assert window.sync_label.isVisible()


def test_tapping_the_fallback_notice_dismisses_it(window, client, qtbot):
    notice = "Kidney Beans 1 kg is no longer set up - now packing Basmati 4.5 kg"
    show(client, item_notice=notice, **TWO_ITEMS)
    assert "tap to hide" in window.notice_label.text()

    qtbot.mouseClick(window.notice_label, Qt.MouseButton.LeftButton)

    assert client.payloads[-1] == {"cmd": "dismiss_notice"}


def test_tapping_an_empty_notice_line_sends_nothing(window, client, qtbot):
    show(client, **TWO_ITEMS)
    sent = len(client.payloads)

    qtbot.mouseClick(window.notice_label, Qt.MouseButton.LeftButton)

    assert len(client.payloads) == sent
