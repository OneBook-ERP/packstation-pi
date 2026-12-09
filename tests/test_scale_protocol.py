"""Scale line protocols (Task 12): the OPAL kilogram stream and the labelled weight line."""

import logging
from pathlib import Path

import pytest

from packstation.scale.protocols import PROTOCOLS, default_protocol, make_parser
from packstation.scale.protocols.opal import OpalKgParser
from packstation.scale.protocols.weight_unit import parse_weight_line

FIXTURE = Path(__file__).parent / "fixtures" / "opal004.txt"


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def feed(parser, clock, lines, step_s=0.1):
    readings = []
    for line in lines:
        clock.now += step_s
        readings.append(parser(line))
    return readings


# --- OPAL: captured from OPAL004 over RFCOMM channel 1 ----------------------------------------


def test_every_captured_opal004_line_reads_as_125_grams():
    lines = FIXTURE.read_bytes().splitlines(keepends=True)
    assert len(lines) >= 20
    assert all(line.endswith(b"\r\n") for line in lines)
    clock = Clock()

    readings = feed(OpalKgParser(clock=clock), clock, lines)

    assert {reading.weight_g for reading in readings} == {125}
    assert readings[-1].is_stable is True
    assert readings[-1].received_at == clock.now


@pytest.mark.parametrize(
    ("line", "grams"),
    [
        (b"0.125\r\n", 125),
        (b"0.125\n", 125),
        (b"0.125\r", 125),
        (b"0.000\r\n", 0),
        (b"0.005\r\n", 5),
        (b"4.500\r\n", 4500),
        (b"  4.495  \r\n", 4495),
        (b"-0.005\r\n", -5),
        (b"+1.000\r\n", 1000),
        (b"0.125kg\r\n", 125),
        (b"0.125 kg\r\n", 125),
        (b"0.125 KG\r\n", 125),
        (b"125 g\r\n", 125),
        (b"124.6g\r\n", 125),
        (b"0.0125 kg\r\n", 13),
        (b"12 kg\r\n", 12000),
    ],
)
def test_opal_lines_are_kilograms_rounded_to_whole_grams(line, grams):
    assert OpalKgParser()(line).weight_g == grams


@pytest.mark.parametrize("line", [b"\r\n", b"\n", b"   \r\n", b""])
def test_an_empty_opal_line_is_skipped_quietly(line):
    assert OpalKgParser()(line) is None


@pytest.mark.parametrize(
    "line",
    [b"abc\r\n", b"0.12.5\r\n", b"\xff\xfe\r\n", b"0.125 lb\r\n", b"ST,GS,\r\n", b"--.---\r\n",
     b"OL\r\n", b"1e3\r\n", b"nan\r\n", b"0,125\r\n", b"5000.000\r\n", b"0.1 25\r\n",
     # without a unit the scale always sends three decimals; a line cut short is refused
     b"25\r\n", b"5\r\n", b"525\r\n", b".525\r\n", b"4.52\r\n", b"0.0125\r\n", b"12\r\n"],
)
def test_anything_else_is_a_parse_failure(line):
    with pytest.raises(ValueError):
        OpalKgParser()(line)


def test_a_steady_opal_stream_is_stable_after_a_short_settle():
    clock = Clock()
    parser = OpalKgParser(clock=clock)

    readings = feed(parser, clock, [b"4.500\r\n"] * 6)

    assert readings[0].is_stable is False  # no history yet
    assert readings[-1].is_stable is True


def test_five_gram_noise_still_counts_as_stable():
    clock = Clock()
    parser = OpalKgParser(clock=clock)

    readings = feed(parser, clock, [b"0.000\r\n", b"0.005\r\n"] * 4)

    assert readings[-1].is_stable is True


def test_a_moving_weight_is_not_stable_until_it_settles():
    clock = Clock()
    parser = OpalKgParser(clock=clock)
    feed(parser, clock, [b"0.000\r\n"] * 5)

    moving = feed(parser, clock, [b"1.200\r\n", b"3.900\r\n", b"4.600\r\n", b"4.480\r\n"])
    settled = feed(parser, clock, [b"4.500\r\n", b"4.505\r\n", b"4.500\r\n", b"4.500\r\n",
                                   b"4.505\r\n", b"4.500\r\n"])

    assert not any(reading.is_stable for reading in moving)
    assert settled[-1].is_stable is True


def test_a_burst_of_buffered_lines_is_not_stable_on_its_own():
    clock = Clock()
    parser = OpalKgParser(clock=clock)

    readings = feed(parser, clock, [b"0.125\r\n"] * 10, step_s=0.0)

    assert readings[-1].is_stable is False


# --- the labelled weight line (kept for existing serial scales) -------------------------------


def test_the_labelled_weight_line_still_reads_units_and_the_unstable_flag():
    assert parse_weight_line(b"ST,GS, 1.012 kg\r\n").weight_g == 1012
    assert parse_weight_line(b"ST,GS, 1.012 kg\r\n").is_stable is True
    assert parse_weight_line(b"US,GS,  250 g\r\n").is_stable is False
    assert parse_weight_line(b"0.125\r\n") is None


# --- choosing a protocol -----------------------------------------------------------------------


def test_the_protocols_are_named():
    assert set(PROTOCOLS) == {"opal_kg", "weight_unit"}


def test_bluetooth_scales_default_to_opal_and_wired_ones_keep_the_labelled_line():
    assert default_protocol(is_bluetooth=True) == "opal_kg"
    assert default_protocol(is_bluetooth=False) == "weight_unit"


def test_make_parser_gives_a_fresh_parser_for_each_scale():
    first, second = make_parser("opal_kg"), make_parser("opal_kg")

    assert isinstance(first, OpalKgParser)
    assert first is not second
    assert make_parser("weight_unit") is parse_weight_line


def test_an_unknown_protocol_is_refused_with_the_known_names():
    with pytest.raises(ValueError, match="opal_kg"):
        make_parser("mettler")


def test_the_parser_never_logs(caplog):
    caplog.set_level(logging.DEBUG)
    parser = OpalKgParser()
    parser(b"0.125\r\n")
    with pytest.raises(ValueError):
        parser(b"junk\r\n")
    assert caplog.records == []
