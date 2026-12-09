"""Operator login: the cached operator list, PIN and badge checks, lockout and idle lock.

The ERP stores only salted PBKDF2-SHA256 hashes of PINs and badge codes and sends them to the
station (get_station_operators), so a login works offline. Nothing here ever logs or stores a
PIN or a badge code, and hashes stay in the station database (mode 600).

Every wrong PIN of an operator counts towards a lockout (MAX_WRONG_PINS in a row lock that
operator for LOCKOUT_S), whether it was typed to log in or to confirm as a supervisor. Unknown
badges count station-wide: MAX_UNKNOWN_BADGES within BADGE_WINDOW_S pause badge login (not PIN
login) for BADGE_COOLDOWN_S; a recognised badge does not reset the count. Counts and lockouts are kept
in the store, so a restart does not reset them.
"""

import hashlib
import hmac
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

LOGGER = logging.getLogger(__name__)

OPERATOR, SUPERVISOR = "Operator", "Supervisor"
ROLES = (OPERATOR, SUPERVISOR)
MAX_WRONG_PINS = 5
LOCKOUT_S = 60
MAX_UNKNOWN_BADGES = 10
BADGE_WINDOW_S = 60
BADGE_COOLDOWN_S = 60
MIN_ITERATIONS, MAX_ITERATIONS = 1_000, 5_000_000
PIN_PATTERN = re.compile(r"[0-9]{4,6}", re.ASCII)
# 4+ on purpose: this guards logins with badges already issued; ERPNext requires 8+ for new ones.
BADGE_PATTERN = re.compile(r"[\x21-\x7e]{4,64}", re.ASCII)
HEX_PATTERN = re.compile(r"(?:[0-9a-f]{2})+", re.ASCII)
NAME_LIMIT = 80


@dataclass(frozen=True)
class CachedOperator:
    """One operator as the ERP sent it: the hashes only, never a PIN or badge code."""

    operator_id: str
    full_name: str
    role: str
    pin_salt: str | None = None
    pin_iterations: int | None = None
    pin_hash: str | None = None
    badge_hash: str | None = None

    @property
    def is_supervisor(self) -> bool:
        return self.role == SUPERVISOR

    def tile(self) -> dict:
        """What the login screen shows: no hashes."""
        return {"id": self.operator_id, "name": self.full_name, "supervisor": self.is_supervisor}

    def public(self) -> dict:
        return {"id": self.operator_id, "name": self.full_name, "role": self.role}


@dataclass(frozen=True)
class BadgeHashing:
    """The site-wide badge salt: a scanned badge needs one hash to be looked up."""

    salt: str
    iterations: int


class LoginRefused(ValueError):
    """A login or supervisor confirmation was refused; details go into the command reply."""

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.details = details


