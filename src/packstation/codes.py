"""Carton code generation."""

import secrets

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
SUFFIX_LENGTH = 10


def generate_carton_code(station_code: str) -> str:
    """Return a station-prefixed code of unambiguous uppercase characters."""
    suffix = "".join(secrets.choice(ALPHABET) for _ in range(SUFFIX_LENGTH))
    return f"{station_code}-{suffix}"
