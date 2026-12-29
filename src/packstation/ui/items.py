"""Item picker: the active item in the top bar and a touch list to switch items between cartons."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QLabel,
    QPushButton,
    QScrollArea,
    QScroller,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from packstation.ui import theme
from packstation.units import format_weight

CHANGE_HINT = "Change item"
SCROLLBAR_WIDTH = 28
CHOICE_MARGIN_X, CHOICE_MARGIN_Y = 14, 6


def target_text(entry: dict) -> str:
    """Target and tolerance, e.g. "Target 500 g +- 20 g"."""
    target, tolerance = format_weight(entry["target_g"]), format_weight(entry["tolerance_g"])
    return f"Target {target} +- {tolerance}"


def item_detail(entry: dict, is_active: bool) -> str:
    """Second line of a list entry: target, tolerance and carton size."""
    count = f"{entry['packs_per_carton']} packs"
    if entry.get("items_per_pack", 1) != 1:
        count += f" of {entry['items_per_pack']}"
    text = f"{target_text(entry)} - {count}"
    return f"Now packing - {text}" if is_active else text


ELLIPSIS = "…"
TAIL_SHARE = 0.55


def elide_keeping_end(text: str, metrics: QFontMetrics, width: int) -> str:
    """Shorten text to width as "start…end", keeping whole words at the end where possible.

    The end is where similar items differ ("... Rect 750ML W/T" and "... Rect 750ML G/T"), so
    it gets up to TAIL_SHARE of the width and the start fills the rest.
    """
    if metrics.horizontalAdvance(text) <= width:
        return text
    words = text.split()
    tail = ""
    for word in reversed(words[1:]):
        trial = f"{word} {tail}".strip()
        if metrics.horizontalAdvance(trial) > width * TAIL_SHARE:
            break
        tail = trial
    if not tail:
        return metrics.elidedText(text, Qt.TextElideMode.ElideMiddle, width)
    head_width = width - metrics.horizontalAdvance(f"{ELLIPSIS} {tail}")
    head = text[: len(text) - len(tail)].rstrip()
    shortened = metrics.elidedText(head, Qt.TextElideMode.ElideRight, head_width)
    shortened = shortened.removesuffix(ELLIPSIS).rstrip()
    result = f"{shortened}{ELLIPSIS} {tail}" if shortened else f"{ELLIPSIS} {tail}"
    if metrics.horizontalAdvance(result) > width:
        return metrics.elidedText(text, Qt.TextElideMode.ElideMiddle, width)
    return result


def two_lines(text: str, metrics: QFontMetrics, width: int) -> list[str]:
    """Wrap a name onto at most two lines; an overflow is cut in the middle of the second line.

    The end of the name is kept (elide_keeping_end), as that is where similar items differ.
    """
    words = text.split()
    first, rest = "", words
    for index, word in enumerate(words):
        trial = f"{first} {word}".strip()
        if metrics.horizontalAdvance(trial) > width:
            rest = words[index:]
            break
        first, rest = trial, words[index + 1:]
    if not first:
        return [elide_keeping_end(text, metrics, width)]
    lines = [first]
    if rest:
        lines.append(elide_keeping_end(" ".join(rest), metrics, width))
    return lines


class ElideLabel(QLabel):
    """One-line label that shortens its text with "…" to its width; never widens the layout.

    keep_end=True shortens the middle and keeps the last words (item names).
    """

    def __init__(self, size: int, bold: bool = False, keep_end: bool = False):
        super().__init__()
        self.full_text = ""
        self._keep_end = keep_end
        self.setFont(theme.font(size, bold))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_full_text(self, text: str) -> None:
        self.full_text = text
        self._elide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        width = max(self.contentsRect().width(), 1)
        metrics = QFontMetrics(self.font())
        if self._keep_end:
            text = elide_keeping_end(self.full_text, metrics, width)
        else:
            text = metrics.elidedText(self.full_text, Qt.TextElideMode.ElideRight, width)
        super().setText(text)


class ItemPickerButton(QPushButton):
    """Top bar button: the active item's name over a hint (or why switching is off now)."""

    def __init__(self):
        super().__init__()
        self.setObjectName("barButton")
        self.setFixedHeight(theme.BAR_BUTTON_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.name_label = ElideLabel(11, bold=True, keep_end=True)
        self.hint_label = ElideLabel(9)
        self.hint_label.setObjectName("hint")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 0, 10, 0)
        layout.setSpacing(0)
        layout.addWidget(self.name_label)
        layout.addWidget(self.hint_label)

    @property
    def name_text(self) -> str:
        return self.name_label.full_text

    @property
    def hint_text(self) -> str:
        return self.hint_label.full_text

    def set_item(self, name: str, hint: str) -> None:
        self.name_label.set_full_text(name)
        self.hint_label.set_full_text(hint)


