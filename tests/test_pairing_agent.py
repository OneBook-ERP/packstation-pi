"""Pairing a Bluetooth device that asks for a PIN, through a keyboard agent (Task 12).

A fake bluetoothctl session stands in for BlueZ: it prints the prompts a real agent prints and
records every line written to it. The PIN only ever goes to the session's input.
"""

import errno
import logging
import subprocess
from typing import ClassVar

import pytest

from packstation.devices import BluetoothControl, KeyboardAgent, PairingTimedOut

MAC = "AA:BB:CC:DD:EE:01"
SHOW_OK = (0, "Controller DC:A6:32:D5:FB:46 (public)\n\tPowered: yes\n")


class FakeSession:
    """Scripted `bluetoothctl --agent KeyboardOnly` whose answers arrive late, as on BlueZ.

    Each answer is delivered only after `delay` empty reads, like the asynchronous D-Bus replies
    of the real tool. For every line written it records what had been printed by then, so a
    test can check that a command waited for the one before it.
    """

    STARTUP: ClassVar[list[str]] = ["Waiting to connect to bluetoothd...", "\r[bluetoothctl]> ",
               "\r        \rAgent registered\n"]
    ANSWERS: ClassVar[dict[str, list[str]]] = {
        "default-agent": ["\r        \rDefault agent request successful\n"],
        f"trust {MAC}": [f"Changing {MAC} trust succeeded\n"],
    }

    def __init__(self, script, delay=2, startup=None, answers=None):
        self.script = {**self.ANSWERS, **(answers or {}), **script}
        self.delay = delay
        self.written: list[str] = []
        self.printed_before: dict[str, str] = {}
        self.printed = ""
        self.queue: list[list] = [[delay, chunk] for chunk in
                                  (self.STARTUP if startup is None else startup)]
        self.closed = False

    def write(self, line):
        self.written.append(line)
        self.printed_before[line.strip()] = self.printed
        for key, chunks in self.script.items():
            if line.strip() == key or (key == "<pin>" and line.strip().isdigit()):
                self.queue.extend([self.delay, chunk] for chunk in chunks)

    def read(self, timeout):
        if not self.queue:
            return None
        if self.queue[0][0] > 0:
            self.queue[0][0] -= 1
            return None
        chunk = self.queue.pop(0)[1]
        self.printed += chunk
        return chunk

    def close(self):
        self.closed = True


class FakeRunner:
    def __init__(self, outputs):
        self.outputs = outputs
        self.calls = []

    def __call__(self, arguments, timeout):
        self.calls.append(arguments)
        code, text = self.outputs.get(" ".join(arguments[1:]), (0, ""))
        return subprocess.CompletedProcess(arguments, code, text, "")


def agent_for(session):
    return KeyboardAgent(spawn=lambda: session)


PIN_PROMPT = {f"pair {MAC}": ["Attempting to pair with AA:BB:CC:DD:EE:01\n",
                              "[agent] Enter PIN ", "code: "],
              "<pin>": ["[CHG] Device AA:BB:CC:DD:EE:01 Paired: yes\n", "Pairing successful\n"]}


def test_a_pin_request_asks_once_and_sends_the_pin_to_the_agent_only(caplog):
    caplog.set_level(logging.DEBUG)
    session = FakeSession(PIN_PROMPT)
    asked = []

    agent_for(session).pair(MAC, lambda kind: asked.append(kind) or "4826", timeout=2)

    assert asked == ["pin"]
    assert session.written == ["default-agent\n", f"pair {MAC}\n", "4826\n", f"trust {MAC}\n",
                               "quit\n"]
    assert session.closed
    assert "4826" not in caplog.text


def test_each_command_waits_for_the_answer_to_the_one_before():
    session = FakeSession(PIN_PROMPT, delay=3)

    agent_for(session).pair(MAC, lambda kind: "4826", timeout=2)

    assert "Agent registered" in session.printed_before["default-agent"]
    assert "Default agent request successful" in session.printed_before[f"pair {MAC}"]
    assert "Enter PIN code" in session.printed_before["4826"]
    assert "Pairing successful" in session.printed_before[f"trust {MAC}"]
    assert "trust succeeded" in session.printed_before["quit"]


