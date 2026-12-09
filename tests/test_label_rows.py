"""Task 13: multi-column label rows (35 x 25 mm, three across), the compact layout, the row
preview and the Helett H30C Pro Bluetooth transport."""

import errno
import itertools
import json
import re
from datetime import datetime

import pytest

from packstation.config import StationConfig
from packstation.printing.label import LabelContent, LabelSize, qr_modules
from packstation.printing.preview import qr_matrix, row_image
from packstation.printing.transport import BluetoothPrinter, PrinterError
from packstation.printing.tspl import TSPL_COMPACT_FONTS, TSPL_FONTS, render_tspl
from packstation.printing.zpl import ZPL_COMPACT_FONTS, render_zpl

MAC = "DC:1D:30:0E:A2:92"
CODE_14 = "S01-HAFATQD7YM"
CODE_24 = "S01-ABCDEFGHJKLMNPQRSTUV"
LONG_NAME = "Round 500ML Tamper-Evident Container with Lid, Food Grade, Clear"
HELETT_ROW = LabelSize(35, 25, columns=3, column_pitch_mm=37, margin_left_mm=1, row_gap_mm=3,
                       density=8)
CELL_W, CELL_H = 280, 200
SAFETY = 8  # 1 mm of every cell is never printed on


def write_config(tmp_path, **extra):
    path = tmp_path / "config.json"
    values = {"station_code": "S1", "erp_url": "http://erp", "api_key": "k", "api_secret": "s",
              "db_path": str(tmp_path / "station.db")}
    path.write_text(json.dumps({**values, **extra}))
    return path


def make_content(**overrides):
    values = {
        "carton_code": CODE_14,
        "item_name": "Round 500ML T/T",
        "pack_count": 10,
        "items_per_pack": 100,
        "total_weight_g": 45120,
        "closed_at": datetime(2026, 12, 9, 14, 32),
        "station_code": "S01",
        "is_partial": False,
    }
    return LabelContent(**{**values, **overrides})


# ---- configuration -------------------------------------------------------------------------


def test_an_existing_station_keeps_one_100_by_75_label_per_print(tmp_path):
    config = StationConfig.from_file(write_config(tmp_path))
    size = config.label_size
    assert (size.width_mm, size.height_mm, size.columns) == (100, 75, 1)
    assert size.row_width_mm == 100 and size.column_offsets_dots == [0]
    assert (size.row_gap_mm, size.density) == (3, 8)


def test_the_helett_three_across_stock_is_configured_not_defaulted(tmp_path):
    config = StationConfig.from_file(write_config(
        tmp_path, label_width_mm=35, label_height_mm=25, label_columns=3,
        label_column_pitch_mm=37, label_margin_left_mm=1, label_row_gap_mm=3, label_density=8,
        label_speed=4,
    ))
    size = config.label_size
    assert (size.width_dots, size.height_dots) == (CELL_W, CELL_H)
    assert size.columns == 3 and size.pitch_mm == 37
    assert size.row_width_mm == 111  # 1 + 37 + 37 + 35 + 1
    assert size.column_offsets_dots == [8, 304, 600]
    assert (size.row_gap_mm, size.density, size.speed) == (3, 8, 4)


def test_the_column_pitch_defaults_to_the_label_width_plus_two_mm(tmp_path):
    config = StationConfig.from_file(write_config(
        tmp_path, label_width_mm=35, label_height_mm=25, label_columns=3))
    assert config.label_size.pitch_mm == 37
    assert config.label_size.margin_left_mm == 1


def test_a_row_width_can_be_set_by_hand(tmp_path):
    config = StationConfig.from_file(write_config(
        tmp_path, label_width_mm=35, label_height_mm=25, label_columns=3, label_row_width_mm=110))
    assert config.label_size.row_width_mm == 110
    assert config.label_size.row_width_dots == 880


