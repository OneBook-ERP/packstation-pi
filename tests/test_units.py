from packstation.printing.label import format_weight as label_weight
from packstation.ui.items import target_text
from packstation.units import format_weight


def test_below_a_kilogram_is_shown_in_grams():
    assert format_weight(0) == "0 g"
    assert format_weight(250) == "250 g"
    assert format_weight(999) == "999 g"


def test_a_kilogram_and_more_is_shown_in_kilograms():
    assert format_weight(1000) == "1.000 kg"
    assert format_weight(4520) == "4.520 kg"


def test_negative_and_fractional_readings():
    assert format_weight(-5) == "-5 g"
    assert format_weight(-1200) == "-1.200 kg"
    assert format_weight(999.6) == "1.000 kg"


def test_the_printed_label_and_item_target_follow_the_rule():
    assert label_weight(250) == "250 g"
    assert target_text({"target_g": 500, "tolerance_g": 20}) == "Target 500 g +- 20 g"
