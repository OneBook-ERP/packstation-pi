import re

from packstation.codes import generate_carton_code

CODE_PATTERN = re.compile(r"^STN1-[A-HJ-NP-Z2-9]{10}$")


def test_codes_are_unique_in_100k():
    codes = {generate_carton_code("STN1") for _ in range(100_000)}
    assert len(codes) == 100_000
    assert all(CODE_PATTERN.match(code) for code in codes)


def test_code_is_station_prefixed_and_has_no_ambiguous_characters():
    code = generate_carton_code("STN1")
    suffix = code.split("-", 1)[1]
    assert code.startswith("STN1-")
    assert not set(suffix) & set("01OIl")
    assert code == code.upper()
