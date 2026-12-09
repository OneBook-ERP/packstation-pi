"""How the scale and the printer are connected: choices, their status, the config file and Bluetooth.

A choice is a kind (scale: serial | bluetooth | simulated; printer: usb | bluetooth | simulated)
and a port: a device path under /dev or a Bluetooth address. Only patterns that name a serial,
USB printer or RFCOMM device are accepted, so a request can never point the station at another
file. Bluetooth goes through `bluetoothctl` as the station user (BlueZ allows that on Raspberry Pi
OS without sudo); scanning only lists names, pairing happens only for the device chosen.
"""

import contextlib
import getpass
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from packstation.printing.label import LabelContent

SCALE, PRINTER = "scale", "printer"
SIMULATED, BLUETOOTH = "simulated", "bluetooth"
KINDS = {SCALE: ("serial", BLUETOOTH, SIMULATED), PRINTER: ("usb", BLUETOOTH, SIMULATED)}
KIND_NAMES = {"serial": "USB serial (RS-232)", "usb": "USB", BLUETOOTH: "Bluetooth",
              SIMULATED: "Simulated"}
DEVICE_NAMES = {SCALE: "Scale", PRINTER: "Printer"}
STATES = ("connected", "searching", "not_found", "error", SIMULATED)

_BY_NAME = r"serial/by-(?:id|path)/(?!\.\.?$)[A-Za-z0-9._:+@-]{1,200}"
SERIAL_PORT = re.compile(rf"/dev/(?:tty(?:USB|ACM|AMA|S)\d{{1,3}}|{_BY_NAME})")
USB_PRINTER_PORT = re.compile(rf"/dev/(?:usb/lp\d{{1,3}}|tty(?:USB|ACM)\d{{1,3}}|{_BY_NAME})")
RFCOMM_PORT = re.compile(r"/dev/rfcomm\d{1,3}")
BLUETOOTH_ADDRESS = re.compile(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}")
DEVICE_LINE = re.compile(r"^Device ([0-9A-F]{2}(?::[0-9A-F]{2}){5}) (.+)$")

TEST_LABEL_CODE = "TEST-NOT-A-CARTON"
TEST_LABEL_NAME = "*** TEST LABEL - NOT A CARTON ***"
SCAN_SECONDS = 8
PAIR_SECONDS = 30


@dataclass(frozen=True)
class DeviceChoice:
    kind: str
    port: str | None = None

    @property
    def is_simulated(self) -> bool:
        return self.kind == SIMULATED

    @property
    def is_address(self) -> bool:
        return self.port is not None and BLUETOOTH_ADDRESS.fullmatch(self.port) is not None


def validate_choice(device: object, kind: object, port: object) -> DeviceChoice:
    """The choice for a device, or ValueError saying what is wrong with it."""
    if device not in KINDS:
        raise ValueError(f"Unknown device: {device}")
    if kind not in KINDS[device]:
        raise ValueError(f"{kind} is not a connection for the {device}")
    if kind == SIMULATED:
        return DeviceChoice(SIMULATED)
    if not isinstance(port, str) or not port:
        raise ValueError(f"Choose a port for the {device}")
    if kind == BLUETOOTH:
        address = port.upper()
        if BLUETOOTH_ADDRESS.fullmatch(address):
            return DeviceChoice(BLUETOOTH, address)
        if RFCOMM_PORT.fullmatch(port):
            return DeviceChoice(BLUETOOTH, port)
        raise ValueError(f"{port!r} is not a Bluetooth address")
    if kind == "serial" and not SERIAL_PORT.fullmatch(port):
        raise ValueError(f"{port!r} is not a serial port")
    if kind == "usb" and not USB_PRINTER_PORT.fullmatch(port):
        raise ValueError(f"{port!r} is not a USB printer port")
    return DeviceChoice(kind, port)


def is_serial_path(port: str) -> bool:
    """A serial line (written with a baud rate), as opposed to a raw printer device node."""
    return port.startswith(("/dev/tty", "/dev/serial/", "/dev/rfcomm"))


