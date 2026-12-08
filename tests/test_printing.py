from datetime import datetime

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
