"""Clearly fake operators for tests: low iteration counts keep the suite fast.

The PINs and badge codes below are test values only; they never belong to a real person.
"""

import hashlib

from packstation.operators import BadgeHashing, CachedOperator

TEST_ITERATIONS = 1_000
BADGE_SALT = "00112233445566778899aabbccddeeff"
BADGE_HASHING = BadgeHashing(BADGE_SALT, TEST_ITERATIONS)
ASHA_PIN = "1357"
RAVI_PIN = "2468"
MEERA_PIN = "975310"
ASHA_BADGE = "TEST-BADGE-ASHA"
MEERA_BADGE = "TEST-BADGE-MEERA"


def pbkdf2(secret: str, salt: str, iterations: int = TEST_ITERATIONS) -> str:
    return hashlib.pbkdf2_hmac("sha256", secret.encode(), bytes.fromhex(salt), iterations).hex()


def make_operator(operator_id, name, pin=None, role="Operator", badge=None, salt=None):
    salt = salt or (operator_id.encode().hex() * 4)[:32]
    return CachedOperator(
        operator_id=operator_id,
        full_name=name,
        role=role,
        pin_salt=salt if pin else None,
        pin_iterations=TEST_ITERATIONS if pin else None,
        pin_hash=pbkdf2(pin, salt) if pin else None,
        badge_hash=pbkdf2(badge, BADGE_SALT) if badge else None,
    )


ASHA = make_operator("OP-ASHA", "Asha Kumar", ASHA_PIN, badge=ASHA_BADGE)
RAVI = make_operator("OP-RAVI", "Ravi Shankar", RAVI_PIN)
MEERA = make_operator("OP-MEERA", "Meera Iyer", MEERA_PIN, role="Supervisor", badge=MEERA_BADGE)
TEAM = [ASHA, RAVI, MEERA]


def erp_row(operator: CachedOperator) -> dict:
    """The operator as get_station_operators returns it."""
    return {
        "operator_id": operator.operator_id,
        "full_name": operator.full_name,
        "role": operator.role,
        "pin_salt": operator.pin_salt,
        "pin_iterations": operator.pin_iterations,
        "pin_hash": operator.pin_hash,
        "badge_hash": operator.badge_hash,
    }


def erp_reply(operators=TEAM) -> dict:
    return {
        "operators": [erp_row(operator) for operator in operators],
        "badge_salt": BADGE_SALT,
        "badge_iterations": TEST_ITERATIONS,
    }


def seed_team(store, operators=TEAM) -> None:
    store.save_operators(list(operators), BADGE_HASHING)