def describe(choice: DeviceChoice) -> str:
    """'USB serial (RS-232) - /dev/ttyUSB0', or the kind alone without a port."""
    name = KIND_NAMES.get(choice.kind, choice.kind)
    return f"{name} - {choice.port}" if choice.port and not choice.is_simulated else name


def list_ports(root: Path = Path("/dev")) -> dict[str, list[str]]:
    """Device paths that could be the scale, the printer, or a bound Bluetooth serial port."""
    root = Path(root)

    def found(*patterns: str) -> list[str]:
        paths: list[str] = []
        for pattern in patterns:
            paths += sorted(str(path) for path in root.glob(pattern))
        return paths

    by_name = ("serial/by-id/*", "serial/by-path/*")
    return {
        SCALE: found(*by_name, "ttyACM*", "ttyAMA*", "ttyS[0-9]*", "ttyUSB*"),
        PRINTER: found("usb/lp*", *by_name, "ttyACM*", "ttyUSB*"),
        BLUETOOTH: found("rfcomm*"),
    }


def save_choice(config_path: Path, device: str, choice: DeviceChoice) -> None:
    """Write the choice into the station config atomically, keeping every other setting.

    The new file is written next to the old one with the same permissions, synced, then renamed
    over it, so a crash leaves either the old or the new file, never half of one.
    """
    path = Path(config_path)
    values = json.loads(path.read_text())
    values[f"{device}_kind"] = choice.kind
    if device == SCALE and choice.port:
        values["scale_port"] = choice.port
    if device == PRINTER and choice.port:
        is_raw = choice.kind == "usb" and not is_serial_path(choice.port)
        values.pop("printer_port" if is_raw else "printer_path", None)
        values["printer_path" if is_raw else "printer_port"] = choice.port
    mode = path.stat().st_mode & 0o777
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as handle:
            os.fchmod(handle.fileno(), mode)
            json.dump(values, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _status(device: str, choice: DeviceChoice, state: str, reason: str | None) -> dict:
    return {"device": device, "kind": choice.kind, "port": choice.port, "state": state,
            "reason": reason}


def scale_status(
    choice: DeviceChoice,
    reading: object | None,
    last_error: str | None,
    exists: Callable[[str], bool] = os.path.exists,
    link_state: str | None = None,
) -> dict:
    """Connected while readings arrive; otherwise why not.

    link_state comes from a transport that keeps its own link (the Bluetooth scale): searching
    while it connects or reconnects, not_found when the scale is off or out of range, error
    with the reason otherwise.
    """
    if choice.is_simulated:
        return _status(SCALE, choice, SIMULATED, "Simulated scale")
    if not choice.port:
        return _status(SCALE, choice, "not_found", "No port chosen")
    if reading is not None:
        return _status(SCALE, choice, "connected", None)
    if link_state == "not_found":
        detail = f" ({last_error})" if last_error else ""
        return _status(SCALE, choice, "not_found",
                       f"Scale not found - is it switched on and in range?{detail}")
    if link_state == "searching":
        return _status(SCALE, choice, "searching", last_error or "Waiting for readings")
    if choice.port.startswith("/dev/") and not exists(choice.port):
        return _status(SCALE, choice, "not_found", f"Nothing connected at {choice.port}")
    if last_error:
        return _status(SCALE, choice, "error", last_error)
    return _status(SCALE, choice, "searching", "Waiting for readings")


def printer_status(
    choice: DeviceChoice,
    last_error: str | None,
    last_ok: bool | None,
    exists: Callable[[str], bool] = os.path.exists,
    writable: Callable[[str], bool] = lambda path: os.access(path, os.W_OK),
) -> dict:
    """A device node must exist and be writable; the last print or test decides the rest."""
    if choice.is_simulated:
        return _status(PRINTER, choice, SIMULATED, "Simulated printer")
    if not choice.port:
        return _status(PRINTER, choice, "not_found", "No port chosen")
    if choice.port.startswith("/dev/"):
        if not exists(choice.port):
            return _status(PRINTER, choice, "not_found", f"Nothing connected at {choice.port}")
        if not writable(choice.port):
            return _status(PRINTER, choice, "error", f"No permission to write to {choice.port}")
    if last_error and last_ok is False:
        return _status(PRINTER, choice, "error", last_error)
    if choice.is_address and not last_ok:
        return _status(PRINTER, choice, "searching", "Not tested yet - tap Test")
    return _status(PRINTER, choice, "connected", None)


def make_test_label(station_code: str, now: datetime) -> LabelContent:
    """A label that says plainly it is a test; it is never stored, synced or counted."""
    return LabelContent(
        carton_code=TEST_LABEL_CODE,
        item_name=TEST_LABEL_NAME,
        pack_count=0,
        total_weight_g=0,
        closed_at=now,
        station_code=station_code,
        is_partial=False,
        items_per_pack=1,
        qty=0,
    )


Runner = Callable[[list[str], float], subprocess.CompletedProcess]


def run_command(arguments: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(
        arguments, capture_output=True, text=True, timeout=timeout, check=False,
        stdin=subprocess.DEVNULL,
    )


AskPin = Callable[[str], "str | None"]
STEP_SECONDS = 10

# bluetoothctl output is matched only as whole agent or result lines. A nearby device chooses
# its own name, and bluetoothctl prints names in [NEW]/[CHG]/[DEL] lines and in its prompt
# ("[<name>]> "), so a substring match would let a name such as "Pairing successful" or
# "Enter PIN code" steer the pairing. Colours are stripped, every line is split at CR (the tool
# redraws its prompt with CR), any line carrying a device event is ignored as a whole, a leading
# prompt is removed, and the rest must match one of these patterns in full. Results are taken
# from finished lines only; only the agent's questions (which end without a newline) are also
# looked for in the line still being printed.
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
EVENT_LINE = re.compile(r"\[(?:NEW|CHG|DEL)\]")
# Greedy: a name may itself contain "]> ", the prompt ends at the last one.
LEADING_PROMPT = re.compile(r"^\[.*\]>\s*")
AGENT_REGISTERED = re.compile(r"Agent registered")
DEFAULT_AGENT_OK = re.compile(r"Default agent request successful")
DEFAULT_AGENT_FAILED = re.compile(r"Failed to request default agent(?:: [\w.]+)?")
PAIRED = re.compile(r"Pairing successful")
PAIR_FAILED = re.compile(r"Failed to pair: [\w.]+")
PIN_PROMPT = re.compile(r"\[agent\] Enter PIN code:\s*")
PASSKEY_PROMPT = re.compile(r"\[agent\] Enter passkey \(number in 0-999999\):\s*")
CONFIRM_PROMPT = re.compile(r"\[agent\] (?:Confirm passkey \d{1,6}|Accept pairing) \(yes/no\):\s*")
QUESTIONS = (PIN_PROMPT, PASSKEY_PROMPT, CONFIRM_PROMPT)


def trust_patterns(address: str) -> tuple[re.Pattern, re.Pattern]:
    """'trust <address>' succeeded / failed, for that address only."""
    mac = re.escape(address)
    return (re.compile(rf"Changing {mac} trust succeeded"),
            re.compile(rf"Device {mac} not available|Failed to set trust(?:: [\w.]+)?"))


class AgentOutput:
    """bluetoothctl output cut into clean segments that can be trusted (see above)."""

    def __init__(self) -> None:
        self._partial = ""
        self._ready: list[str] = []

    def feed(self, chunk: str) -> None:
        lines = (self._partial + chunk).split("\n")
        self._partial = lines.pop()
        for line in lines:
            self._ready.extend(_segments(line))

    def take(self) -> tuple[list[str], list[str]]:
        """Finished segments not looked at yet, and those of the unfinished line (an agent
        question ends with no newline); the unfinished line stays until it is consumed or
        completes."""
        ready, self._ready = self._ready, []
        return ready, _segments(self._partial)

    def consume_partial(self) -> None:
        self._partial = ""


def _segments(line: str) -> list[str]:
    clean = ANSI.sub("", line.replace("\r", "\n"))
    if EVENT_LINE.search(clean):
        return []
    parts = (LEADING_PROMPT.sub("", part, count=1).strip() for part in clean.split("\n"))
    return [part for part in parts if part]


def find_result(output: str, *patterns: re.Pattern) -> tuple[re.Pattern, str] | None:
    """The first whole segment of a finished command's output matching one of the patterns."""
    reader = AgentOutput()
    reader.feed(output + "\n")
    for segment in reader.take()[0]:
        for pattern in patterns:
            if pattern.fullmatch(segment):
                return pattern, segment
    return None


class PairingTimedOut(ValueError):
    """Nobody answered the PIN request in time (as opposed to a cancel)."""


def trust_failure(output: str, address: str) -> str | None:
    """Why `trust <address>` failed, None when it succeeded."""
    succeeded, failed = trust_patterns(address)
    found = find_result(output, succeeded, failed)
    if found is None:
        return "no answer"
    return None if found[0] is succeeded else found[1]


class BluetoothctlSession:
    """An interactive bluetoothctl started from an argument list; output is read in chunks,
    because its prompts ('Enter PIN code: ') do not end with a newline."""

    def __init__(self) -> None:
        self._process = subprocess.Popen(
            ["bluetoothctl", "--agent", "KeyboardOnly"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        self._chunks: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        stream = self._process.stdout
        while chunk := os.read(stream.fileno(), 1024):
            self._chunks.put(chunk)
        self._chunks.put(b"")

    def write(self, line: str) -> None:
        self._process.stdin.write(line.encode())
        self._process.stdin.flush()

    def read(self, timeout: float) -> str | None:
        """Output so far ('' once bluetoothctl has ended), or None if nothing came in time."""
        try:
            return self._chunks.get(timeout=timeout).decode(errors="replace")
        except queue.Empty:
            return None

    def close(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            self._process.stdin.close()
        try:
            self._process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=3)


class KeyboardAgent:
    """Pairs one device through bluetoothctl's own agent with keyboard input.

    bluetoothctl is started with `--agent KeyboardOnly` (registering the agent as it starts:
    sending `agent KeyboardOnly` afterwards races the agent bluetoothctl registers by itself,
    seen on the Pi as "Failed to register agent object"). bluetoothctl answers asynchronously,
    so every step waits for its answer before the next is sent: "Agent registered", then
    `default-agent` -> "Default agent request successful", then `pair` -> a PIN or passkey
    request, success or failure, then `trust` -> "trust succeeded", then `quit`.

    A device that needs a PIN (legacy pairing) or a passkey asks for one; a device without input
    pairs with no question. The PIN is written only to bluetoothctl's input: it is never logged,
    kept or put in an error message. A cancel, a PIN timeout or no answer cancels the pairing at
    BlueZ.
    """

    def __init__(self, spawn: Callable[[], object] = BluetoothctlSession,
                 clock: Callable[[], float] = time.monotonic):
        self._spawn = spawn
        self._clock = clock

    def pair(self, address: str, ask_pin: AskPin, timeout: float = PAIR_SECONDS) -> None:
        try:
            session = self._spawn()
        except OSError as error:
            raise ValueError(f"Bluetooth could not be used: {error}") from error
        self._reader = AgentOutput()
        try:
            step = min(timeout, STEP_SECONDS)
            if self._wait(session, (AGENT_REGISTERED,), step) is None:
                raise ValueError("The Bluetooth agent could not be registered")
            session.write("default-agent\n")
            found = self._wait(session, (DEFAULT_AGENT_OK, DEFAULT_AGENT_FAILED), step)
            if found is None or found[0] is not DEFAULT_AGENT_OK:
                reason = found[1] if found else "no answer"
                raise ValueError(f"Bluetooth refused the default agent request ({reason})")
            session.write(f"pair {address}\n")
            self._converse(session, address, ask_pin, timeout)
            session.write(f"trust {address}\n")
            succeeded, failed = trust_patterns(address)
            found = self._wait(session, (succeeded, failed), step)
            session.write("quit\n")
            if found is None or found[0] is not succeeded:
                reason = found[1] if found else "no answer"
                raise ValueError(f"Paired {address} but could not trust it: {reason}")
        finally:
            session.close()

    def _wait(self, session, patterns: tuple[re.Pattern, ...],
              timeout: float) -> tuple[re.Pattern, str] | None:
        """Read until a whole segment matches one of the patterns, or the time is up (None)."""
        deadline = self._clock() + timeout
        while True:
            finished, unfinished = self._reader.take()
            questions = tuple(pattern for pattern in patterns if pattern in QUESTIONS)
            candidates = [(segment, patterns) for segment in finished]
            candidates += [(segment, questions) for segment in unfinished]
            for segment, allowed in candidates:
                for pattern in allowed:
                    if pattern.fullmatch(segment):
                        self._reader.consume_partial()
                        return pattern, segment
            chunk = session.read(max(0.0, min(0.5, deadline - self._clock())))
            if chunk is None:
                if self._clock() >= deadline:
                    return None
                continue
            if chunk == "":
                raise ValueError("bluetoothctl ended unexpectedly")
            self._reader.feed(chunk)

    def _converse(self, session, address: str, ask_pin: AskPin, timeout: float) -> None:
        kinds = {PIN_PROMPT: "pin", PASSKEY_PROMPT: "passkey"}
        while True:
            found = self._wait(
                session, (PAIRED, PAIR_FAILED, CONFIRM_PROMPT, PIN_PROMPT, PASSKEY_PROMPT), timeout
            )
            if found is None:
                session.write(f"cancel-pairing {address}\n")
                raise ValueError(f"Could not pair {address}: no answer from the device")
            pattern, line = found
            if pattern is PAIRED:
                return
            if pattern is PAIR_FAILED:
                raise ValueError(f"Could not pair {address}: {line}. Check the PIN and try again")
            if pattern is CONFIRM_PROMPT:
                session.write("no\n")
                continue
            try:
                pin = ask_pin(kinds[pattern])
            except ValueError:
                session.write(f"cancel-pairing {address}\n")
                raise
            if pin is None:
                session.write(f"cancel-pairing {address}\n")
                raise ValueError("Pairing cancelled")
            session.write(f"{pin}\n")


class BluetoothControl:
    """BlueZ through bluetoothctl as the station user; says what the installer must do if not."""

    def __init__(
        self,
        runner: Runner = run_command,
        which: Callable[[str], str | None] = shutil.which,
        user: str | None = None,
        agent: "KeyboardAgent | None" = None,
    ):
        self._runner = runner
        self._which = which
        self._user = user or getpass.getuser()
        self._agent = agent or KeyboardAgent()

    def problem(self) -> dict | None:
        """None when Bluetooth can be used, else the reason and the one-time installer command."""
        if not self._which("bluetoothctl"):
            return {"reason": "Bluetooth tools are not installed",
                    "command": "sudo apt-get install -y bluez"}
        try:
            result = self._run(["show"], 10)
        except ValueError as error:
            return {"reason": str(error), "command": "sudo systemctl restart bluetooth"}
        output = result.stdout + result.stderr
        if "AccessDenied" in output or "Not authorized" in output or "Access denied" in output:
            return {"reason": "This user is not allowed to use Bluetooth",
                    "command": f"sudo usermod -aG bluetooth {self._user} (then log in again)"}
        if result.returncode != 0 or "Controller" not in output:
            return {"reason": "No Bluetooth controller is available",
                    "command": "sudo rfkill unblock bluetooth && sudo systemctl enable --now"
                               " bluetooth"}
        if "Powered: yes" not in output:
            return {"reason": "Bluetooth is switched off", "command": "bluetoothctl power on"}
        return None

    def scan(self, seconds: int = SCAN_SECONDS) -> list[dict]:
        """Named devices nearby (known ones too); nothing is paired or connected."""
        self._require_usable()
        self._run(["--timeout", str(seconds), "scan", "on"], seconds + 10)
        paired = {entry[0] for entry in self._devices(["devices", "Paired"])}
        found = [
            {"address": address, "name": name, "paired": address in paired}
            for address, name in self._devices(["devices"])
            if name.replace("-", ":").upper() != address
        ]
        return sorted(found, key=lambda entry: (not entry["paired"], entry["name"].lower()))

    def pair(self, address: str, ask_pin: AskPin | None = None) -> None:
        """Pair and trust one chosen device, unless it is paired already (never re-paired).

        With ask_pin a keyboard agent answers the device: a PIN or passkey request calls
        ask_pin(kind) and the answer goes to BlueZ only. Without it the device must pair with
        no input at all.
        """
        self._require_usable()
        if any(entry[0] == address for entry in self._devices(["devices", "Paired"])):
            return
        if ask_pin is not None:
            self._agent.pair(address, ask_pin)
            return
        result = self._run(
            ["--agent", "NoInputNoOutput", "--timeout", str(PAIR_SECONDS), "pair", address],
            PAIR_SECONDS + 10,
        )
        output = result.stdout + result.stderr
        if "Pairing successful" not in output:
            failure = next(
                (line.strip() for line in output.splitlines() if "Failed" in line or "not available"
                 in line),
                "no answer from the device",
            )
            raise ValueError(
                f"Could not pair {address}: {failure}. Put the device in pairing mode and try"
                f" again, or pair it once by hand: bluetoothctl pair {address}"
            )
        failure = trust_failure(self._run(["trust", address], 10).stdout, address)
        if failure is not None:
            raise ValueError(f"Paired {address} but could not trust it: {failure}")

    def disconnect(self, address: str, timeout: float = 10) -> None:
        """Drop the link to one device (BlueZ can leave one up that makes RFCOMM busy).

        It never unpairs or removes the device.
        """
        if not BLUETOOTH_ADDRESS.fullmatch(address):
            raise ValueError(f"{address!r} is not a Bluetooth address")
        self._run(["disconnect", address], timeout)

    def _require_usable(self) -> None:
        problem = self.problem()
        if problem:
            raise ValueError(f"{problem['reason']} - ask the installer to run: {problem['command']}")

    def _devices(self, arguments: list[str]) -> list[tuple[str, str]]:
        result = self._run(arguments, 10)
        entries = []
        for line in result.stdout.splitlines():
            match = DEVICE_LINE.match(line.strip())
            if match:
                entries.append((match.group(1), match.group(2).strip()))
        return entries

    def _run(self, arguments: list[str], timeout: float) -> subprocess.CompletedProcess:
        try:
            return self._runner(["bluetoothctl", *arguments], timeout)
        except subprocess.TimeoutExpired as error:
            raise ValueError("Bluetooth did not answer in time") from error
        except OSError as error:
            raise ValueError(f"Bluetooth could not be used: {error}") from error


@dataclass
class DeviceSetup:
    """The service's device choices, how to build each transport, and where choices are saved."""

    scale: DeviceChoice
    printer: DeviceChoice
    build_scale: Callable[[DeviceChoice], object] | None = None
    build_printer: Callable[[DeviceChoice], object] | None = None
    config_path: Path | None = None
    bluetooth: BluetoothControl | None = None
    list_ports: Callable[[], dict] = list_ports
    exists: Callable[[str], bool] = os.path.exists
    writable: Callable[[str], bool] = field(default=lambda path: os.access(path, os.W_OK))