@pytest.mark.parametrize(
    "extra",
    [
        {"label_columns": 0}, {"label_columns": 5}, {"label_columns": 2.0}, {"label_columns": True},
        {"label_columns": 3, "label_width_mm": 35, "label_column_pitch_mm": 34},
        {"label_columns": 3, "label_width_mm": 35, "label_row_width_mm": 100},
        {"label_columns": 3, "label_width_mm": 45, "label_column_pitch_mm": 47},
        {"label_margin_left_mm": -1}, {"label_margin_left_mm": 11}, {"label_margin_left_mm": "1"},
        {"label_row_gap_mm": -0.5}, {"label_row_gap_mm": 11}, {"label_row_gap_mm": False},
        {"label_density": -1}, {"label_density": 16}, {"label_density": 8.5},
        {"label_speed": 0}, {"label_speed": 7}, {"label_speed": "4"},
        {"label_width_mm": 24}, {"label_height_mm": 19},
    ],
)
def test_label_row_settings_are_validated(tmp_path, extra):
    with pytest.raises(ValueError, match="label_"):
        StationConfig.from_file(write_config(tmp_path, **extra))


# ---- TSPL row ------------------------------------------------------------------------------

TSPL_FONT = {font.token: font for font in [*TSPL_FONTS, *TSPL_COMPACT_FONTS]}
TEXT = re.compile(r'^TEXT (\d+),(\d+),("\d",0,\d+,\d+),"([^"]*)"$')
QRCODE = re.compile(r'^QRCODE (\d+),(\d+),Q,(\d+),A,0,M2,S7,"([^"]*)"$')


def tspl_lines(output: bytes) -> list[str]:
    text = output.decode("ascii")
    assert text.endswith("\r\n")
    return text.split("\r\n")[:-1]


def tspl_cells(output: bytes, size: LabelSize):
    """Per column: text boxes (left, top, right, bottom, text) and the QR box, in cell dots."""
    cells = [{"texts": [], "qr": []} for _ in range(size.columns)]
    offsets = size.column_offsets_dots

    def column(x):
        index = max(i for i, offset in enumerate(offsets) if x >= offset)
        return index, x - offsets[index]

    for line in tspl_lines(output):
        if match := TEXT.match(line):
            x, y, token, text = match.groups()
            index, left = column(int(x))
            font = TSPL_FONT[token]
            cells[index]["texts"].append(
                (left, int(y), left + len(text) * font.char_width, int(y) + font.height, text))
        elif match := QRCODE.match(line):
            x, y, magnification, data = match.groups()
            index, left = column(int(x))
            side = int(magnification) * qr_modules(data)
            cells[index]["qr"].append((left, int(y), left + side, int(y) + side, data,
                                       int(magnification)))
    return cells


def assert_cell_fits(texts, qr, width, height, margin=SAFETY):
    left, top, right, bottom, _data, magnification = qr
    quiet = 4 * magnification
    assert left >= quiet and top >= quiet, "QR quiet zone inside the cell"
    assert right <= width - margin and bottom <= height - margin
    for box in texts:
        assert margin <= box[0] and box[2] <= width - margin, box
        assert margin <= box[1] and box[3] <= height - margin, box
        apart = (box[2] <= left - quiet or box[0] >= right + quiet or box[3] <= top - quiet
                 or box[1] >= bottom + quiet)
        assert apart, f"{box[4]!r} is inside the QR quiet zone"
    for one, other in itertools.combinations(texts, 2):
        disjoint = (one[2] <= other[0] or other[2] <= one[0] or one[3] <= other[1]
                    or other[3] <= one[1])
        assert disjoint, (one[4], other[4])


