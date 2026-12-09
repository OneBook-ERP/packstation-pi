"""Operator cache, PIN and badge checks, lockout and idle lock (no service, no Qt)."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from operator_fixtures import (
    ASHA,
    ASHA_BADGE,
    ASHA_PIN,
    BADGE_HASHING,
    MEERA,
    MEERA_BADGE,
    MEERA_PIN,
    RAVI,
    RAVI_PIN,
    TEAM,
    erp_reply,
    erp_row,
    seed_team,
)

from packstation import operators as operators_module
from packstation.config import StationConfig
from packstation.operators import (
    BADGE_COOLDOWN_S,
    LOCKOUT_S,
    MAX_UNKNOWN_BADGES,
    MAX_WRONG_PINS,
    BadgeCapture,
    LoginManager,
    LoginRefused,
    parse_operator_reply,
    pin_matches,
)
from packstation.store import CartonStore


class Clocks:
    def __init__(self):
        self.wall = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
        self.mono = 1000.0

    def advance(self, seconds):
        self.wall += timedelta(seconds=seconds)
        self.mono += seconds


@pytest.fixture
def clocks():
    return Clocks()


@pytest.fixture
def store(tmp_path):
    store = CartonStore(tmp_path / "station.db", station_code="PS-1")
    seed_team(store)
    return store


def manager(store, clocks, required=True, auto_lock_s=15 * 60):
    return LoginManager(
        store, required=required, auto_lock_s=auto_lock_s,
        wall_clock=lambda: clocks.wall, monotonic=lambda: clocks.mono,
    )


# --- hashes and parsing -------------------------------------------------------------------------


def test_pin_matches_only_the_right_pin():
    assert pin_matches(ASHA, ASHA_PIN)
    assert not pin_matches(ASHA, RAVI_PIN)
    assert not pin_matches(ASHA, "")
    assert not pin_matches(ASHA, None)
    assert not pin_matches(ASHA, 1357)


def test_pin_check_uses_a_constant_time_compare(monkeypatch):
    calls = []
    from packstation import operators

    real = operators.hmac.compare_digest
    monkeypatch.setattr(operators.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b))
    pin_matches(ASHA, ASHA_PIN)
    assert calls


def test_parse_reads_the_erp_reply():
    operators, hashing = parse_operator_reply(erp_reply())
    assert operators == TEAM
    assert hashing == BADGE_HASHING


def test_parse_leaves_out_bad_rows_but_keeps_the_rest():
    rows = [erp_row(ASHA), {"operator_id": "", "full_name": "x", "role": "Operator"},
            {**erp_row(RAVI), "pin_iterations": 10}, {**erp_row(RAVI), "role": "Boss"},
            {**erp_row(MEERA), "pin_hash": "not-hex"}, "junk",
            {**erp_row(ASHA), "full_name": "Duplicate"}]
    operators, _ = parse_operator_reply({"operators": rows, "badge_salt": "ab" * 16,
                                         "badge_iterations": 1000})
    assert [operator.operator_id for operator in operators] == ["OP-ASHA"]


def test_parse_refuses_a_reply_without_an_operator_list():
    for message in ({}, {"operators": "x"}, [], None):
        with pytest.raises((ValueError, TypeError, KeyError)):
            parse_operator_reply(message)


def test_parse_drops_badges_when_the_badge_salt_is_unusable():
    operators, hashing = parse_operator_reply({**erp_reply(), "badge_iterations": 10**9})
    assert hashing is None
    assert len(operators) == 3


# --- store --------------------------------------------------------------------------------------


def test_store_keeps_the_operator_cache_across_restarts(tmp_path, store):
    reopened = CartonStore(tmp_path / "station.db", station_code="PS-1")
    assert reopened.get_operators() == TEAM
    assert reopened.get_badge_hashing() == BADGE_HASHING
    assert reopened.operators_pulled_at() is not None


def test_saving_the_same_operators_again_changes_nothing(store):
    version = store.operators_version
    seed_team(store)
    assert store.operators_version == version
    seed_team(store, [ASHA])
    assert store.operators_version != version
    assert store.get_operators() == [ASHA]


def test_a_fresh_store_has_no_operators(tmp_path):
    fresh = CartonStore(tmp_path / "fresh.db")
    assert fresh.get_operators() == []
    assert fresh.get_badge_hashing() is None
    assert fresh.operators_pulled_at() is None


def test_store_database_is_private_to_the_station_user(tmp_path, store):
    assert (tmp_path / "station.db").stat().st_mode & 0o077 == 0


def test_old_database_gains_operator_columns(tmp_path):
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE cartons (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE,"
        " item TEXT NOT NULL, target_g REAL NOT NULL, tolerance_g REAL NOT NULL,"
        " packs_per_carton INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'open',"
        " is_partial INTEGER NOT NULL DEFAULT 0, opened_at TEXT NOT NULL, closed_at TEXT,"
        " printed_at TEXT, reprint_count INTEGER NOT NULL DEFAULT 0, synced INTEGER NOT NULL DEFAULT 0);"
        "CREATE TABLE reprints (id INTEGER PRIMARY KEY AUTOINCREMENT, carton_id INTEGER NOT NULL,"
        " reprinted_at TEXT NOT NULL);"
        "CREATE TABLE item_switches (id INTEGER PRIMARY KEY AUTOINCREMENT, switched_at TEXT NOT NULL,"
        " old_item TEXT, new_item TEXT NOT NULL);"
        "INSERT INTO cartons (code, item, target_g, tolerance_g, packs_per_carton, opened_at)"
        " VALUES ('OLD-1', 'I', 1000, 20, 10, '2026-12-01T00:00:00+00:00');"
    )
    connection.commit()
    connection.close()
    store = CartonStore(path)
    carton = store.current_open_carton()
    assert (carton.operator_id, carton.operator_name, carton.closed_by_id) == (None, None, None)
    store.add_pack(carton.id, 1000)
    store.close_carton(carton.id, True, closed_by_id="OP-RAVI")
    store.mark_reprinted(carton.id, operator_id="OP-RAVI")
    assert store.reprint_log(carton.id) == [("OP-RAVI",)]
    assert store.last_closed_carton().closed_by_id == "OP-RAVI"


def test_cartons_record_who_opened_closed_reprinted_and_skipped(store):
    carton = store.open_carton("I", 1000, 20, 10, "Item", 1, operator_id="OP-ASHA",
                               operator_name="Asha Kumar")
    store.add_pack(carton.id, 1000)
    closed = store.close_carton(carton.id, True, closed_by_id="OP-RAVI")
    assert (closed.operator_id, closed.operator_name, closed.closed_by_id) == (
        "OP-ASHA", "Asha Kumar", "OP-RAVI")
    store.skip_label(carton.id, "by hand", skipped_by="OP-MEERA")
    assert store.last_closed_carton().label_skipped_by == "OP-MEERA"
    store.mark_reprinted(carton.id, operator_id="OP-ASHA")
    assert store.reprint_log(carton.id) == [("OP-ASHA",)]


def test_item_switches_record_who_switched(store):
    config = {"item": "A", "item_name": "A", "target_g": 1, "tolerance_g": 0, "packs_per_carton": 1}
    store.set_active_item(config)
    store.set_active_item({**config, "item": "B"}, operator_id="OP-MEERA")
    assert [entry[3] for entry in store.item_switch_log()] == [None, "OP-MEERA"]


def test_journal_entries_are_kept_in_order(store):
    store.add_event("login", "OP-ASHA")
    store.add_event("handover", "OP-RAVI", carton_code="PS-1-X", detail="from OP-ASHA")
    assert [(kind, operator, code, detail) for _at, kind, operator, code, detail in store.events()] == [
        ("login", "OP-ASHA", None, None), ("handover", "OP-RAVI", "PS-1-X", "from OP-ASHA")]


# --- login --------------------------------------------------------------------------------------


def test_nobody_is_logged_in_after_start(store, clocks):
    login = manager(store, clocks)
    assert login.current is None
    assert login.is_locked
    assert login.tiles() == [
        {"id": "OP-ASHA", "name": "Asha Kumar", "supervisor": False},
        {"id": "OP-MEERA", "name": "Meera Iyer", "supervisor": True},
        {"id": "OP-RAVI", "name": "Ravi Shankar", "supervisor": False},
    ]


def test_without_required_login_the_station_is_never_locked(store, clocks):
    login = manager(store, clocks, required=False)
    assert not login.is_locked
    with pytest.raises(ValueError, match="not used"):
        login.login("OP-ASHA", ASHA_PIN)


def test_right_pin_logs_in_and_is_journalled(store, clocks):
    login = manager(store, clocks)
    assert login.login("OP-ASHA", ASHA_PIN) == ASHA
    assert login.current == ASHA
    assert not login.is_locked
    assert [event[1:3] for event in store.events()] == [("login", "OP-ASHA")]


def test_wrong_pin_is_refused_with_the_tries_left(store, clocks):
    login = manager(store, clocks)
    with pytest.raises(LoginRefused) as refused:
        login.login("OP-ASHA", RAVI_PIN)
    assert refused.value.details == {"attempts_left": MAX_WRONG_PINS - 1}
    assert "Wrong PIN" in str(refused.value)
    assert login.current is None
    assert [event[1:3] for event in store.events()] == [("pin_rejected", "OP-ASHA")]


def test_five_wrong_pins_lock_the_operator_for_a_minute(store, clocks):
    login = manager(store, clocks)
    for _ in range(MAX_WRONG_PINS - 1):
        with pytest.raises(LoginRefused):
            login.login("OP-ASHA", "0000")
    with pytest.raises(LoginRefused) as refused:
        login.login("OP-ASHA", "0000")
    assert refused.value.details["locked_s"] == LOCKOUT_S
    with pytest.raises(LoginRefused, match="try again in 60 s"):
        login.login("OP-ASHA", ASHA_PIN)
    assert login.lockouts() == {"OP-ASHA": 60}
    assert login.login("OP-RAVI", RAVI_PIN) == RAVI  # others are not locked
    clocks.advance(59.2)
    assert login.lockouts() == {"OP-ASHA": 1}
    clocks.advance(1)
    assert login.lockouts() == {}
    assert login.login("OP-ASHA", ASHA_PIN) == ASHA
    assert ("lockout", "OP-ASHA") in [event[1:3] for event in store.events()]


def test_a_lockout_survives_a_restart(store, clocks):
    login = manager(store, clocks)
    for _ in range(MAX_WRONG_PINS):
        with pytest.raises(LoginRefused):
            login.login("OP-ASHA", "0000")
    restarted = manager(store, clocks)
    with pytest.raises(LoginRefused, match="try again"):
        restarted.login("OP-ASHA", ASHA_PIN)
    assert restarted.lockouts() == {"OP-ASHA": 60}


def test_wrong_pins_before_a_restart_still_count(store, clocks):
    login = manager(store, clocks)
    for _ in range(MAX_WRONG_PINS - 1):
        with pytest.raises(LoginRefused):
            login.login("OP-ASHA", "0000")
    with pytest.raises(LoginRefused) as refused:
        manager(store, clocks).login("OP-ASHA", "0000")
    assert refused.value.details["locked_s"] == LOCKOUT_S


def test_a_clock_jump_never_makes_a_lockout_longer_than_a_minute(store, clocks):
    login = manager(store, clocks)
    for _ in range(MAX_WRONG_PINS):
        with pytest.raises(LoginRefused):
            login.login("OP-ASHA", "0000")
    clocks.wall -= timedelta(days=2)  # the Pi's clock set back (no RTC)
    assert login.lockouts() == {"OP-ASHA": 60}


def test_a_right_pin_clears_the_wrong_count(store, clocks):
    login = manager(store, clocks)
    for _ in range(MAX_WRONG_PINS - 1):
        with pytest.raises(LoginRefused):
            login.login("OP-ASHA", "0000")
    login.login("OP-ASHA", ASHA_PIN)
    login.logout()
    with pytest.raises(LoginRefused) as refused:
        login.login("OP-ASHA", "0000")
    assert refused.value.details == {"attempts_left": MAX_WRONG_PINS - 1}


def test_unknown_operator_and_operator_without_pin_are_refused(store, clocks):
    seed_team(store, [*TEAM, ASHA.__class__("OP-NOPIN", "No Pin", "Operator", badge_hash="ab" * 32)])
    login = manager(store, clocks)
    with pytest.raises(LoginRefused, match="not known"):
        login.login("OP-GHOST", ASHA_PIN)
    with pytest.raises(LoginRefused, match="scan your badge"):
        login.login("OP-NOPIN", ASHA_PIN)


def test_badge_logs_in_the_badge_owner(store, clocks):
    login = manager(store, clocks)
    assert login.login_badge(ASHA_BADGE) == ASHA
    with pytest.raises(LoginRefused, match="not recognised"):
        login.login_badge("TEST-BADGE-NOBODY")
    assert login.current == ASHA  # a wrong badge changes nothing
    assert login.login_badge(MEERA_BADGE) == MEERA  # the next badge takes over
    kinds = [event[1:3] for event in store.events()]
    assert kinds == [("login", "OP-ASHA"), ("badge_rejected", None), ("logout", "OP-ASHA"),
                     ("login", "OP-MEERA")]


def test_badges_need_the_badge_salt(tmp_path, clocks):
    store = CartonStore(tmp_path / "s.db")
    store.save_operators(TEAM, None)
    with pytest.raises(LoginRefused, match="PIN"):
        manager(store, clocks).login_badge(ASHA_BADGE)


def test_logout_and_idle_lock(store, clocks):
    login = manager(store, clocks, auto_lock_s=60)
    login.login("OP-ASHA", ASHA_PIN)
    clocks.advance(59)
    assert login.lock_if_idle() is None
    login.touch()
    clocks.advance(59)
    assert login.lock_if_idle() is None
    clocks.advance(1)
    assert login.lock_if_idle() == ASHA
    assert login.current is None
    login.login("OP-RAVI", RAVI_PIN)
    assert login.logout() == RAVI
    assert login.logout() is None
    assert [event[1:3] for event in store.events()][-3:] == [
        ("auto_lock", "OP-ASHA"), ("login", "OP-RAVI"), ("logout", "OP-RAVI")]


def test_auto_lock_zero_never_locks(store, clocks):
    login = manager(store, clocks, auto_lock_s=0)
    login.login("OP-ASHA", ASHA_PIN)
    clocks.advance(10**6)
    assert login.lock_if_idle() is None


def test_supervisor_confirmation_needs_a_supervisor_and_keeps_the_session(store, clocks):
    login = manager(store, clocks)
    login.login("OP-ASHA", ASHA_PIN)
    assert login.confirm_supervisor("OP-MEERA", MEERA_PIN) == MEERA
    assert login.confirm_supervisor(badge=MEERA_BADGE) == MEERA
    assert login.current == ASHA
    with pytest.raises(LoginRefused, match="not a supervisor"):
        login.confirm_supervisor("OP-RAVI", RAVI_PIN)
    with pytest.raises(LoginRefused, match="not a supervisor"):
        login.confirm_supervisor(badge=ASHA_BADGE)
    with pytest.raises(LoginRefused, match="Wrong PIN"):
        login.confirm_supervisor("OP-MEERA", "0000")
    with pytest.raises(LoginRefused, match="supervisor"):
        login.confirm_supervisor()


def test_an_operator_removed_by_a_pull_is_logged_out(store, clocks):
    login = manager(store, clocks)
    login.login("OP-ASHA", ASHA_PIN)
    seed_team(store, [RAVI, MEERA])
    assert login.reload() == ASHA
    assert login.current is None
    assert [entry["id"] for entry in login.tiles()] == ["OP-MEERA", "OP-RAVI"]
    assert ("operator_removed", "OP-ASHA") in [event[1:3] for event in store.events()]


def test_a_role_change_from_a_pull_applies_to_the_session(store, clocks):
    login = manager(store, clocks)
    login.login("OP-ASHA", ASHA_PIN)
    seed_team(store, [ASHA.__class__(**{**vars(ASHA), "role": "Supervisor"}), RAVI, MEERA])
    assert login.reload() is None
    assert login.current.is_supervisor


def test_nothing_secret_is_logged(store, clocks, caplog):
    caplog.set_level("DEBUG")
    login = manager(store, clocks)
    login.login("OP-ASHA", ASHA_PIN)
    with pytest.raises(LoginRefused):
        login.login("OP-RAVI", ASHA_PIN)
    login.login_badge(MEERA_BADGE)
    text = caplog.text + json.dumps(store.events())
    for secret in (ASHA_PIN, MEERA_BADGE, ASHA.pin_hash, ASHA.pin_salt, MEERA.badge_hash):
        assert secret not in text


# --- badge cooldown (station-wide) ---------------------------------------------------------------


def scan_unknown(login, count):
    replies = []
    for index in range(count):
        with pytest.raises(LoginRefused) as refused:
            login.login_badge(f"TEST-BADGE-UNKNOWN-{index}")
        replies.append(refused.value)
    return replies


def test_ten_unknown_badges_in_a_minute_pause_badge_login_but_not_pins(store, clocks):
    assert (MAX_UNKNOWN_BADGES, BADGE_COOLDOWN_S) == (10, 60)
    login = manager(store, clocks)
    replies = scan_unknown(login, MAX_UNKNOWN_BADGES)
    assert [str(reply) for reply in replies[:-1]] == ["Badge not recognised"] * 9
    assert "badge login paused for 60 s" in str(replies[-1])
    assert replies[-1].details == {"badge_locked_s": 60}
    with pytest.raises(LoginRefused, match="paused") as refused:
        login.login_badge(ASHA_BADGE)  # even a valid badge waits
    assert refused.value.details["badge_locked_s"] == 60
    with pytest.raises(LoginRefused, match="paused"):
        login.confirm_supervisor(badge=MEERA_BADGE)
    assert login.badge_cooldown() == 60
    assert login.login("OP-RAVI", RAVI_PIN) == RAVI  # PIN login is unaffected
    clocks.advance(BADGE_COOLDOWN_S)
    assert login.badge_cooldown() == 0
    assert login.login_badge(ASHA_BADGE) == ASHA


def test_unknown_badges_spread_over_more_than_a_minute_never_pause(store, clocks):
    login = manager(store, clocks)
    for _ in range(3):
        scan_unknown(login, MAX_UNKNOWN_BADGES - 1)
        clocks.advance(61)
    assert login.badge_cooldown() == 0
    assert login.login_badge(ASHA_BADGE) == ASHA


def test_a_valid_badge_does_not_reset_the_unknown_badge_count(store, clocks):
    login = manager(store, clocks)
    scan_unknown(login, MAX_UNKNOWN_BADGES - 1)
    assert login.login_badge(ASHA_BADGE) == ASHA
    replies = scan_unknown(login, 1)
    assert "paused" in str(replies[-1])
    assert login.badge_cooldown() == BADGE_COOLDOWN_S


def test_guessing_between_scans_of_your_own_badge_stays_rate_limited(store, clocks):
    """9 guesses, the holder's own badge, then more guesses: paused at the tenth guess."""
    login = manager(store, clocks)
    for round_ in range(3):
        if round_:
            clocks.advance(5)
        try:
            scan_unknown(login, MAX_UNKNOWN_BADGES - 1)
            assert login.login_badge(ASHA_BADGE) == ASHA
        except LoginRefused as refused:
            assert "paused" in str(refused)
            break
    assert login.badge_cooldown() > 0
    with pytest.raises(LoginRefused, match="paused"):
        login.login_badge(ASHA_BADGE)
    kinds = [event[1] for event in store.events()]
    assert kinds.count("badge_rejected") == MAX_UNKNOWN_BADGES
    assert kinds.count("badge_cooldown") == 1


