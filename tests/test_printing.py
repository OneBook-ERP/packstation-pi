import itertools
import re
import time
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from packstation.printing.label import LabelContent, LabelSize, mm_to_dots
from packstation.printing.transport import (
    PrinterError,
    RawDevicePrinter,
    SerialPrinter,
    SimulatedPrinter,
)
from packstation.printing.tspl import TSPL_FONTS, render_tspl
from packstation.printing.zpl import ZPL_FONTS, render_zpl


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
    assert "^PW800" in output and "^LL600" in output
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
    assert "SIZE 100 mm,75 mm" in output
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


def test_long_item_name_is_cut_with_an_ellipsis_to_fit_label():
    output = render_zpl(make_content(item_name="X" * 200)).decode("ascii")
    assert "X..." in output
    assert "X" * 100 not in output


def test_non_ascii_text_prints_as_question_marks():
    output = render_zpl(make_content(item_name="Caf\u00e9")).decode("ascii")
    assert "Caf?" in output


def test_serial_printer_writes_and_waits_for_the_port_to_drain():
    connection = MagicMock()
    connection.out_waiting = 0
    with patch("serial.Serial") as serial_class:
        serial_class.return_value.__enter__.return_value = connection
        SerialPrinter("/dev/rfcomm0").send(b"^XA^XZ")
    connection.write.assert_called_once_with(b"^XA^XZ")
    connection.flush.assert_not_called()  # tcdrain has no deadline


def test_a_serial_printer_that_never_drains_gives_up_at_the_deadline():
    connection = MagicMock()
    connection.out_waiting = 12
    with patch("serial.Serial") as serial_class:
        serial_class.return_value.__enter__.return_value = connection
        started = time.monotonic()
        with pytest.raises(PrinterError, match="did not take the label within"):
            SerialPrinter("/dev/rfcomm0", timeout_seconds=0.2).send(b"^XA^XZ")
    assert time.monotonic() - started < 1
    connection.reset_output_buffer.assert_called_once()  # so closing the port cannot hang
    connection.flush.assert_not_called()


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


LONG_NAME = "Premium Extra Long Grain Aged Basmati Rice 4.5 kg Family Pack WWWW MMMM"
CODE_24 = "S01-WWWWWWWWWWWWWWWWWWWW"
ZPL_ADVANCE = {font.token: font.char_width for font in ZPL_FONTS}
TSPL_ADVANCE = {font.token: font.char_width for font in TSPL_FONTS}
TSPL_HEIGHT = {font.token: font.height for font in TSPL_FONTS}
QR_MODULES_24_CHARS = 25


def zpl_fields(output: str) -> tuple[list[tuple[int, int, int, int, str]], tuple[int, int, int]]:
    """(left, top, right, bottom, text) of each text field and (x, y, size) of the QR code."""
    texts = [
        (int(x), int(y), int(x) + len(text) * ZPL_ADVANCE[f"^A0N,{h}"], int(y) + int(h), text)
        for h, x, y, text in re.findall(r"\^A0N,(\d+)\^FO(\d+),(\d+)\^FD([^^]*)\^FS", output)
    ]
    x, y, magnification = re.search(r"\^FO(\d+),(\d+)\^BQN,2,(\d+)", output).groups()
    return texts, (int(x), int(y), int(magnification) * QR_MODULES_24_CHARS)


def tspl_fields(output: str) -> tuple[list[tuple[int, int, int, int, str]], tuple[int, int, int]]:
    texts = []
    for x, y, token, text in re.findall(r'TEXT (\d+),(\d+),("\d",0,\d+,\d+),"([^"]*)"', output):
        right = int(x) + len(text) * TSPL_ADVANCE[token]
        texts.append((int(x), int(y), right, int(y) + TSPL_HEIGHT[token], text))
    x, y, magnification = re.search(r"QRCODE (\d+),(\d+),Q,(\d+),", output).groups()
    return texts, (int(x), int(y), int(magnification) * QR_MODULES_24_CHARS)


def assert_inside(texts, qr, width, height):
    """No field beyond the label; no text runs into the QR code."""
    qr_x, qr_y, qr_size = qr
    assert 0 <= qr_x and qr_x + qr_size <= width and 0 <= qr_y and qr_y + qr_size <= height
    for left, top, right, bottom, text in texts:
        assert 0 <= left and right <= width, text
        assert 0 <= top and bottom <= height, text
        overlaps_qr_rows = top < qr_y + qr_size and bottom > qr_y
        assert not overlaps_qr_rows or right <= qr_x, text
    ordered = sorted(texts, key=lambda field: field[1])
    for upper, lower in itertools.pairwise(ordered):
        assert upper[3] <= lower[1], (upper[4], lower[4])