def test_a_row_has_one_header_and_prints_once():
    lines = tspl_lines(render_tspl(make_content(), HELETT_ROW))
    assert lines[:6] == ["SIZE 111 mm,25 mm", "GAP 3 mm,0 mm", "DENSITY 8", "SPEED 4",
                         "DIRECTION 0", "CLS"]
    assert lines[-1] == "PRINT 1,1"
    for command in ("SIZE", "GAP", "DENSITY", "CLS", "PRINT"):
        assert sum(line.startswith(command + " ") or line == command for line in lines) == 1


def test_all_three_labels_of_a_row_are_identical_and_carry_the_carton_code():
    output = render_tspl(make_content(), HELETT_ROW)
    cells = tspl_cells(output, HELETT_ROW)
    assert [len(cell["qr"]) for cell in cells] == [1, 1, 1]
    assert cells[0] == cells[1] == cells[2]
    assert cells[0]["qr"][0][4] == CODE_14
    assert sum(line.count(f'"{CODE_14}"') for line in tspl_lines(output)) == 6  # 3 QR + 3 text


@pytest.mark.parametrize("code", [CODE_14, CODE_24])
@pytest.mark.parametrize("is_partial", [False, True])
def test_every_field_stays_inside_its_35_by_25_cell(code, is_partial):
    content = make_content(carton_code=code, item_name=LONG_NAME, is_partial=is_partial,
                           pack_count=3 if is_partial else 10, total_weight_g=149990)
    output = render_tspl(content, HELETT_ROW)
    assert max(int(m) for m in re.findall(r"(?:TEXT|QRCODE) (\d+),", output.decode())) < 888
    for cell in tspl_cells(output, HELETT_ROW):
        assert_cell_fits(cell["texts"], cell["qr"][0], CELL_W, CELL_H)


def test_the_compact_label_shows_code_quantity_packs_weight_time_and_name():
    texts = [box[4] for box in tspl_cells(render_tspl(make_content(), HELETT_ROW), HELETT_ROW)[0]["texts"]]
    assert CODE_14 in texts
    assert "1000 pcs" in texts
    assert "10 packs" in texts
    assert "45.120 kg" in texts
    assert "2026-12-09 14:32" in texts
    assert "Round 500ML T/T" in texts
    assert "PARTIAL" not in texts


def test_a_partial_carton_says_partial_on_the_small_label():
    content = make_content(pack_count=3, is_partial=True, total_weight_g=13500)
    texts = [box[4] for box in tspl_cells(render_tspl(content, HELETT_ROW), HELETT_ROW)[0]["texts"]]
    assert {"300 pcs", "3 packs", "PARTIAL", "13.500 kg"} <= set(texts)


def test_a_24_character_code_is_split_on_two_lines_in_font_2_never_cut():
    cell = tspl_cells(render_tspl(make_content(carton_code=CODE_24), HELETT_ROW), HELETT_ROW)[0]
    code_boxes = [box for box in cell["texts"] if len(box[4]) >= 4 and box[4] in CODE_24]
    assert "".join(box[4] for box in sorted(code_boxes, key=lambda box: box[1])) == CODE_24
    assert len(code_boxes) == 2
    assert all(box[3] - box[1] == 20 for box in code_boxes), "font 2 is 20 dots tall"


def test_the_qr_cell_is_scannable_size_with_a_quiet_zone():
    for code in (CODE_14, CODE_24):
        qr = tspl_cells(render_tspl(make_content(carton_code=code), HELETT_ROW), HELETT_ROW)[0]["qr"][0]
        assert qr[5] >= 4, "a module of at least 4 dots (0.5 mm)"
        assert qr[0] >= 4 * qr[5] and qr[1] >= 4 * qr[5]


def test_the_item_name_is_the_first_line_dropped_then_the_time():
    content = make_content(carton_code=CODE_24, item_name=LONG_NAME, is_partial=True,
                           pack_count=3)
    tight = LabelSize(35, 20, columns=3)
    texts = [box[4] for cell in tspl_cells(render_tspl(content, tight), tight)[:1]
             for box in cell["texts"]]
    assert "300 pcs" in texts and "PARTIAL" in texts and "45.120 kg" in texts
    assert not any(text.startswith("Round") for text in texts)


