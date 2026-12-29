"""One rule for showing a weight, on screen and on labels."""


def format_weight(grams: float) -> str:
    """Whole grams below a kilogram ("250 g"), else kilograms to the gram ("1.250 kg")."""
    whole = round(grams)
    return f"{whole} g" if abs(whole) < 1000 else f"{whole / 1000:.3f} kg"
