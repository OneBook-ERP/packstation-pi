"""Per-packet list of the carton: a table on a large display, a chip strip on the small one."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from packstation.ui import theme

WAITING_TEXT = "Waiting for stable in-range weight"
CHECK_MARK = "✓"
LATER_MARK = "-"
CHIPS_PER_ROW = 10
ROW_SPACING, TIGHT_ROW_SPACING = 4, 2


def kilograms(grams: float) -> str:
    return f"{grams / 1000:.3f} kg"


class FitLabel(QLabel):
    """Single-line label that shrinks its font until the text fits; never widens the layout."""

    def __init__(self, size: int, bold: bool = False, align=Qt.AlignmentFlag.AlignCenter):
        super().__init__()
        self._size = size
        self._bold = bold
        self.setAlignment(align)
        self.setFont(theme.font(size, bold))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(QFontMetrics(theme.font(size, bold)).height() + 2)

    def setText(self, text: str) -> None:
        super().setText(text)
        self._fit_font()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_font()

    def _fit_font(self) -> None:
        available = self.contentsRect().width()
        size = self._size
        font = theme.font(size, self._bold)
        while size > 6 and QFontMetrics(font).horizontalAdvance(self.text()) > available:
            size -= 1
            font = theme.font(size, self._bold)
        self.setFont(font)


def set_slot_style(label: QLabel, state: str, kind: str = "slot") -> None:
    """Style a chip ("slot") or table cell ("row") by its state through the window stylesheet."""
    if label.property(kind) == state:
        return
    label.setProperty(kind, state)
    label.style().unpolish(label)
    label.style().polish(label)


class PacketTable(QWidget):
    """One slot per pack of the carton with totals underneath.

    compact=False: a row per slot (number, weight, check mark). compact=True: a strip of chips
    with every slot visible, for the 800x480 display.
    """

    def __init__(self, compact: bool = False):
        super().__init__()
        self.compact = compact
        self._states: list[str] = []
        self.rows: list[list[QLabel]] = []
        self.chips: list[FitLabel] = []
        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(6)
        self._grid.setVerticalSpacing(2 if not compact else ROW_SPACING)
        footer_size = 12 if compact else 16
        self.count_footer = FitLabel(footer_size, bold=True)
        self.weight_footer = FitLabel(footer_size, bold=True)
        footer = QHBoxLayout() if compact else QVBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(2)
        footer.addWidget(self.count_footer)
        footer.addWidget(self.weight_footer)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addLayout(self._grid)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        if not compact:
            self.setObjectName("packetPanel")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            layout.setContentsMargins(10, 10, 10, 10)
            layout.addStretch(1)
        layout.addLayout(footer)

    def set_packs(
        self,
        weights_g: list[int],
        packs_per_carton: int,
        waiting_text: str,
        pieces: int | None = None,
    ) -> None:
        """Show the accepted weights; the next slot waits, later slots show a dash.

        pieces, when given, is added to the packet count ("Total packets: 3 / 10 - 300 pieces").
        """
        slots = max(packs_per_carton, len(weights_g))
        if slots != len(self._states):
            self._rebuild(slots)
        for index in range(slots):
            if index < len(weights_g):
                self._show_slot(index, "accepted", weights_g[index], waiting_text)
            elif index == len(weights_g):
                self._show_slot(index, "waiting", None, waiting_text)
            else:
                self._show_slot(index, "later", None, waiting_text)
        count = f"Total packets: {len(weights_g)} / {packs_per_carton}"
        if pieces is not None:
            count += f" - {pieces} {'piece' if pieces == 1 else 'pieces'}"
        self.count_footer.setText(count)
        self.weight_footer.setText(f"Total weight: {kilograms(sum(weights_g))}")

    def chip_rows(self) -> int:
        """Rows of chips in the compact strip (0 for the table)."""
        return -(-len(self.chips) // CHIPS_PER_ROW)

    def slot_states(self) -> list[str]:
        return list(self._states)

    def row_texts(self) -> list[list[str]]:
        """The visible text of each table row, for tests and screenshots."""
        return [[cell.text() for cell in row if cell.isVisibleTo(self)] for row in self.rows]

    def _rebuild(self, slots: int) -> None:
        for widget in [*self.chips, *(cell for row in self.rows for cell in row)]:
            self._grid.removeWidget(widget)
            widget.deleteLater()
        self.chips, self.rows = [], []
        self._states = ["later"] * slots
        if self.compact:
            is_tight = slots > CHIPS_PER_ROW
            self._grid.setVerticalSpacing(TIGHT_ROW_SPACING if is_tight else ROW_SPACING)
        for index in range(slots):
            if self.compact:
                self._add_chip(index)
            else:
                self._add_row(index)

    def _add_chip(self, index: int) -> None:
        chip = FitLabel(12, bold=True)
        chip.setMinimumHeight(QFontMetrics(theme.font(12, True)).height() + 6)
        self._grid.addWidget(chip, index // CHIPS_PER_ROW, index % CHIPS_PER_ROW)
        self.chips.append(chip)

    def _add_row(self, index: int) -> None:
        number = FitLabel(16, bold=True, align=Qt.AlignmentFlag.AlignCenter)
        number.setText(str(index + 1))
        weight = FitLabel(16, align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        mark = FitLabel(16, bold=True)
        self._grid.addWidget(number, index, 0)
        self._grid.addWidget(weight, index, 1)
        self._grid.addWidget(mark, index, 2)
        self._grid.setColumnStretch(0, 1)
        self._grid.setColumnStretch(1, 6)
        self._grid.setColumnStretch(2, 1)
        self.rows.append([number, weight, mark])

    def _show_slot(self, index: int, state: str, weight_g: int | None, waiting_text: str) -> None:
        self._states[index] = state
        if self.compact:
            self._show_chip(self.chips[index], state, weight_g)
        else:
            self._show_row(index, state, weight_g, waiting_text)

    @staticmethod
    def _show_chip(chip: FitLabel, state: str, weight_g: int | None) -> None:
        if state == "accepted":
            chip.setText(f"{CHECK_MARK} {weight_g / 1000:.3f}")
        else:
            chip.setText(LATER_MARK if state == "later" else "...")
        set_slot_style(chip, state)

    def _show_row(self, index: int, state: str, weight_g: int | None, waiting_text: str) -> None:
        row = self.rows[index]
        number, weight, mark = row
        span = 2 if state == "waiting" else 1
        if weight.property("span") != span:
            weight.setProperty("span", span)
            self._grid.removeWidget(weight)
            self._grid.addWidget(weight, index, 1, 1, span)
        if state == "waiting":
            weight.setText(waiting_text)
        else:
            weight.setText(kilograms(weight_g) if state == "accepted" else LATER_MARK)
        mark.setVisible(state == "accepted")
        mark.setText(CHECK_MARK if state == "accepted" else "")
        set_slot_style(weight, state, "row")
        set_slot_style(number, "accepted" if state == "waiting" else state, "row")