def test_the_label_text_never_contains_a_quote_or_command_character():
    content = make_content(item_name='Evil" PRINT 99\r\nCLS ~^', carton_code=CODE_14)
    for line in tspl_lines(render_tspl(content, HELETT_ROW)):
        if line.startswith("TEXT"):
            assert TEXT.match(line), line


@pytest.mark.parametrize("width", [25, 30, 35, 40, 49, 60, 100])
@pytest.mark.parametrize("height", [20, 22, 25, 29, 40, 75])
@pytest.mark.parametrize("code", [CODE_14, CODE_24, "STATION-01-ABCDEFGHJKLMNPQRSTUVWXY"])
def test_small_labels_never_overflow_in_either_language(width, height, code):
    content = make_content(carton_code=code, item_name=LONG_NAME, is_partial=True,
                           pack_count=999, items_per_pack=1000, total_weight_g=9999999)
    size = LabelSize(width, height)
    if width < 50 or height < 30:
        for cell in tspl_cells(render_tspl(content, size), size):
            assert_cell_fits(cell["texts"], cell["qr"][0], size.width_dots, size.height_dots)
            assert code in "".join(box[4] for box in cell["texts"]) or any(
                box[4] == code for box in cell["texts"])
    zpl = render_zpl(content, size).decode("ascii")
    assert f"^PW{size.row_width_dots}" in zpl


def test_zpl_prints_the_same_row_three_across():
    zpl = render_zpl(make_content(), HELETT_ROW).decode("ascii")
    assert zpl.count("^XA") == 1 and zpl.count("^XZ") == 1
    assert f"^PW{HELETT_ROW.row_width_dots}" in zpl and "^LL200" in zpl
    assert zpl.count(f"^FDQA,{CODE_14}^FS") == 3
    assert {font.height for font in ZPL_COMPACT_FONTS} >= {12, 20}


# ---- preview -------------------------------------------------------------------------------


@pytest.mark.parametrize("code", [CODE_14, CODE_24, "lower-case code 1"])
def test_the_preview_qr_has_the_module_count_the_layout_budgets(code):
    matrix = qr_matrix(code)
    assert len(matrix) == qr_modules(code) and all(len(row) == len(matrix) for row in matrix)
    # Finder patterns in three corners.
    for x, y in ((0, 0), (len(matrix) - 7, 0), (0, len(matrix) - 7)):
        assert all(matrix[y][x + i] for i in range(7)) and all(matrix[y + i][x] for i in range(7))


def test_the_row_preview_is_a_203_dpi_bitmap_of_the_row(qapp):
    image = row_image(render_tspl(make_content(), HELETT_ROW))
    assert (image.width(), image.height()) == (HELETT_ROW.row_width_dots, CELL_H)
    dark = image.pixelColor(8 + 16, 16)  # top-left finder module of the first QR
    assert dark.lightness() < 50


# ---- Bluetooth transport -------------------------------------------------------------------


class FakeSocket:
    def __init__(self, fail_connect=None, replies=(), on_close=None):
        self.fail_connect = fail_connect
        self.replies = list(replies)
        self.sent = b""
        self.connected_to = None
        self.closed = False

    def settimeout(self, _seconds):
        pass

    def connect(self, address):
        if self.fail_connect:
            raise self.fail_connect
        self.connected_to = address

    def sendall(self, data):
        self.sent += data

    def recv(self, _size):
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        raise TimeoutError

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def factory(*sockets):
    queue = list(sockets)
    return lambda: queue.pop(0)


def test_ebusy_releases_the_leftover_link_and_retries():
    released = []
    busy = FakeSocket(fail_connect=OSError(errno.EBUSY, "Device or resource busy"))
    good = FakeSocket()
    printer = BluetoothPrinter(MAC, socket_factory=factory(busy, good),
                               release_link=lambda address, _timeout: released.append(address))
    printer.send(b"PRINT 1,1\r\n")
    assert released == [MAC]
    assert good.sent == b"PRINT 1,1\r\n" and good.closed