def test_the_badge_cooldown_survives_a_restart(store, clocks):
    scan_unknown(manager(store, clocks), MAX_UNKNOWN_BADGES - 1)
    restarted = manager(store, clocks)
    scan_unknown(restarted, 1)
    assert restarted.badge_cooldown() == 60
    clocks.advance(30)
    again = manager(store, clocks)
    assert again.badge_cooldown() == 30
    with pytest.raises(LoginRefused, match="paused"):
        again.login_badge(ASHA_BADGE)


def test_a_clock_jump_never_makes_the_badge_cooldown_longer(store, clocks):
    login = manager(store, clocks)
    scan_unknown(login, MAX_UNKNOWN_BADGES)
    clocks.wall -= timedelta(hours=5)
    assert login.badge_cooldown() == BADGE_COOLDOWN_S


def test_a_badge_flood_is_journalled_once_per_cooldown_and_hashes_nothing_while_paused(
    store, clocks, monkeypatch
):
    login = manager(store, clocks)
    scan_unknown(login, 50)
    kinds = [event[1] for event in store.events()]
    assert kinds.count("badge_rejected") == MAX_UNKNOWN_BADGES
    assert kinds.count("badge_cooldown") == 1
    hashed = []
    real = operators_module.hash_secret
    monkeypatch.setattr(operators_module, "hash_secret", lambda *a: hashed.append(1) or real(*a))
    scan_unknown(login, 5)
    assert hashed == []