def test_an_agent_that_never_registers_fails_before_pairing():
    session = FakeSession(PIN_PROMPT, startup=["Waiting to connect to bluetoothd...",
                                               "Failed to register agent object\n"])

    with pytest.raises(ValueError, match="agent"):
        agent_for(session).pair(MAC, lambda kind: "0000", timeout=0.3)

    assert not any(line.startswith("pair") for line in session.written)
    assert session.closed


def test_a_refused_default_agent_request_fails_before_pairing():
    session = FakeSession(PIN_PROMPT, answers={
        "default-agent": ["Failed to request default agent: org.bluez.Error.AlreadyExists\n"]})

    with pytest.raises(ValueError, match="default agent"):
        agent_for(session).pair(MAC, lambda kind: "0000", timeout=2)

    assert not any(line.startswith("pair") for line in session.written)


def test_a_paired_device_that_cannot_be_trusted_is_reported():
    session = FakeSession(PIN_PROMPT, answers={f"trust {MAC}": [f"Device {MAC} not available\n"]})

    with pytest.raises(ValueError, match="trust"):
        agent_for(session).pair(MAC, lambda kind: "0000", timeout=2)

    assert "quit\n" in session.written


def test_a_pin_timeout_cancels_the_pairing_and_keeps_the_timeout_reason():
    session = FakeSession(PIN_PROMPT)

    def timed_out(kind):
        raise PairingTimedOut("No PIN entered in time - pairing cancelled")

    with pytest.raises(PairingTimedOut, match="No PIN entered in time"):
        agent_for(session).pair(MAC, timed_out, timeout=2)

    assert f"cancel-pairing {MAC}\n" in session.written


def test_a_passkey_request_is_asked_as_a_passkey():
    session = FakeSession({
        f"pair {MAC}": ["[agent] Enter passkey (number in 0-999999): "],
        "<pin>": ["Pairing successful\n"],
    })
    asked = []

    agent_for(session).pair(MAC, lambda kind: asked.append(kind) or "123456", timeout=2)

    assert asked == ["passkey"]
    assert "123456\n" in session.written


def test_a_device_that_needs_no_pin_pairs_without_asking():
    session = FakeSession({f"pair {MAC}": ["Pairing successful\n"]})

    agent_for(session).pair(MAC, lambda kind: pytest.fail("asked for a PIN"), timeout=2)

    assert f"trust {MAC}\n" in session.written


def test_cancel_stops_the_pairing_without_sending_a_pin():
    session = FakeSession(PIN_PROMPT)

    with pytest.raises(ValueError, match="Pairing cancelled"):
        agent_for(session).pair(MAC, lambda kind: None, timeout=2)

    assert f"cancel-pairing {MAC}\n" in session.written
    assert not any(line.strip().isdigit() for line in session.written)
    assert session.closed


def test_a_wrong_pin_fails_with_the_reason_but_not_the_pin(caplog):
    session = FakeSession({
        f"pair {MAC}": ["[agent] Enter PIN code: "],
        "<pin>": ["Failed to pair: org.bluez.Error.AuthenticationFailed\n"],
    })

    with pytest.raises(ValueError) as raised:
        agent_for(session).pair(MAC, lambda kind: "1111", timeout=2)

    assert "AuthenticationFailed" in str(raised.value)
    assert "1111" not in str(raised.value)
    assert "1111" not in caplog.text
    assert f"trust {MAC}\n" not in session.written


def test_no_answer_from_the_device_times_out_and_cancels():
    session = FakeSession({})

    with pytest.raises(ValueError, match="no answer"):
        agent_for(session).pair(MAC, lambda kind: "0000", timeout=0.2)

    assert f"cancel-pairing {MAC}\n" in session.written
    assert session.closed


