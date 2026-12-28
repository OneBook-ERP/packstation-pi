"""The actions drawer on the right edge; it keeps rarely wanted actions out of easy reach."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget

from packstation.ui.widgets import make_button, make_label

PANEL_WIDTH = 340
TITLE = "Actions"


class SidePanel(QFrame):
    """Full-window scrim with the drawer on the right; a tap on the scrim closes it."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("sidePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        drawer = QFrame()
        drawer.setObjectName("drawer")
        drawer.setFixedWidth(PANEL_WIDTH)
        title = make_label(18, bold=True)
        title.setText(TITLE)
        self.actions = QVBoxLayout()
        self.actions.setSpacing(10)
        self.back_button = make_button("Back", 18)
        self.back_button.setObjectName("cancel")
        self.back_button.clicked.connect(self.hide)
        column = QVBoxLayout(drawer)
        column.setContentsMargins(16, 12, 16, 12)
        column.addWidget(title)
        column.addLayout(self.actions)
        column.addStretch(1)
        column.addWidget(self.back_button)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        row.addWidget(drawer)
        self.hide()

    def add_action(self, button) -> None:
        """The drawer closes as soon as an action is chosen."""
        button.clicked.connect(self.hide)
        self.actions.addWidget(button)

    def open(self) -> None:
        self.show()
        self.raise_()

    def mousePressEvent(self, event) -> None:
        if event.position().x() < self.width() - PANEL_WIDTH:
            self.hide()
