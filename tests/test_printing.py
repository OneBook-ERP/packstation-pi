from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from packstation.printing.label import LabelContent
from packstation.printing.transport import (
    PrinterError,
    RawDevicePrinter,
    SerialPrinter,
    SimulatedPrinter,
)
from packstation.printing.tspl import render_tspl
from packstation.printing.zpl import render_zpl


def make_content(**overrides):
    values = {
        "carton_code": "CTN-0001-ABCD",
        "item_name": "Frappe Box Kit",
        "pack_count": 10,
        "total_weight_g": 4520,
        "closed_at": datetime(2026, 12, 8, 14, 30),
        "station_code": "ST01",
        "is_partial": False,
    }
    return LabelContent(**{**values, **overrides})


def test_zpl_contains_code_and_count():
    output = render_zpl(make_content()).decode("ascii")
    assert "CTN-0001-ABCD" in output
    assert "PACKS: 10" in output
    assert "^BQN" in output
    assert "^PW812" in output and "^LL1218" in output
    assert "PARTIAL" not in output


def test_partial_label_shows_real_count_and_partial_marker():
    output = render_zpl(make_content(pack_count=7, is_partial=True)).decode("ascii")
    assert "PARTIAL" in output
    assert "PACKS: 7" in output
    assert "PACKS: 10" not in output


def test_tspl_contains_code():
    output = render_tspl(make_content()).decode("ascii")
    assert "CTN-0001-ABCD" in output
    assert "QRCODE" in output
    assert "SIZE 4,6" in output
    assert "PRINT 1" in output


def test_tspl_partial_marker():
    assert b"PARTIAL" in render_tspl(make_content(is_partial=True))


def test_simulated_printer_records_bytes():
    printer = SimulatedPrinter()
    printer.send(b"abc")
    printer.send(b"def")
    assert printer.sent == [b"abc", b"def"]


def test_raw_device_printer_writes_bytes(tmp_path):
    device = tmp_path / "lp0"
    device.write_bytes(b"")
    RawDevicePrinter(str(device)).send(b"^XA^XZ")
    assert device.read_bytes() == b"^XA^XZ"


def test_raw_device_printer_missing_device_raises_printer_error(tmp_path):
    with pytest.raises(PrinterError, match="lp9"):
        RawDevicePrinter(str(tmp_path / "missing" / "lp9")).send(b"x")


def test_serial_printer_wraps_serial_errors():
    with pytest.raises(PrinterError, match="no-such-port"):
        SerialPrinter("no-such-port").send(b"x")


def test_zpl_has_weight_closed_time_and_station():
    output = render_zpl(make_content()).decode("ascii")
    assert "WEIGHT: 4.520 kg" in output
    assert "CLOSED 2026-12-08 14:30" in output
    assert "STATION: ST01" in output


def test_tspl_partial_label_shows_real_count():
    output = render_tspl(make_content(pack_count=7, is_partial=True)).decode("ascii")
    assert "PACKS: 7" in output
    assert "PACKS: 10" not in output


def test_zpl_hostile_text_cannot_inject_commands():
    hostile = make_content(item_name='Box ^XZ ~JA "A"', carton_code="C^XZ-1")
    output = render_zpl(hostile).decode("ascii")
    assert output.count("^XA") == 1
    assert output.count("^XZ") == 1
    assert "~" not in output


def test_tspl_hostile_text_has_no_stray_quotes():
    output = render_tspl(make_content(item_name='Box "A"', carton_code='C"1')).decode("ascii")
    for line in output.splitlines():
        assert line.count('"') % 2 == 0
    assert "Box A" in output


def test_long_item_name_is_truncated_to_fit_label():
    output = render_zpl(make_content(item_name="X" * 60)).decode("ascii")
    assert "X" * 20 + "..." in output
    assert "X" * 24 not in output


def test_non_ascii_text_prints_as_question_marks():
    output = render_zpl(make_content(item_name="Caf\u00e9")).decode("ascii")
    assert "Caf?" in output


def test_serial_printer_writes_and_flushes():
    connection = MagicMock()
    with patch("serial.Serial") as serial_class:
        serial_class.return_value.__enter__.return_value = connection
        SerialPrinter("/dev/rfcomm0").send(b"^XA^XZ")
    connection.write.assert_called_once_with(b"^XA^XZ")
    connection.flush.assert_called_once()


@pytest.fixture
def stuck_printer_device(tmp_path):
    """A device node whose reader stops reading, so writes eventually block."""
    import os

    path = tmp_path / "lp0"
    os.mkfifo(path)
    reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    yield path, reader
    os.close(reader)


def test_raw_device_printer_gives_up_when_the_device_stops_accepting_data(stuck_printer_device):
    import time

    path, _reader = stuck_printer_device
    printer = RawDevicePrinter(str(path), timeout_seconds=0.3)
    started = time.monotonic()

    with pytest.raises(PrinterError, match="did not accept"):
        printer.send(b"x" * 4_000_000)

    assert time.monotonic() - started < 2


def test_raw_device_printer_delivers_a_large_label_to_a_draining_device(stuck_printer_device):
    import os
    import select
    import threading

    path, reader = stuck_printer_device
    received = bytearray()

    def drain():
        while len(received) < 300_000:
            if select.select([reader], [], [], 0.1)[0]:
                received.extend(os.read(reader, 65536))

    thread = threading.Thread(target=drain, daemon=True)
    thread.start()
    RawDevicePrinter(str(path), timeout_seconds=5).send(b"y" * 300_000)
    thread.join(timeout=5)

    assert len(received) == 300_000