# --- a pull during a PIN or badge check ---------------------------------------------------------


def pull_during_hash(monkeypatch, store, login, operators):
    """A config pull lands while the (slow) hash runs."""
    real = operators_module.hash_secret

    def slow_hash(*arguments):
        seed_team(store, operators)
        login.reload()
        return real(*arguments)

    monkeypatch.setattr(operators_module, "hash_secret", slow_hash)


def test_an_operator_removed_during_the_pin_check_is_not_logged_in(store, clocks, monkeypatch):
    login = manager(store, clocks)
    pull_during_hash(monkeypatch, store, login, [RAVI, MEERA])
    with pytest.raises(LoginRefused, match="no longer"):
        login.login("OP-ASHA", ASHA_PIN)
    assert login.current is None


def test_an_operator_removed_during_the_badge_check_is_not_logged_in(store, clocks, monkeypatch):
    login = manager(store, clocks)
    pull_during_hash(monkeypatch, store, login, [RAVI, MEERA])
    with pytest.raises(LoginRefused, match="no longer"):
        login.login_badge(ASHA_BADGE)
    assert login.current is None


def test_a_supervisor_demoted_during_the_pin_check_cannot_confirm(store, clocks, monkeypatch):
    login = manager(store, clocks)
    login.login("OP-ASHA", ASHA_PIN)
    demoted = MEERA.__class__(**{**vars(MEERA), "role": "Operator"})
    pull_during_hash(monkeypatch, store, login, [ASHA, RAVI, demoted])
    with pytest.raises(LoginRefused, match="not a supervisor"):
        login.confirm_supervisor("OP-MEERA", MEERA_PIN)