def test_a_yes_no_confirmation_is_declined():
    session = FakeSession({
        f"pair {MAC}": ["[agent] Confirm passkey 123456 (yes/no): "],
        "no": ["Failed to pair: org.bluez.Error.AuthenticationRejected\n"],
    })

    with pytest.raises(ValueError, match="AuthenticationRejected"):
        agent_for(session).pair(MAC, lambda kind: pytest.fail("asked"), timeout=2)

    assert "no\n" in session.written


def test_bluetoothctl_that_cannot_start_is_reported():
    def spawn():
        raise OSError(errno.ENOENT, "No such file or directory")

    with pytest.raises(ValueError, match="could not be used"):
        KeyboardAgent(spawn=spawn).pair(MAC, lambda kind: "0000", timeout=1)


def test_the_control_pairs_through_the_agent_when_a_pin_can_be_asked():
    session = FakeSession(PIN_PROMPT)
    runner = FakeRunner({"show": SHOW_OK, "devices Paired": (0, "")})
    control = BluetoothControl(runner=runner, which=lambda _n: "/x", agent=agent_for(session))

    control.pair(MAC, ask_pin=lambda kind: "0000")

    assert "0000\n" in session.written
    assert not any("pair" in call for call in runner.calls if call[1:2] != ["devices"])


def test_the_control_never_pairs_an_already_paired_device_again():
    session = FakeSession(PIN_PROMPT)
    runner = FakeRunner({"show": SHOW_OK, "devices Paired": (0, f"Device {MAC} OPAL004\n")})
    control = BluetoothControl(runner=runner, which=lambda _n: "/x", agent=agent_for(session))

    control.pair(MAC, ask_pin=lambda kind: pytest.fail("asked"))

    assert session.written == []


def test_disconnect_releases_one_device_with_an_argument_list():
    runner = FakeRunner({})

    BluetoothControl(runner=runner, which=lambda _n: "/x").disconnect(MAC)

    assert runner.calls == [["bluetoothctl", "disconnect", MAC]]


def test_disconnect_refuses_anything_but_an_address():
    runner = FakeRunner({})

    with pytest.raises(ValueError):
        BluetoothControl(runner=runner, which=lambda _n: "/x").disconnect("all; reboot")
    assert runner.calls == []


# --- hostile device names (Task 12 fix round 2, re-review I3) -----------------------------------
# Any device in range chooses its own name, and bluetoothctl prints names in [NEW]/[CHG] lines and
# in its prompt. Only whole agent and result lines may drive the pairing.

OTHER = "AA:BB:CC:DD:EE:66"
ANSI_PROMPT = "\x1b[0;94m[{}]> \x1b[0m"


def name_lines(text):
    return [f"[NEW] Device {OTHER} {text}\n", f"[CHG] Device {MAC} Name: {text}\n",
            f"\x1b[0;93m[CHG]\x1b[0m Device {MAC} Alias: {text}\n", ANSI_PROMPT.format(text)]


def test_a_device_named_pairing_successful_does_not_end_the_pairing():
    session = FakeSession({
        f"pair {MAC}": [*name_lines("Pairing successful"), "[agent] Enter PIN code: "],
        "<pin>": ["Pairing successful\n"],
    })
    asked = []

    agent_for(session).pair(MAC, lambda kind: asked.append(kind) or "0000", timeout=2)

    assert asked == ["pin"]
    assert "Enter PIN code" in session.printed_before[f"trust {MAC}"]


@pytest.mark.parametrize("text", ["[agent] Enter PIN code: ", "Enter PIN code",
                                  "[agent] Enter passkey (number in 0-999999): ",
                                  "x\r[agent] Enter PIN code: "])
def test_a_device_named_like_a_pin_prompt_never_opens_the_keypad(text):
    session = FakeSession({f"pair {MAC}": [*name_lines(text), "Pairing successful\n"]})

    agent_for(session).pair(MAC, lambda kind: pytest.fail("the keypad was opened"), timeout=2)

    assert not any(line.strip().isdigit() for line in session.written)


