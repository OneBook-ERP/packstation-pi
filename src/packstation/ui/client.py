import json

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalSocket

from packstation.service import StationState

DEFAULT_RETRY_DELAYS_MS = (500, 1000, 2000, 5000)


class StationClient(QObject):
    """Keeps a connection to the station service and turns its lines into signals."""

    state_received = Signal(object)
    connection_changed = Signal(bool)
    command_failed = Signal(str)
    reply_received = Signal(dict)

    def __init__(self, socket_path, retry_delays_ms=DEFAULT_RETRY_DELAYS_MS, parent=None):
        super().__init__(parent)
        self._socket_path = str(socket_path)
        self._retry_delays_ms = retry_delays_ms
        self._failed_attempts = 0
        self._is_stopped = False
        self._socket = QLocalSocket(self)
        self._socket.connected.connect(self._on_connected)
        self._socket.disconnected.connect(self._on_lost)
        self._socket.errorOccurred.connect(self._on_lost)
        self._socket.readyRead.connect(self._read_lines)
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._connect)

    @property
    def retry_delay_ms(self) -> int:
        """Delay of the most recently scheduled reconnect attempt."""
        return self._retry_timer.interval()

    def start(self) -> None:
        """Connect now and keep reconnecting until stopped."""
        self._is_stopped = False
        self._connect()

    def stop(self) -> None:
        """Close the connection and stop reconnecting."""
        self._is_stopped = True
        self._retry_timer.stop()
        self._socket.abort()

    def send_command(self, name: str, **fields) -> bool:
        """Send one command line with optional extra fields; False when there is no connection."""
        if self._socket.state() != QLocalSocket.LocalSocketState.ConnectedState:
            return False
        self._socket.write(json.dumps({"cmd": name, **fields}).encode() + b"\n")
        return True

    def _connect(self) -> None:
        self._socket.abort()
        self._socket.connectToServer(self._socket_path)

    def _on_connected(self) -> None:
        self.connection_changed.emit(True)

    def _on_lost(self, *_unused) -> None:
        if not self._is_stopped and not self._retry_timer.isActive():
            index = min(self._failed_attempts, len(self._retry_delays_ms) - 1)
            self._failed_attempts += 1
            self._retry_timer.start(self._retry_delays_ms[index])
        self.connection_changed.emit(False)

    def _read_lines(self) -> None:
        while self._socket.canReadLine():
            self._handle_line(bytes(self._socket.readLine()))

    def _handle_line(self, line: bytes) -> None:
        try:
            message = json.loads(line)
            if isinstance(message, dict) and "ok" in message:
                self._handle_reply(message)
            else:
                self._handle_state(StationState.from_json(line))
        except (ValueError, TypeError):
            return

    def _handle_reply(self, reply: dict) -> None:
        if not reply["ok"]:
            self.command_failed.emit(str(reply.get("error", "Command failed")))
        self.reply_received.emit(reply)

    def _handle_state(self, state: StationState) -> None:
        self._failed_attempts = 0
        self.state_received.emit(state)