def test_a_link_that_stays_busy_gives_up_with_the_recovery_command():
    sockets = [FakeSocket(fail_connect=OSError(errno.EBUSY, "Device or resource busy"))
               for _ in range(3)]
    printer = BluetoothPrinter(MAC, socket_factory=factory(*sockets),
                               release_link=lambda *_: None)
    with pytest.raises(PrinterError, match="bluetoothctl power off"):
        printer.send(b"x")


def test_the_printer_is_found_again_after_it_was_switched_off_and_on():
    off = FakeSocket(fail_connect=OSError(errno.EHOSTDOWN, "Host is down"))
    on = FakeSocket()
    printer = BluetoothPrinter(MAC, socket_factory=factory(off, on), release_link=lambda *_: None)
    with pytest.raises(PrinterError, match="switched on and in range"):
        printer.send(b"first")
    printer.send(b"second")
    assert on.sent == b"second"


def test_a_tspl_printer_is_asked_for_its_status_before_and_after_the_label():
    sock = FakeSocket(replies=[b"\x00", b"\x20"])
    BluetoothPrinter(MAC, socket_factory=lambda: sock, status_query=b"\x1b!?").send(b"LABEL")
    assert sock.sent == b"\x1b!?LABEL\x1b!?"


@pytest.mark.parametrize(
    ("status", "reason"),
    [(b"\x04", "out of paper"), (b"\x01", "head open"), (b"\x02", "paper jam"),
     (b"\x10", "paused"), (b"\x80", "printer error")],
)
def test_a_printer_fault_reported_before_printing_is_a_printer_error(status, reason):
    sock = FakeSocket(replies=[status])
    printer = BluetoothPrinter(MAC, socket_factory=lambda: sock, status_query=b"\x1b!?")
    with pytest.raises(PrinterError, match=reason):
        printer.send(b"LABEL")
    assert b"LABEL" not in sock.sent


def test_a_printer_that_does_not_answer_the_status_query_still_gets_the_label():
    sock = FakeSocket(replies=[TimeoutError(), TimeoutError()])
    printer = BluetoothPrinter(MAC, socket_factory=lambda: sock, status_query=b"\x1b!?",
                               timeout_seconds=0.2)
    printer.send(b"LABEL")
    assert b"LABEL" in sock.sent


def test_the_whole_send_stays_within_the_print_deadline():
    clock = iter([0.0, 0.0, 11.0, 11.0, 11.0, 11.0])
    busy = FakeSocket(fail_connect=OSError(errno.EBUSY, "Device or resource busy"))
    printer = BluetoothPrinter(MAC, socket_factory=factory(busy, FakeSocket()),
                               release_link=lambda *_: None, clock=lambda: next(clock))
    with pytest.raises(PrinterError, match="did not take the label within 10 s"):
        printer.send(b"x")


def test_a_tspl_station_asks_its_bluetooth_printer_for_status_on_the_configured_channel():
    from packstation import __main__ as entry
    from packstation.devices import DeviceChoice

    printer = entry.build_printer_for(DeviceChoice("bluetooth", MAC), "tspl", channel=2)
    assert printer.status_query == b"\x1b!?" and printer.channel == 2
    assert entry.build_printer_for(DeviceChoice("bluetooth", MAC)).status_query is None


def test_the_printer_channel_is_read_from_the_config(tmp_path):
    from packstation import __main__ as entry

    path = write_config(tmp_path, printer_kind="bluetooth", printer_port=MAC, printer_channel=1,
                        label_language="tspl")
    options = entry.DeviceOptions.from_file(path)
    assert options.printer_channel == 1 and options.label_language == "tspl"