def hash_secret(secret: str, salt_hex: str, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", secret.encode(), bytes.fromhex(salt_hex), iterations).hex()


def pin_matches(operator: CachedOperator, pin: object) -> bool:
    """True when the PIN is the operator's; compared in constant time."""
    if operator.pin_hash is None or not isinstance(pin, str) or not PIN_PATTERN.fullmatch(pin):
        return False
    digest = hash_secret(pin, operator.pin_salt, operator.pin_iterations)
    return hmac.compare_digest(digest, operator.pin_hash)


def find_badge(
    operators: list["CachedOperator"], code: str, hashing: BadgeHashing
) -> CachedOperator | None:
    """The operator whose badge this is; every badge hash is compared in constant time."""
    digest = hash_secret(code, hashing.salt, hashing.iterations)
    found = None
    for operator in operators:
        if operator.badge_hash and hmac.compare_digest(digest, operator.badge_hash):
            found = operator
    return found


def _is_hex(value: object) -> bool:
    return isinstance(value, str) and HEX_PATTERN.fullmatch(value) is not None


def _is_iterations(value: object) -> bool:
    return (
        isinstance(value, int) and not isinstance(value, bool)
        and MIN_ITERATIONS <= value <= MAX_ITERATIONS
    )


def read_operator(row: object) -> CachedOperator:
    """One row of get_station_operators; ValueError when the station could not use it."""
    if not isinstance(row, dict):
        raise ValueError("not an object")  # noqa: TRY004 - every row problem is a ValueError
    operator_id, name, role = row.get("operator_id"), row.get("full_name"), row.get("role")
    if not isinstance(operator_id, str) or not operator_id.strip():
        raise ValueError("operator_id is empty")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("full_name is empty")
    if role not in ROLES:
        raise ValueError(f"role {role!r} is unknown")
    pin = (row.get("pin_salt"), row.get("pin_iterations"), row.get("pin_hash"))
    if pin[2] is not None and not (_is_hex(pin[0]) and _is_iterations(pin[1]) and _is_hex(pin[2])):
        raise ValueError("the PIN hash is unusable")
    badge = row.get("badge_hash")
    if badge is not None and not _is_hex(badge):
        raise ValueError("the badge hash is unusable")
    has_pin = pin[2] is not None
    return CachedOperator(
        operator_id=operator_id.strip(),
        full_name=name.strip()[:NAME_LIMIT],
        role=role,
        pin_salt=pin[0] if has_pin else None,
        pin_iterations=pin[1] if has_pin else None,
        pin_hash=pin[2],
        badge_hash=badge,
    )


def parse_operator_reply(message: object) -> tuple[list[CachedOperator], BadgeHashing | None]:
    """The operators of get_station_operators; a bad row is left out and logged (by id only)."""
    if not isinstance(message, dict) or not isinstance(message["operators"], list):
        raise ValueError("operators must be a list")  # noqa: TRY004 - the caller expects ValueError
    operators: list[CachedOperator] = []
    for row in message["operators"]:
        try:
            operator = read_operator(row)
        except ValueError as error:
            row_id = row.get("operator_id") if isinstance(row, dict) else None
            LOGGER.error("Leaving out operator %r: %s", row_id, error)
            continue
        if any(listed.operator_id == operator.operator_id for listed in operators):
            continue
        operators.append(operator)
    salt, iterations = message.get("badge_salt"), message.get("badge_iterations")
    hashing = BadgeHashing(salt, iterations) if _is_hex(salt) and _is_iterations(iterations) else None
    if hashing is None and any(operator.badge_hash for operator in operators):
        LOGGER.error("The ERP sent no usable badge salt: badges cannot be used")
    return operators, hashing


class LoginManager:
    """Who is logged in, and the checks to log in; thread safe.

    Hashing runs outside the state lock (it takes a noticeable time on the Pi) but attempts are
    taken one at a time, so parallel attempts cannot get past the wrong-PIN count.
    """

    def __init__(
        self,
        store,
        required: bool,
        auto_lock_s: float,
        wall_clock: Callable[[], datetime],
        monotonic: Callable[[], float],
    ):
        self._store = store
        self.required = required
        self._auto_lock_s = auto_lock_s
        self._wall_clock = wall_clock
        self._monotonic = monotonic
        self._lock = threading.RLock()
        self._attempts = threading.Lock()
        # Badges have their own lock, so a flood of scans never queues PIN logins behind it.
        self._badge_attempts = threading.Lock()
        self._operators: dict[str, CachedOperator] = {}
        self._hashing: BadgeHashing | None = None
        self._version: object = None
        self._current: CachedOperator | None = None
        self._last_activity = monotonic()
        self._lockouts = store.get_lockouts()
        self._badges = store.get_badge_attempts()
        self.reload()

    @property
    def current(self) -> CachedOperator | None:
        return self._current

    @property
    def is_locked(self) -> bool:
        """Login is required and nobody is logged in: no pack may be counted."""
        return self.required and self._current is None

    @property
    def has_operators(self) -> bool:
        return bool(self._operators)

    def reload(self) -> CachedOperator | None:
        """Pick up a new operator list; returns the operator logged out because they were removed."""
        with self._lock:
            version = self._store.operators_version
            if version == self._version:
                return None
            self._version = version
            self._operators = {op.operator_id: op for op in self._store.get_operators()}
            self._hashing = self._store.get_badge_hashing()
            if self._current is None:
                return None
            refreshed = self._operators.get(self._current.operator_id)
            if refreshed is not None:
                self._current = refreshed
                return None
            removed, self._current = self._current, None
            self._store.add_event("operator_removed", removed.operator_id)
            LOGGER.warning("Operator %s is no longer allowed here: logged out", removed.operator_id)
            return removed

    def tiles(self) -> list[dict]:
        with self._lock:
            ordered = sorted(self._operators.values(), key=lambda op: op.full_name.casefold())
            return [operator.tile() for operator in ordered]

    def lockouts(self) -> dict[str, int]:
        """Seconds left (rounded up) of every operator locked out now."""
        with self._lock:
            result = {}
            for operator_id in list(self._lockouts):
                seconds = self._locked_for(operator_id)
                if seconds:
                    result[operator_id] = seconds
            return result

    def badge_cooldown(self) -> int:
        """Seconds (rounded up) until badge login works again after a flood of unknown badges."""
        with self._lock:
            return self._badge_locked_for()

    def touch(self) -> None:
        """A touch or a pack: the idle lock starts counting again."""
        with self._lock:
            self._last_activity = self._monotonic()

    def lock_if_idle(self) -> CachedOperator | None:
        """Log out after auto_lock_s without a pack or a touch; returns who was locked out."""
        with self._lock:
            if self._current is None or self._auto_lock_s <= 0:
                return None
            if self._monotonic() - self._last_activity < self._auto_lock_s:
                return None
            locked, self._current = self._current, None
            self._store.add_event("auto_lock", locked.operator_id)
            LOGGER.info("Screen locked after %g min idle (%s)", self._auto_lock_s / 60, locked.operator_id)
            return locked

    def logout(self, kind: str = "logout") -> CachedOperator | None:
        with self._lock:
            leaving, self._current = self._current, None
            if leaving is not None:
                self._store.add_event(kind, leaving.operator_id)
                LOGGER.info("Operator %s logged out", leaving.operator_id)
            return leaving

    def login(self, operator_id: object, pin: object) -> CachedOperator:
        """Log in with a PIN; a wrong PIN counts towards the operator's lockout."""
        self._require_login()
        operator = self._check_pin(operator_id, pin)
        return self._start(operator)

    def login_badge(self, code: object) -> CachedOperator:
        """Log in with a scanned badge; another operator's badge takes over the session."""
        self._require_login()
        return self._start(self._check_badge(code))

    def confirm_supervisor(
        self, operator_id: object = None, pin: object = None, badge: object = None
    ) -> CachedOperator:
        """A supervisor's PIN or badge for one action; the logged-in operator stays."""
        if badge:
            operator = self._check_badge(badge)
        elif operator_id and pin:
            operator = self._check_pin(operator_id, pin)
        else:
            raise LoginRefused("A supervisor must confirm this")
        if not operator.is_supervisor:
            raise LoginRefused(f"{operator.full_name} is not a supervisor")
        return operator

    def _require_login(self) -> None:
        if not self.required:
            raise ValueError("Login is not used at this station")

    def _start(self, operator: CachedOperator) -> CachedOperator:
        with self._lock:
            operator = self._still_allowed(operator)
            if self._current is not None and self._current.operator_id != operator.operator_id:
                self.logout()
            if self._current is None:
                self._store.add_event("login", operator.operator_id)
                LOGGER.info("Operator %s logged in", operator.operator_id)
            self._current = operator
            self._last_activity = self._monotonic()
            return operator

    def _check_pin(self, operator_id: object, pin: object) -> CachedOperator:
        with self._attempts:
            with self._lock:
                operator = self._operators.get(operator_id) if isinstance(operator_id, str) else None
                if operator is None:
                    raise LoginRefused("This operator is not known at this station")
                seconds = self._locked_for(operator.operator_id)
                if seconds:
                    raise LoginRefused(
                        f"Too many wrong PINs - try again in {seconds} s", locked_s=seconds
                    )
                if operator.pin_hash is None:
                    raise LoginRefused(f"No PIN set for {operator.full_name} - scan your badge")
            is_right = pin_matches(operator, pin)
            with self._lock:
                checked = self._record_attempt(operator, is_right)
                return self._still_allowed(checked)

    def _still_allowed(self, operator: CachedOperator) -> CachedOperator:
        """The operator as cached now: a pull during the (slow) hash may have removed them,
        changed their role or replaced their PIN or badge. Call with _lock held."""
        fresh = self._operators.get(operator.operator_id)
        if fresh is None:
            raise LoginRefused(f"{operator.full_name} is no longer allowed at this station")
        if (fresh.pin_hash, fresh.badge_hash) != (operator.pin_hash, operator.badge_hash):
            raise LoginRefused("The PIN or badge was just changed in ERP - try again")
        return fresh

    def _record_attempt(self, operator: CachedOperator, is_right: bool) -> CachedOperator:
        operator_id = operator.operator_id
        if is_right:
            if operator_id in self._lockouts:
                del self._lockouts[operator_id]
                self._store.clear_lockout(operator_id)
            return operator
        failures, _until = self._lockouts.get(operator_id, (0, None))
        failures += 1
        if failures >= MAX_WRONG_PINS:
            until = self._wall_clock() + timedelta(seconds=LOCKOUT_S)
            self._lockouts[operator_id] = (0, until)
            self._store.set_lockout(operator_id, 0, until)
            self._store.add_event("lockout", operator_id)
            LOGGER.warning("Operator %s locked for %d s after wrong PINs", operator_id, LOCKOUT_S)
            raise LoginRefused(
                f"Too many wrong PINs - locked for {LOCKOUT_S} s", locked_s=LOCKOUT_S
            )
        self._lockouts[operator_id] = (failures, None)
        self._store.set_lockout(operator_id, failures, None)
        self._store.add_event("pin_rejected", operator_id)
        left = MAX_WRONG_PINS - failures
        raise LoginRefused(
            f"Wrong PIN - {left} {'try' if left == 1 else 'tries'} left", attempts_left=left
        )

    def _locked_for(self, operator_id: str) -> int:
        """Seconds left of a lockout; a clock set back never makes it longer than LOCKOUT_S."""
        _failures, until = self._lockouts.get(operator_id, (0, None))
        if until is None:
            return 0
        left = (until - self._wall_clock()).total_seconds()
        if left <= 0:
            del self._lockouts[operator_id]
            self._store.clear_lockout(operator_id)
            return 0
        if left > LOCKOUT_S:
            until = self._wall_clock() + timedelta(seconds=LOCKOUT_S)
            self._lockouts[operator_id] = (0, until)
            self._store.set_lockout(operator_id, 0, until)
            left = LOCKOUT_S
        return int(-(-left // 1))

    def _check_badge(self, code: object) -> CachedOperator:
        if not isinstance(code, str) or not BADGE_PATTERN.fullmatch(code):
            raise LoginRefused("Badge not recognised")
        with self._badge_attempts:
            with self._lock:
                seconds = self._badge_locked_for()
                if seconds:
                    raise self._badge_paused(seconds)
                hashing, operators = self._hashing, list(self._operators.values())
            if hashing is None:
                raise LoginRefused("Badges are not set up here - log in with your PIN")
            operator = find_badge(operators, code, hashing)
            with self._lock:
                if operator is None:
                    self._record_unknown_badge()
                # A recognised badge does not reset the count: otherwise a badge holder could
                # guess forever by scanning their own badge every few tries. The window forgets
                # old misses on its own.
                return self._still_allowed(operator)

    def _record_unknown_badge(self) -> None:
        """Count an unknown badge; the journal gets at most MAX_UNKNOWN_BADGES per window plus
        one cooldown entry, so a flood cannot grow it without bound."""
        now = self._wall_clock()
        failures, since, _until = self._badges
        if since is None or not timedelta(0) <= now - since < timedelta(seconds=BADGE_WINDOW_S):
            failures, since = 0, now
        failures += 1
        self._store.add_event("badge_rejected", None)
        if failures >= MAX_UNKNOWN_BADGES:
            until = now + timedelta(seconds=BADGE_COOLDOWN_S)
            self._badges = (0, None, until)
            self._store.set_badge_attempts(0, None, until)
            self._store.add_event("badge_cooldown", None, detail=f"{failures} unknown badges")
            LOGGER.warning("Badge login paused for %d s after %d unknown badges",
                           BADGE_COOLDOWN_S, failures)
            raise self._badge_paused(BADGE_COOLDOWN_S)
        self._badges = (failures, since, None)
        self._store.set_badge_attempts(failures, since, None)
        raise LoginRefused("Badge not recognised")

    @staticmethod
    def _badge_paused(seconds: int) -> LoginRefused:
        return LoginRefused(
            f"Too many unknown badges - badge login paused for {seconds} s, use your PIN",
            badge_locked_s=seconds,
        )

    def _badge_locked_for(self) -> int:
        """Seconds left of the badge cooldown; a clock set back never makes it longer."""
        failures, since, until = self._badges
        if until is None:
            return 0
        now = self._wall_clock()
        left = (until - now).total_seconds()
        if left <= 0:
            self._badges = (0, None, None)
            self._store.set_badge_attempts(0, None, None)
            return 0
        if left > BADGE_COOLDOWN_S:
            until = now + timedelta(seconds=BADGE_COOLDOWN_S)
            self._badges = (failures, since, until)
            self._store.set_badge_attempts(failures, since, until)
            left = BADGE_COOLDOWN_S
        return int(-(-left // 1))


class BadgeCapture:
    """Tells a badge scanner (a keyboard sending a fast burst of keys and Enter) from typing.

    Keys more than max_gap_s apart start a new burst; Enter ends it. A burst of min_length to
    max_length characters is a badge code; anything else is dropped.
    """

    def __init__(self, max_gap_s: float = 0.1, min_length: int = 4, max_length: int = 64):
        self._max_gap_s = max_gap_s
        self._min_length = min_length
        self._max_length = max_length
        self._buffer: list[str] = []
        self._last_at: float | None = None

    def feed(self, character: str, now: float) -> None:
        if self._last_at is None or now - self._last_at > self._max_gap_s:
            self._buffer = []
        self._last_at = now
        if len(self._buffer) <= self._max_length:
            self._buffer.append(character)

    def enter(self, now: float) -> str | None:
        """The code when Enter ends a fast burst; the buffer is emptied either way."""
        is_burst = self._last_at is not None and now - self._last_at <= self._max_gap_s
        code = "".join(self._buffer)
        self._buffer, self._last_at = [], None
        if is_burst and self._min_length <= len(code) <= self._max_length:
            return code
        return None

    def reset(self) -> None:
        self._buffer, self._last_at = [], None