def test_size_in_mm_converts_to_203_dpi_dots():
    assert (mm_to_dots(100), mm_to_dots(75)) == (800, 600)
    assert LabelSize().width_dots == 800 and LabelSize().height_dots == 600


def test_zpl_and_tspl_follow_the_configured_label_size():
    small = LabelSize(60, 40)
    zpl = render_zpl(make_content(), small).decode("ascii")
    assert "^PW480" in zpl and "^LL320" in zpl
    tspl = render_tspl(make_content(), small).decode("ascii")
    assert "SIZE 60 mm,40 mm" in tspl


def test_full_carton_label_shows_the_quantity_by_weight_check():
    content = make_content(pack_count=10, items_per_pack=100)
    for output in (render_zpl(content), render_tspl(content)):
        text = output.decode("ascii")
        assert "QTY: 1000 pcs" in text
        assert "PACKS: 10 x 100 - by weight check" in text
        assert "PARTIAL" not in text


def test_partial_carton_label_shows_its_quantity_and_partial():
    content = make_content(pack_count=3, items_per_pack=100, qty=300, is_partial=True)
    for output in (render_zpl(content), render_tspl(content)):
        text = output.decode("ascii")
        assert "QTY: 300 pcs" in text
        assert "PARTIAL" in text


@pytest.mark.parametrize(
    "size", [LabelSize(100, 75), LabelSize(102, 152), LabelSize(60, 40), LabelSize(50, 30)]
)
@pytest.mark.parametrize("is_partial", [False, True])
def test_long_name_and_24_character_code_fit_the_label(size, is_partial):
    content = make_content(
        item_name=LONG_NAME, carton_code=CODE_24, pack_count=10, items_per_pack=1000,
        total_weight_g=149990, is_partial=is_partial,
    )
    for output, parse in ((render_zpl(content, size), zpl_fields), (render_tspl(content, size), tspl_fields)):
        texts, qr = parse(output.decode("ascii"))
        assert_inside(texts, qr, size.width_dots, size.height_dots)
        assert any(text == CODE_24 for *_, text in texts), "the code is never cut"
        assert any("QTY: 10000 pcs" == text for *_, text in texts)


def test_100x75_label_keeps_every_line_for_a_long_name():
    content = make_content(item_name=LONG_NAME, carton_code=CODE_24, is_partial=True)
    for output in (render_zpl(content), render_tspl(content)):
        text = output.decode("ascii")
        for expected in ("Premium Extra Long", "STATION: ST01", "CLOSED 2026-12-08 14:30", "PARTIAL"):
            assert expected in text


def test_a_short_label_drops_the_station_first_then_the_closed_time():
    content = make_content(item_name=LONG_NAME, carton_code=CODE_24, is_partial=True)
    short = render_tspl(content, LabelSize(50, 30)).decode("ascii")
    assert "STATION" not in short and "CLOSED 2026-12-08 14:30" in short
    texts, qr = tspl_fields(short)
    assert_inside(texts, qr, LabelSize(50, 30).width_dots, LabelSize(50, 30).height_dots)
    # Below 30 mm the compact layout takes over (tests/test_label_rows.py): no station line,
    # but the weight, PARTIAL and the quantity stay.
    shorter = render_tspl(content, LabelSize(50, 26)).decode("ascii")
    assert "STATION" not in shorter
    assert '"4.520 kg"' in shorter and '"PARTIAL"' in shorter and '"10 pcs"' in shorter


@pytest.mark.parametrize("size", [LabelSize(50, 30), LabelSize(50, 75), LabelSize(60, 40)])
def test_a_34_character_code_wraps_onto_two_lines_instead_of_running_off_a_narrow_label(size):
    code = "STATION-01-ABCDEFGHJKLMNPQRSTUVWXY"
    content = make_content(item_name=LONG_NAME, carton_code=code, is_partial=True)
    for output, parse in ((render_zpl(content, size), zpl_fields), (render_tspl(content, size), tspl_fields)):
        texts, _qr = parse(output.decode("ascii"))
        for left, top, right, bottom, text in texts:
            assert 0 <= left and right <= size.width_dots, text
            assert 0 <= top and bottom <= size.height_dots, text
        bottom_lines = sorted(texts, key=lambda field: field[1])[-2:]
        assert code in (bottom_lines[1][4], bottom_lines[0][4] + bottom_lines[1][4])
