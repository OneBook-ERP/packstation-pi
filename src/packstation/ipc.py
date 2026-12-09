"""Line-delimited JSON server on a Unix domain socket for the operator interface."""

import asyncio
import contextlib
import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

Handler = Callable[[dict], dict]
MAXIMUM_BUFFERED_BYTES = 1_000_000
# Commands that may wait on the network or a device (Bluetooth scan and pairing, a printer); they are answered alongside the client's later
# commands instead of holding them up. Replies are not ordered; the client needs no order.
BACKGROUND_COMMANDS = frozenset(
    {"refresh_config", "devices", "test_device", "set_device", "scan_devices"}
)


class IpcServer:
    """Pushes state lines to every client and answers one command per received line."""

    def __init__(
        self,
        socket_path: Path,
        handler: Handler,
        clock: Callable[[], float] = time.monotonic,
        refresh_seconds: float = 1.0,
        background_commands: frozenset[str] = BACKGROUND_COMMANDS,
    ):
        self._socket_path = Path(socket_path)
        self._handler = handler
        self._clock = clock
        self._refresh_seconds = refresh_seconds
        self._background_commands = background_commands
        self._background_tasks: set[asyncio.Task] = set()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._writers: set[asyncio.StreamWriter] = set()
        self._publish_lock = threading.Lock()
        self._latest_line: str | None = None
        self._published_at = 0.0
        self._server: asyncio.AbstractServer | None = None

    def start(self) -> None:
        """Replace any stale socket file and begin serving."""
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self._open(), self._loop).result(timeout=5)

    def stop(self) -> None:
        """Disconnect clients, remove the socket file and end the server thread."""
        asyncio.run_coroutine_threadsafe(self._close(), self._loop).result(timeout=5)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()
        self._socket_path.unlink(missing_ok=True)

    def publish(self, line: str) -> None:
        """Send the state to all clients when it changed or the refresh interval has passed."""
        with self._publish_lock:
            now = self._clock()
            is_due = now - self._published_at >= self._refresh_seconds
            if line == self._latest_line and not is_due:
                return
            self._latest_line = line
            self._published_at = now
        self._loop.call_soon_threadsafe(self._broadcast, line)

    async def _open(self) -> None:
        """The socket carries PINs and gates login: only the station user may connect."""
        directory = self._socket_path.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.stat().st_uid == os.getuid():
            directory.chmod(0o700)
        self._socket_path.unlink(missing_ok=True)
        self._server = await asyncio.start_unix_server(self._serve_client, str(self._socket_path))
        self._socket_path.chmod(0o600)

    async def _close(self) -> None:
        self._server.close()
        for writer in list(self._writers):
            writer.close()
        await self._server.wait_closed()

    def _broadcast(self, line: str) -> None:
        for writer in list(self._writers):
            self._send(writer, line)

    def _send(self, writer: asyncio.StreamWriter, line: str) -> None:
        try:
            if writer.transport.get_write_buffer_size() > MAXIMUM_BUFFERED_BYTES:
                raise ConnectionError("Client is not reading")
            writer.write(line.encode() + b"\n")
        except (ConnectionError, RuntimeError):
            self._writers.discard(writer)
            writer.close()

    async def _serve_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._writers.add(writer)
        if self._latest_line is not None:
            self._send(writer, self._latest_line)
        with contextlib.suppress(ConnectionError, ValueError, asyncio.IncompleteReadError):
            await self._answer_requests(reader, writer)
        self._writers.discard(writer)
        writer.close()

    async def _answer_requests(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        while line := await reader.readline():
            if self._runs_in_background(line):
                task = self._loop.create_task(self._answer(line, writer))
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)
            else:
                await self._answer(line, writer)

    async def _answer(self, line: bytes, writer: asyncio.StreamWriter) -> None:
        reply = await self._loop.run_in_executor(None, self._reply_to, line)
        if not writer.is_closing():
            self._send(writer, json.dumps(reply))

    def _runs_in_background(self, line: bytes) -> bool:
        try:
            request = json.loads(line)
        except ValueError:
            return False
        return isinstance(request, dict) and request.get("cmd") in self._background_commands

    def _reply_to(self, line: bytes) -> dict:
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("Request must be a JSON object")  # noqa: TRY004
            return self._handler(request)
        except ValueError as error:
            return {"ok": False, "error": str(error)}
        except Exception as error:  # noqa: BLE001 - a bad command must not stop the server
            return {"ok": False, "error": f"Command failed: {type(error).__name__}"}