def test_a_device_named_like_a_confirmation_is_not_answered():
    session = FakeSession({f"pair {MAC}": [*name_lines("Confirm passkey 1 (yes/no): "),
                                           "Pairing successful\n"]})

    agent_for(session).pair(MAC, lambda kind: pytest.fail("asked"), timeout=2)

    assert "no\n" not in session.written


def test_a_device_named_like_a_failure_does_not_fail_the_pairing():
    session = FakeSession({
        f"pair {MAC}": [*name_lines("Failed to pair: org.bluez.Error.AuthenticationFailed"),
                        "[agent] Enter PIN code: "],
        "<pin>": ["Pairing successful\n"],
    })

    agent_for(session).pair(MAC, lambda kind: "0000", timeout=2)

    assert "quit\n" in session.written


def test_a_device_named_like_a_default_agent_answer_is_not_believed():
    session = FakeSession(PIN_PROMPT, answers={"default-agent": [
        *name_lines("Default agent request successful"),
        "Failed to request default agent: org.bluez.Error.AlreadyExists\n"]})

    with pytest.raises(ValueError, match="default agent"):
        agent_for(session).pair(MAC, lambda kind: "0000", timeout=2)

    assert not any(line.startswith("pair") for line in session.written)


def test_a_device_named_like_a_trust_success_does_not_hide_a_failed_trust():
    session = FakeSession(PIN_PROMPT, answers={f"trust {MAC}": [
        *name_lines(f"Changing {MAC} trust succeeded"), f"Device {MAC} not available\n"]})

    with pytest.raises(ValueError, match="could not trust"):
        agent_for(session).pair(MAC, lambda kind: "0000", timeout=2)


def test_trust_success_for_another_device_does_not_count():
    session = FakeSession(PIN_PROMPT, answers={f"trust {MAC}": [
        f"Changing {OTHER} trust succeeded\n"]})

    with pytest.raises(ValueError, match="could not trust"):
        agent_for(session).pair(MAC, lambda kind: "0000", timeout=0.5)


def test_the_real_bluez_output_with_colours_and_prompts_still_pairs():
    session = FakeSession(
        {f"pair {MAC}": [ANSI_PROMPT.format("OPAL004"), f"Attempting to pair with {MAC}\n",
                         f"\x1b[0;93m[CHG]\x1b[0m Device {MAC} Connected: yes\n",
                         "\r\x1b[0;94m[agent] Enter PIN code: \x1b[0m"],
         "<pin>": [f"\x1b[0;93m[CHG]\x1b[0m Device {MAC} Paired: yes\n",
                   "\r                \rPairing successful\n", ANSI_PROMPT.format("OPAL004")]},
        startup=["Waiting to connect to bluetoothd...",
                 "\r\x1b[0;94m[bluetoothctl]> \x1b[0m        \x08\x08\x08\x08",
                 ANSI_PROMPT.format("OPAL004"),
                 "\r                                         \rAgent registered\n"],
        answers={"default-agent": [ANSI_PROMPT.format("OPAL004"),
                                   "\r            \rDefault agent request successful\n"],
                 f"trust {MAC}": [f"\x1b[0;93m[CHG]\x1b[0m Device {MAC} Trusted: yes\n",
                                  f"Changing {MAC} trust succeeded\n"]},
    )
    asked = []

    agent_for(session).pair(MAC, lambda kind: asked.append(kind) or "1234", timeout=2)

    assert asked == ["pin"]
    assert session.written[-1] == "quit\n"


def test_the_no_pin_path_ignores_a_trust_success_in_a_device_name():
    runner = FakeRunner({
        "show": SHOW_OK,
        "devices Paired": (0, ""),
        f"--agent NoInputNoOutput --timeout 30 pair {MAC}": (0, "Pairing successful\n"),
        f"trust {MAC}": (1, (f"[CHG] Device {MAC} Name: Changing {MAC} trust succeeded\n"
                             f"Device {MAC} not available\n")),
    })

    with pytest.raises(ValueError, match="could not trust"):
        BluetoothControl(runner=runner, which=lambda _n: "/x").pair(MAC)