class ItemChoice(QPushButton):
    """One touch-sized row of the item list: the name on up to two lines, then its settings."""

    def __init__(self, entry: dict, is_active: bool):
        super().__init__()
        self.item = entry["item"]
        self.name_text = entry["item_name"] or entry["item"]
        self.detail_text = item_detail(entry, is_active)
        self.setObjectName("itemChoice")
        self.setProperty("active", "yes" if is_active else "no")
        self.name_label = QLabel()
        self.name_label.setFont(theme.font(16, bold=True))
        self.detail_label = QLabel(self.detail_text)
        self.detail_label.setFont(theme.font(12))
        for label in (self.name_label, self.detail_label):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        name_height = QFontMetrics(self.name_label.font()).lineSpacing()
        detail_height = QFontMetrics(self.detail_label.font()).lineSpacing()
        self.name_label.setFixedHeight(2 * name_height + 2)
        self.detail_label.setFixedHeight(detail_height + 2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(CHOICE_MARGIN_X, CHOICE_MARGIN_Y, CHOICE_MARGIN_X, CHOICE_MARGIN_Y)
        layout.setSpacing(0)
        layout.addWidget(self.name_label)
        layout.addWidget(self.detail_label)
        height = 2 * name_height + detail_height + 4 + 2 * CHOICE_MARGIN_Y
        self.setFixedHeight(max(height, theme.TOUCH_HEIGHT))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._lines = [self.name_text]

    def name_lines(self) -> list[str]:
        return list(self._lines)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        width = max(self.width() - 2 * CHOICE_MARGIN_X - 4, 1)
        self._lines = two_lines(self.name_text, QFontMetrics(self.name_label.font()), width)
        self.name_label.setText("\n".join(self._lines))
        detail_metrics = QFontMetrics(self.detail_label.font())
        self.detail_label.setText(
            detail_metrics.elidedText(self.detail_text, Qt.TextElideMode.ElideRight, width)
        )


class ItemList(QScrollArea):
    """Scrollable column of item choices; drag with a finger or use the wide scroll bar."""

    def __init__(self):
        super().__init__()
        self.setObjectName("itemList")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.verticalScrollBar().setFixedWidth(SCROLLBAR_WIDTH)
        self.viewport().setAutoFillBackground(False)
        self._column = QWidget()
        self._column.setObjectName("itemColumn")
        self._layout = QVBoxLayout(self._column)
        self._layout.setContentsMargins(0, 0, 8, 0)
        self._layout.setSpacing(8)
        self.setWidget(self._column)
        QScroller.grabGesture(self.viewport(), QScroller.ScrollerGestureType.TouchGesture)
        self.choices: list[ItemChoice] = []

    def set_items(self, items: list[dict], active_item: str, on_choose) -> None:
        while self._layout.count():
            widget = self._layout.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.choices = []
        for entry in items:
            choice = ItemChoice(entry, entry["item"] == active_item)
            choice.clicked.connect(lambda _checked=False, item=entry["item"]: on_choose(item))
            self._layout.addWidget(choice)
            self.choices.append(choice)
        self._layout.addStretch(1)