def test_a_pin_changed_during_the_check_is_not_accepted(store, clocks, monkeypatch):
    from operator_fixtures import make_operator

    login = manager(store, clocks)
    changed = make_operator("OP-ASHA", "Asha Kumar", "8642", badge=ASHA_BADGE)
    pull_during_hash(monkeypatch, store, login, [changed, RAVI, MEERA])
    with pytest.raises(LoginRefused, match="changed"):
        login.login("OP-ASHA", ASHA_PIN)
    assert login.current is None


# --- badge capture (keyboard wedge) -----------------------------------------------------------


def type_burst(capture, text, start=0.0, step=0.01):
    now = start
    for character in text:
        assert capture.feed(character, now) is None
        now += step
    return capture.enter(now)


def test_a_fast_burst_ending_in_enter_is_a_badge():
    assert type_burst(BadgeCapture(), "TEST-BADGE-ASHA") == "TEST-BADGE-ASHA"


def test_slow_typing_is_not_a_badge():
    assert type_burst(BadgeCapture(), "1357", step=0.4) is None


def test_a_pause_starts_a_new_burst():
    capture = BadgeCapture()
    capture.feed("x", 0.0)
    capture.feed("y", 0.01)
    assert type_burst(capture, "BADGE-42", start=5.0) == "BADGE-42"


def test_short_or_overlong_bursts_are_ignored():
    assert type_burst(BadgeCapture(), "AB1") is None
    assert type_burst(BadgeCapture(), "X" * 65) is None
    assert BadgeCapture().enter(0.0) is None


def test_a_slow_enter_after_a_fast_burst_still_counts_within_the_gap():
    capture = BadgeCapture()
    type_burst(capture, "")  # nothing
    for index, character in enumerate("BADGE-77"):
        capture.feed(character, index * 0.02)
    assert capture.enter(0.14 + 0.09) == "BADGE-77"
    assert capture.enter(1.0) is None  # the buffer was used up


# --- config -------------------------------------------------------------------------------------


def test_login_settings_default_to_off_with_a_fifteen_minute_lock(tmp_path):
    # A station upgraded with a config that never named login_required keeps packing unlocked.
    config = StationConfig("S", "http://erp", "k", "s", tmp_path / "db")
    assert config.login_required is False
    assert config.auto_lock_minutes == 15
    assert config.label_show_operator is False


def test_login_settings_are_read_and_checked(tmp_path):
    path = tmp_path / "config.json"
    base = {"station_code": "S", "erp_url": "u", "api_key": "k", "api_secret": "s", "db_path": "x"}
    path.write_text(json.dumps({**base, "login_required": False, "auto_lock_minutes": 5,
                                "label_show_operator": True}))
    config = StationConfig.from_file(path)
    assert (config.login_required, config.auto_lock_minutes, config.label_show_operator) == (False, 5, True)
    path.write_text(json.dumps(base))
    assert StationConfig.from_file(path).login_required is False
    for bad in ({"login_required": "no"}, {"auto_lock_minutes": -1}, {"auto_lock_minutes": 1.5},
                {"auto_lock_minutes": 10_000}, {"label_show_operator": 1}):
        path.write_text(json.dumps({**base, **bad}))
        with pytest.raises(ValueError):
            StationConfig.from_file(path)


def test_the_shipped_config_requires_a_login():
    from pathlib import Path

    example = Path(__file__).parent.parent / "deploy" / "config.example.json"
    config = StationConfig.from_file(example)
    assert (config.login_required, config.auto_lock_minutes, config.label_show_operator) == (
        True, 15, False)
