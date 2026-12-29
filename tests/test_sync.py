from datetime import UTC, datetime
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

from packstation.config import StationConfig
from packstation.store import CartonStore
from packstation.sync import SyncWorker

NO_BOX_SETTINGS = {"packing_weight_g": 0, "box_tolerance_g": 0, "pack_hold_s": 10, "box_hold_s": 3}
CONFIG_REPLY = {
    "station_code": "S1",
    "item": "RICE-1KG",
    "item_name": "Rice 1kg",
    "target_weight_grams": 1000.0,
    "tolerance_grams": 5.0,
    "packs_per_carton": 2,
}


class FakeErp:
    """Local HTTP server that mimics the two ERPNext methods."""

    def __init__(self):
        self.saved = {}
        self.requests = []
        self.drop_next_reply = False
        self.config_status = 200
        self.config_message = CONFIG_REPLY
        self.carton_replies = {}
        self.reprint_status = 200
        self.reprint_counts = {}
        self.operators_status = 200
        self.operators_message = None  # None: an ERP app without get_station_operators (404)
        self.no_box_reply = False  # True: a reply without box_weighed (older app)
        self.old_app = False  # True: an ERP app without update_label (404) or label_status
        self.label_status = 200
        self.labels = {}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def reprint_reply(self, body):
        if self.reprint_status != 200:
            return self.reprint_status, {"exc": "nope"}
        code = body["carton_code"]
        self.reprint_counts[code] = max(self.reprint_counts.get(code, 0), body["reprint_count"])
        return 200, {"message": {"carton_code": code, "reprint_count": self.reprint_counts[code]}}

    def label_reply(self, body):
        if self.old_app:
            return 404, {"exc": "no such method"}
        if self.label_status != 200:
            return self.label_status, {"exc": "nope"}
        code = body["carton_code"]
        stored = self.labels.setdefault(code, body)
        if stored != body:
            return 417, {"exc": "label already recorded"}
        return 200, {"message": {"carton_code": code, "label_status": body["label_status"]}}

    def label_requests(self):
        return [request[2] for request in self.requests if request[0].endswith("update_label")]

    def reprint_requests(self):
        return [request[2] for request in self.requests if request[0].endswith("update_reprint")]

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    def _handler(self):
        erp = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                erp.requests.append((self.path, self.headers.get("Authorization"), None))
                if self.path.endswith("get_station_operators"):
                    return self._reply(405, {"exc": "POST only: the reply holds hashes"})
                if erp.config_status != 200:
                    return self._reply(erp.config_status, {"exc": "boom"})
                self._reply(200, {"message": erp.config_message})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                erp.requests.append((self.path, self.headers.get("Authorization"), body))
                if self.path.endswith("get_station_operators"):
                    if erp.operators_message is None or erp.operators_status != 200:
                        return self._reply(erp.operators_status if erp.operators_message else 404,
                                           {"exc": "no"})
                    return self._reply(200, {"message": erp.operators_message})
                if self.path.endswith("update_reprint"):
                    return self._reply(*erp.reprint_reply(body))
                if self.path.endswith("update_label"):
                    return self._reply(*erp.label_reply(body))
                if self.path.endswith(("receive_loose", "receive_shift_close")):
                    if erp.old_app:
                        return self._reply(404, {"exc": "no such method"})
                    return self._reply(200, {"message": {"uid": (body.get("count") or body.get("shift"))["uid"]}})
                carton = body["carton"]
                if carton["carton_code"] in erp.carton_replies:
                    return self._reply(*erp.carton_replies[carton["carton_code"]])
                created = carton["carton_code"] not in erp.saved
                erp.saved[carton["carton_code"]] = carton
                if erp.drop_next_reply:
                    erp.drop_next_reply = False
                    self.close_connection = True
                    self.connection.close()
                    return
                message = {"carton_code": carton["carton_code"], "created": created}
                if not erp.no_box_reply and not erp.old_app:
                    message["box_weighed"] = carton.get("box_weighed", False)
                if not erp.old_app:
                    message["label_status"] = (
                        carton.get("label_status") or "Pending" if created else "Pending"
                    )
                self._reply(200, {"message": message})

            def _reply(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        return Handler


@pytest.fixture
def erp():
    server = FakeErp()
    yield server
    server.stop()


@pytest.fixture
def store(tmp_path):
    carton_store = CartonStore(tmp_path / "station.db", station_code="S1")
    yield carton_store
    carton_store._connection.close()


def make_config(tmp_path, url):
    return StationConfig("S1", url, "key", "secret", tmp_path / "station.db")


def close_carton(store, weights=(1000.4, 1000.6)):
    carton = store.open_carton("RICE-1KG", 1000.0, 5.0, len(weights))
    for weight in weights:
        store.add_pack(carton.id, weight)
    return store.close_carton(carton.id, is_partial=False)


def test_push_marks_synced_on_created_or_duplicate(erp, store, tmp_path):
    first = close_carton(store)
    second = close_carton(store)
    erp.saved[second.code] = {"carton_code": second.code}
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    assert worker.push_pending() == 2

    assert store.unsynced_cartons() == []
    payload = erp.saved[first.code]
    assert payload["station_code"] == "S1"
    assert payload["pack_count"] == 2
    assert payload["total_weight_grams"] == 2001
    assert payload["target_weight_grams"] == 1000
    assert payload["tolerance_grams"] == 5
    assert all(isinstance(payload[name], int) for name in (
        "total_weight_grams", "target_weight_grams", "tolerance_grams"))
    assert [pack["sequence"] for pack in payload["packs"]] == [1, 2]
    assert [pack["weight_grams"] for pack in payload["packs"]] == [1000, 1001]
    assert payload["total_weight_grams"] == sum(pack["weight_grams"] for pack in payload["packs"])
    assert {request[1] for request in erp.requests} == {"token key:secret"}
    assert {request[0] for request in erp.requests} == {
        "/api/method/ob_packstation.api.receive_carton"
    }


def test_voided_cartons_are_never_sent(erp, store, tmp_path):
    carton = store.open_carton("RICE-1KG", 1000.0, 5.0, 2)
    store.add_pack(carton.id, 1000.0)
    store.void_carton(carton.id)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    assert worker.push_pending() == 0
    assert erp.requests == []


def test_lost_response_then_retry_does_not_duplicate(erp, store, tmp_path):
    carton = close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    erp.drop_next_reply = True

    assert worker.push_pending() == 0
    assert [c.code for c in store.unsynced_cartons()] == [carton.code]
    assert worker.push_pending() == 1

    assert store.unsynced_cartons() == []
    assert list(erp.saved) == [carton.code]
    assert len(erp.requests) == 2


def test_offline_leaves_cartons_pending_and_does_not_raise(store, tmp_path):
    close_carton(store)
    close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, "http://127.0.0.1:1"))

    assert worker.push_pending() == 0
    assert worker.pull_config() is None
    assert len(store.unsynced_cartons()) == 2


def test_server_error_status_counts_as_failure(erp, store, tmp_path):
    close_carton(store)

    class ErrorSession:
        def post(self, *args, **kwargs):
            return type(
                "Reply", (), {"status_code": 500, "text": "oops", "json": lambda self: {}}
            )()

    worker = SyncWorker(store, make_config(tmp_path, erp.url), session=ErrorSession())

    assert worker.push_pending() == 0
    assert len(store.unsynced_cartons()) == 1
    assert worker.retry_delay_s == 5


def test_backoff_doubles_and_caps_at_300s(erp, store, tmp_path):
    close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, "http://127.0.0.1:1"))
    delays = []
    for _ in range(9):
        worker.push_pending()
        delays.append(worker.retry_delay_s)

    assert delays == [5, 10, 20, 40, 80, 160, 300, 300, 300]

    worker._config = make_config(tmp_path, erp.url)
    worker.push_pending()
    assert worker.retry_delay_s == 0


def test_pull_config_caches_to_store(erp, store, tmp_path):
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    item_config = worker.pull_config()

    assert item_config.item == "RICE-1KG"
    assert item_config.item_name == "Rice 1kg"
    assert item_config.target_g == 1000.0
    assert item_config.tolerance_g == 5.0
    assert item_config.packs_per_carton == 2
    assert store.get_item_config() == {
        "item": "RICE-1KG",
        "item_name": "Rice 1kg",
        "target_g": 1000.0,
        "tolerance_g": 5.0,
        "packs_per_carton": 2,
        "items_per_pack": 1,
        **NO_BOX_SETTINGS,
    }
    assert erp.requests[0][:2] == (
        "/api/method/ob_packstation.api.get_station_config",
        "token key:secret",
    )


def test_pull_config_http_error_returns_none_and_keeps_cache(erp, store, tmp_path):
    erp.config_status = 500
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    assert worker.pull_config() is None
    assert store.get_item_config() is None


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_backs_off_without_skipping_the_carton(
    status, erp, store, tmp_path, caplog
):
    carton = close_carton(store)
    erp.carton_replies[carton.code] = (status, {"exc": "denied"})
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    assert worker.push_pending() == 0

    assert [c.code for c in store.unsynced_cartons()] == [carton.code]
    assert store.failed_cartons() == []
    assert worker.retry_delay_s == 5
    assert str(status) in caplog.text
    assert "secret" not in caplog.text and "token" not in caplog.text


def test_rejected_carton_is_quarantined_and_the_next_one_still_syncs(erp, store, tmp_path, caplog):
    rejected = close_carton(store)
    accepted = close_carton(store)
    erp.carton_replies[rejected.code] = (417, {"exc": "Tolerance missing " + "y" * 400})
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    assert worker.push_pending() == 1

    assert [c.code for c in store.unsynced_cartons()] == []
    assert accepted.code in erp.saved
    [failure] = store.failed_cartons()
    assert (failure.code, failure.http_status) == (rejected.code, 417)
    assert "Tolerance missing" in failure.body_excerpt and len(failure.body_excerpt) <= 200
    assert "417" in caplog.text
    assert worker.retry_delay_s == 0


def test_server_error_does_not_quarantine(erp, store, tmp_path):
    carton = close_carton(store)
    erp.carton_replies[carton.code] = (503, {"exc": "busy"})
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    assert worker.push_pending() == 0
    assert store.failed_cartons() == []
    assert len(store.unsynced_cartons()) == 1


def test_malformed_push_reply_does_not_reset_backoff(erp, store, tmp_path):
    carton = close_carton(store)
    erp.carton_replies[carton.code] = (200, {"message": None})
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.retry_delay_s = 10

    assert worker.push_pending() == 0
    assert worker.retry_delay_s == 20
    assert len(store.unsynced_cartons()) == 1


@pytest.mark.parametrize("message", [{}, None, "text"])
def test_malformed_config_reply_returns_none_with_its_own_backoff(erp, store, tmp_path, message):
    erp.config_message = message
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    assert worker.pull_config() is None
    assert worker.pull_config() is None
    assert (worker.config_retry_delay_s, worker.retry_delay_s) == (10, 0)
    assert store.get_item_config() is None


def test_config_recovers_when_the_server_returns(erp, store, tmp_path):
    erp.config_status = 500
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    assert worker.pull_config() is None
    erp.config_status = 200

    assert worker.pull_config() is not None
    assert worker.config_retry_delay_s == 0


def test_run_forever_survives_unexpected_errors_and_stops(store, tmp_path):
    calls = threading.Event()
    attempts = []

    class ExplodingStore:
        def unsynced_cartons(self):
            attempts.append(1)
            if len(attempts) >= 2:
                calls.set()
            raise RuntimeError("disk")

    worker = SyncWorker(ExplodingStore(), make_config(tmp_path, "http://127.0.0.1:1"))
    thread = threading.Thread(target=worker.run_forever, args=(0.01,))
    thread.start()
    assert calls.wait(5)
    worker.stop()
    thread.join(5)

    assert not thread.is_alive()


def test_run_forever_pulls_config_even_while_push_is_backing_off(erp, store, tmp_path):
    close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.retry_delay_s = 300
    erp.carton_replies[store.unsynced_cartons()[0].code] = (503, {})
    thread = threading.Thread(target=worker.run_forever, args=(0.01,))
    thread.start()
    deadline = time.monotonic() + 5
    while store.get_item_config() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    worker.stop()
    thread.join(5)

    assert store.get_item_config() is not None


def test_push_stops_between_cartons_once_stopped(erp, store, tmp_path):
    close_carton(store)
    close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.stop()

    assert worker.push_pending() == 0
    assert erp.requests == []


class FakeClock:
    """Deterministic time source whose sleep advances it and ends the run at a deadline."""

    def __init__(self, worker_holder, deadline_s):
        self.now = 0.0
        self.deadline_s = deadline_s
        self.worker_holder = worker_holder

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.now > self.deadline_s:
            self.worker_holder[0].stop()


class CountingSession:
    def __init__(self, post_status):
        self.post_status = post_status
        self.post_times = []
        self.clock = None

    def post(self, url, *args, **kwargs):
        if url.endswith("get_station_operators"):  # the operator pull, not a carton push
            return type("Reply", (), {"status_code": 404, "text": "", "json": dict})()
        self.post_times.append(self.clock.now)
        return type("Reply", (), {"status_code": self.post_status, "text": "", "json": dict})()

    def get(self, *args, **kwargs):
        message = {"message": CONFIG_REPLY}
        return type("Reply", (), {"status_code": 200, "text": "", "json": lambda self: message})()


@pytest.mark.parametrize("status", [503, 401, 429])
def test_failing_push_is_retried_on_the_backoff_schedule(store, tmp_path, status):
    close_carton(store)
    holder = []
    clock = FakeClock(holder, deadline_s=320)
    session = CountingSession(status)
    session.clock = clock
    worker = SyncWorker(store, StationConfig("STN1", "http://erp", "key", "secret", tmp_path / "station.db"), session=session,
                        clock=clock, sleep=clock.sleep)
    holder.append(worker)

    worker.run_forever(interval_s=10)

    assert session.post_times == [0, 5, 15, 35, 75, 155, 315]
    assert store.get_item_config() is not None


def test_persistent_unexpected_error_does_not_spin(tmp_path):
    attempts = []

    class ExplodingStore:
        def unsynced_cartons(self):
            attempts.append(1)
            raise RuntimeError("disk")

    holder = []
    clock = FakeClock(holder, deadline_s=100)
    worker = SyncWorker(ExplodingStore(), StationConfig("STN1", "http://erp", "key", "secret", tmp_path / "station.db"),
                        session=CountingSession(200), clock=clock, sleep=clock.sleep)
    holder.append(worker)

    worker.run_forever(interval_s=10)

    assert len(attempts) <= 11


@pytest.mark.parametrize("status", [404, 408, 425, 429])
def test_transient_client_errors_stay_queued(erp, store, tmp_path, status):
    carton = close_carton(store)
    erp.carton_replies[carton.code] = (status, {"exc": "later"})
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    assert worker.push_pending() == 0
    assert store.failed_cartons() == []
    assert len(store.unsynced_cartons()) == 1
    assert worker.retry_delay_s == 5


def test_quarantine_resets_push_backoff(erp, store, tmp_path):
    carton = close_carton(store)
    erp.carton_replies[carton.code] = (417, {"exc": "bad"})
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.retry_delay_s = 80

    worker.push_pending()

    assert worker.retry_delay_s == 0


def test_last_attempt_succeeded_is_none_then_follows_outcome(erp, store, tmp_path):
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    assert worker.last_attempt_succeeded is None
    assert worker.pull_config() is not None
    assert worker.last_attempt_succeeded is True
    erp.config_status = 500
    assert worker.pull_config() is None
    assert worker.last_attempt_succeeded is False


def test_payload_carries_the_item_name_snapshot(erp, store, tmp_path):
    carton = store.open_carton("ITEM", 1000, 5, 1, item_name="Round 500ML T/T")
    store.add_pack(carton.id, 1000)
    closed = store.close_carton(carton.id, is_partial=False)

    from packstation.sync import carton_payload

    assert carton_payload(closed, make_config(tmp_path, erp.url))["item_name"] == "Round 500ML T/T"


GOOD_CONFIG = {
    "item": "RICE-1KG", "item_name": "Rice 1kg", "target_g": 1000.0, "tolerance_g": 5.0,
    "packs_per_carton": 2, "items_per_pack": 1, **NO_BOX_SETTINGS,
}


@pytest.mark.parametrize(
    "change",
    [
        {"packs_per_carton": 0},
        {"packs_per_carton": -3},
        {"packs_per_carton": 2.5},
        {"tolerance_grams": -1},
        {"target_weight_grams": 0},
        {"target_weight_grams": "heavy"},
        {"item": ""},
        {"items_per_pack": 0},
        {"items_per_pack": -1},
        {"items_per_pack": 2.5},
        {"items_per_pack": "100"},
        {"items_per_pack": True},
    ],
)
def test_invalid_master_data_is_ignored_and_the_cached_config_kept(
    erp, store, tmp_path, caplog, change
):
    store.save_item_config(GOOD_CONFIG)
    erp.config_message = {**CONFIG_REPLY, **change}
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    assert worker.pull_config() is None

    assert store.get_item_config() == GOOD_CONFIG
    assert "invalid master data" in caplog.text.lower()
    assert worker.last_attempt_succeeded is True


@pytest.mark.parametrize("tolerance", [0, 1000.0, 1200])
def test_default_tolerance_must_be_above_zero_and_below_the_target(
    erp, store, tmp_path, caplog, tolerance
):
    store.save_item_config(GOOD_CONFIG)
    erp.config_message = {**CONFIG_REPLY, "tolerance_grams": tolerance}

    assert SyncWorker(store, make_config(tmp_path, erp.url)).pull_config() is None

    assert store.get_item_config() == GOOD_CONFIG
    assert "tolerance_grams" in caplog.text


class BrokenSession:
    def __init__(self, error):
        self.error = error

    def get(self, *_arguments, **_options):
        raise self.error


def test_network_errors_are_logged_with_their_message_but_without_credentials(
    store, tmp_path, caplog
):
    import requests

    error = requests.ConnectionError(
        "HTTPConnectionPool(host='erp', port=80): Max retries exceeded "
        "(Connection refused) Authorization: token key:secret"
    )
    worker = SyncWorker(
        store, StationConfig("STN1", "http://erp", "key", "secret", tmp_path / "station.db"), session=BrokenSession(error)
    )

    assert worker.pull_config() is None

    assert "Max retries exceeded" in caplog.text
    assert "Connection refused" in caplog.text
    assert "secret" not in caplog.text
    assert "key:" not in caplog.text


def test_successful_pull_records_when_the_config_was_pulled(erp, store, tmp_path):
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    assert store.config_pulled_at() is None

    worker.pull_config()

    assert store.config_pulled_at() is not None


@pytest.mark.parametrize("problem", ["http", "invalid"])
def test_failed_pull_keeps_the_previous_pull_time(erp, store, tmp_path, problem):
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    if problem == "http":
        erp.config_status = 500
    else:
        erp.config_message = {**CONFIG_REPLY, "packs_per_carton": 0}

    worker.pull_config()

    assert store.config_pulled_at() is None


def test_pull_config_now_reports_success(erp, store, tmp_path):
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    assert worker.pull_config_now() is True
    erp.config_status = 500
    assert worker.pull_config_now() is False


class SlowConfigSession:
    """Counts how many config requests run at the same time."""

    def __init__(self):
        self.running = 0
        self.most_at_once = 0
        self._lock = threading.Lock()

    def get(self, url, **_kwargs):
        with self._lock:
            self.running += 1
            self.most_at_once = max(self.most_at_once, self.running)
        time.sleep(0.05)
        with self._lock:
            self.running -= 1
        raise requests.ConnectionError("offline")


def test_an_operator_refresh_never_overlaps_the_background_pull(store, tmp_path):
    session = SlowConfigSession()
    worker = SyncWorker(store, StationConfig("STN1", "http://erp", "key", "secret", tmp_path / "station.db"), session=session)
    threads = [threading.Thread(target=worker.pull_config_now) for _ in range(3)]
    threads.append(threading.Thread(target=worker.pull_config))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert session.most_at_once == 1


def test_a_reprint_after_the_carton_synced_is_sent_once(erp, store, tmp_path):
    carton = close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.push_pending()
    store.mark_reprinted(carton.id)
    store.mark_reprinted(carton.id)

    worker.push_pending()
    worker.push_pending()

    assert erp.reprint_requests() == [{"carton_code": carton.code, "reprint_count": 2}]
    assert erp.reprint_counts == {carton.code: 2}
    assert store.unsynced_cartons() == []


def test_a_reprint_before_the_first_sync_travels_with_the_carton(erp, store, tmp_path):
    carton = close_carton(store)
    store.mark_reprinted(carton.id)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    worker.push_pending()
    worker.push_pending()

    assert erp.saved[carton.code]["reprint_count"] == 1
    assert erp.reprint_requests() == []


def test_a_reprint_update_that_fails_is_retried_with_backoff(erp, store, tmp_path):
    carton = close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.push_pending()
    store.mark_reprinted(carton.id)
    erp.reprint_status = 503

    worker.push_pending()
    assert worker.retry_delay_s == 5
    assert worker.last_attempt_succeeded is False
    erp.reprint_status = 200
    worker.push_pending()

    assert erp.reprint_counts == {carton.code: 1}
    assert worker.retry_delay_s == 0
    assert len(erp.reprint_requests()) == 2


def test_a_rejected_reprint_update_is_logged_and_not_retried(erp, store, tmp_path, caplog):
    carton = close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.push_pending()
    store.mark_reprinted(carton.id)
    erp.reprint_status = 417

    worker.push_pending()
    worker.push_pending()

    assert len(erp.reprint_requests()) == 1
    assert f"reprint count of {carton.code}" in caplog.text


def test_offline_reprint_updates_wait_without_raising(store, tmp_path):
    carton = close_carton(store)
    store.mark_synced(carton.code)
    store.mark_reprinted(carton.id)
    worker = SyncWorker(store, make_config(tmp_path, "http://127.0.0.1:9"))

    worker.push_pending()

    assert store.reprints_to_sync() == [(carton.code, 1)]


def test_a_reprint_during_the_push_is_still_sent_afterwards(erp, store, tmp_path, monkeypatch):
    carton = close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    real_request = worker._request

    def reprint_while_sending(verb, method, body):
        if method == "receive_carton":
            store.mark_reprinted(carton.id)
        return real_request(verb, method, body)

    monkeypatch.setattr(worker, "_request", reprint_while_sending)
    worker.push_pending()

    assert erp.saved[carton.code]["reprint_count"] == 0
    assert erp.reprint_counts == {carton.code: 1}


def test_pull_config_reads_and_caches_items_per_pack(erp, store, tmp_path):
    erp.config_message = {**CONFIG_REPLY, "items_per_pack": 100}

    item_config = SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert item_config.items_per_pack == 100
    assert store.get_item_config()["items_per_pack"] == 100


def test_an_erp_without_items_per_pack_means_one_per_pack(erp, store, tmp_path):
    assert "items_per_pack" not in CONFIG_REPLY
    assert SyncWorker(store, make_config(tmp_path, erp.url)).pull_config().items_per_pack == 1


def test_payload_carries_items_per_pack_and_quantity(store, tmp_path):
    from packstation.sync import carton_payload

    carton = store.open_carton("RICE-1KG", 1000.0, 5.0, 10, items_per_pack=100)
    for _ in range(3):
        store.add_pack(carton.id, 1000.0)
    closed = store.close_carton(carton.id, is_partial=True)

    payload = carton_payload(closed, StationConfig("STN1", "http://erp", "key", "secret", tmp_path / "station.db"))

    assert (payload["pack_count"], payload["items_per_pack"], payload["qty"]) == (3, 100, 300)


BEANS_REPLY = {
    "item": "BEANS-1KG",
    "item_name": "Beans 1kg",
    "target_weight_grams": 1000,
    "tolerance_grams": 20,
    "packs_per_carton": 6,
    "items_per_pack": 24,
}
RICE_CACHED = {"item": "RICE-1KG", "item_name": "Rice 1kg", "target_g": 1000.0, "tolerance_g": 5.0,
               "packs_per_carton": 2, "items_per_pack": 1, **NO_BOX_SETTINGS}
BEANS_CACHED = {"item": "BEANS-1KG", "item_name": "Beans 1kg", "target_g": 1000, "tolerance_g": 20,
                "packs_per_carton": 6, "items_per_pack": 24, **NO_BOX_SETTINGS}


def listing(*rows):
    default = {key: CONFIG_REPLY[key] for key in CONFIG_REPLY if key != "station_code"}
    return {**CONFIG_REPLY, "default_item": "RICE-1KG", "items": [default, *rows]}


def test_pull_config_caches_the_item_list_with_the_default_first(erp, store, tmp_path):
    erp.config_message = listing(BEANS_REPLY)

    default = SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert default.item == "RICE-1KG"
    assert store.get_item_config() == RICE_CACHED
    assert store.get_item_list() == [RICE_CACHED, BEANS_CACHED]


def test_an_erp_without_an_item_list_lists_only_its_item(erp, store, tmp_path):
    SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert store.get_item_list() == [RICE_CACHED]


def test_the_default_item_is_listed_first_even_when_the_erp_lists_it_later(erp, store, tmp_path):
    message = listing(BEANS_REPLY)
    message["items"] = list(reversed(message["items"]))
    erp.config_message = message

    SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert [entry["item"] for entry in store.get_item_list()] == ["RICE-1KG", "BEANS-1KG"]


@pytest.mark.parametrize("bad", [
    {"target_weight_grams": 0}, {"tolerance_grams": -1}, {"packs_per_carton": 0},
    {"items_per_pack": 2.5}, {"item": ""}, {"packs_per_carton": "6"},
])
def test_an_invalid_extra_item_is_left_out_and_the_rest_kept(erp, store, tmp_path, bad, caplog):
    erp.config_message = listing({**BEANS_REPLY, "item": "BAD", **bad}, BEANS_REPLY)

    assert SyncWorker(store, make_config(tmp_path, erp.url)).pull_config() is not None

    assert store.get_item_list() == [RICE_CACHED, BEANS_CACHED]
    assert "invalid master data" in caplog.text


def test_a_repeated_item_is_listed_once(erp, store, tmp_path):
    erp.config_message = listing(BEANS_REPLY, {**BEANS_REPLY, "target_weight_grams": 2000})

    SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert store.get_item_list() == [RICE_CACHED, BEANS_CACHED]


def test_a_malformed_item_list_keeps_the_cached_config(erp, store, tmp_path):
    erp.config_message = listing(BEANS_REPLY)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.pull_config()
    erp.config_message = {**CONFIG_REPLY, "items": "not a list"}

    assert worker.pull_config() is None
    assert store.get_item_list() == [RICE_CACHED, BEANS_CACHED]


def test_payload_carries_the_cartons_own_settings_snapshot(store, tmp_path):
    from packstation.sync import carton_payload

    carton = store.open_carton("BEANS-1KG", 1000.0, 20.0, 6, item_name="Beans 1kg", items_per_pack=24)
    store.add_pack(carton.id, 1001.0)
    closed = store.close_carton(carton.id, is_partial=True)

    payload = carton_payload(closed, StationConfig("STN1", "http://erp", "key", "secret", tmp_path / "station.db"))

    assert {key: payload[key] for key in (
        "item", "item_name", "target_weight_grams", "tolerance_grams", "packs_per_carton",
        "items_per_pack", "qty")} == {
        "item": "BEANS-1KG", "item_name": "Beans 1kg", "target_weight_grams": 1000,
        "tolerance_grams": 20, "packs_per_carton": 6, "items_per_pack": 24, "qty": 24}


# --- label outcome (update_label) -----------------------------------------------------------------


def label_requests_for(erp, code):
    return [body for body in erp.label_requests() if body["carton_code"] == code]


def test_a_label_printed_before_the_first_push_travels_with_the_carton(erp, store, tmp_path):
    carton = close_carton(store)
    store.mark_printed(carton.id)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    worker.push_pending()
    worker.push_pending()

    payload = erp.saved[carton.code]
    assert payload["label_status"] == "Printed"
    assert payload["label_printed_at"] == store.last_closed_carton().printed_at
    assert payload["label_skipped_by"] is None and payload["label_skip_reason"] is None
    assert erp.label_requests() == []
    assert store.labels_to_sync() == []


def test_an_unprinted_carton_is_pushed_without_label_fields(erp, store, tmp_path):
    carton = close_carton(store)
    SyncWorker(store, make_config(tmp_path, erp.url)).push_pending()

    assert "label_status" not in erp.saved[carton.code]


def test_a_label_printed_after_the_push_is_sent_once(erp, store, tmp_path):
    carton = close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.push_pending()
    store.mark_printed(carton.id)

    worker.push_pending()
    worker.push_pending()

    printed_at = store.last_closed_carton().printed_at
    assert erp.label_requests() == [{
        "carton_code": carton.code, "label_status": "Printed", "label_printed_at": printed_at,
        "skipped_by": None, "reason": None,
    }]


def test_a_skipped_label_sends_the_supervisor_and_the_reason(erp, store, tmp_path):
    carton = close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.push_pending()
    store.skip_label(carton.id, "Label done by hand", "SUP-1")

    worker.push_pending()

    skipped = store.last_closed_carton()
    assert erp.label_requests() == [{
        "carton_code": carton.code, "label_status": "Skipped",
        "label_printed_at": skipped.label_skipped_at, "skipped_by": "SUP-1",
        "reason": "Label done by hand",
    }]


def test_a_skip_before_the_first_push_travels_with_the_carton(erp, store, tmp_path):
    carton = close_carton(store)
    store.skip_label(carton.id, "Label done by hand", "SUP-1")

    SyncWorker(store, make_config(tmp_path, erp.url)).push_pending()

    payload = erp.saved[carton.code]
    assert (payload["label_status"], payload["label_skipped_by"], payload["label_skip_reason"]) == (
        "Skipped", "SUP-1", "Label done by hand")


def test_a_label_the_erp_did_not_take_with_the_carton_is_sent_separately(erp, store, tmp_path):
    carton = close_carton(store)
    erp.saved[carton.code] = {"carton_code": carton.code}  # already there: the label is not taken
    store.mark_printed(carton.id)

    SyncWorker(store, make_config(tmp_path, erp.url)).push_pending()

    assert len(label_requests_for(erp, carton.code)) == 1
    assert store.labels_to_sync() == []


def test_a_label_update_that_fails_is_retried_with_backoff(erp, store, tmp_path):
    carton = close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.push_pending()
    store.mark_printed(carton.id)
    erp.label_status = 503

    worker.push_pending()
    assert worker.retry_delay_s == 5
    assert worker.last_attempt_succeeded is False
    assert [entry.code for entry in store.labels_to_sync()] == [carton.code]
    erp.label_status = 200
    worker.push_pending()

    assert worker.retry_delay_s == 0
    assert store.labels_to_sync() == []
    assert len(erp.label_requests()) == 2


def test_a_refused_label_update_is_logged_and_not_retried_and_the_carton_stays_synced(
    erp, store, tmp_path, caplog
):
    carton = close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.push_pending()
    store.mark_printed(carton.id)
    erp.label_status = 417

    worker.push_pending()
    worker.push_pending()

    assert len(erp.label_requests()) == 1
    assert f"label of {carton.code}" in caplog.text
    assert store.labels_to_sync() == []
    assert store.failed_cartons() == [] and store.count_unsynced() == 0


def test_an_erp_without_update_label_keeps_labels_pending_and_logs_once(
    erp, store, tmp_path, caplog
):
    erp.old_app = True
    first, second = close_carton(store), close_carton(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    worker.push_pending()
    store.mark_printed(first.id)
    store.mark_printed(second.id)
    third = close_carton(store)

    worker.push_pending()
    worker.push_pending()

    assert third.code in erp.saved  # cartons keep flowing
    assert worker.retry_delay_s == 0
    assert [entry.code for entry in store.labels_to_sync()] == [first.code, second.code]
    assert store.failed_cartons() == []
    assert caplog.text.count("update_label") == 1


def test_labels_pending_across_a_restart_are_sent_by_the_next_worker(erp, store, tmp_path):
    carton = close_carton(store)
    SyncWorker(store, make_config(tmp_path, erp.url)).push_pending()
    store.mark_printed(carton.id)
    reopened = CartonStore(tmp_path / "station.db", station_code="S1")

    SyncWorker(reopened, make_config(tmp_path, erp.url)).push_pending()

    assert len(erp.label_requests()) == 1
    assert reopened.labels_to_sync() == []


# --- telemetry on the config pull (Task 5) ------------------------------------------------------


def config_queries(erp):
    """The query of every config pull the fake ERP saw."""
    from urllib.parse import parse_qs, urlsplit

    return [
        parse_qs(urlsplit(path).query)
        for path, _, _ in erp.requests
        if urlsplit(path).path.endswith("get_station_config")
    ]


TELEMETRY = {
    "sync_pending": 3,
    "scale_state": "connected",
    "printer_state": "not_found",
    "software_version": "0.1.0",
}


def test_the_config_pull_carries_the_station_telemetry(erp, store, tmp_path):
    worker = SyncWorker(store, make_config(tmp_path, erp.url), telemetry=lambda: dict(TELEMETRY))

    assert worker.pull_config().item == "RICE-1KG"

    assert config_queries(erp) == [
        {
            "sync_pending": ["3"],
            "scale_state": ["connected"],
            "printer_state": ["not_found"],
            "software_version": ["0.1.0"],
        }
    ]


def test_telemetry_adds_no_request(erp, store, tmp_path):
    erp.operators_message = {"operators": [], "hashing": {}}
    worker = SyncWorker(store, make_config(tmp_path, erp.url), telemetry=lambda: dict(TELEMETRY))

    worker.pull_config()

    paths = [path.split("?")[0].rsplit(".", 1)[-1] for path, _, _ in erp.requests]
    assert paths == ["get_station_config", "get_station_operators"]
    assert erp.requests[1][2] == {}


def test_an_old_erp_app_that_ignores_the_telemetry_still_gives_the_config(erp, store, tmp_path):
    # The fake ERP, like an app without telemetry, ignores the extra query values.
    worker = SyncWorker(store, make_config(tmp_path, erp.url), telemetry=lambda: dict(TELEMETRY))

    assert worker.pull_config_now() is True
    assert store.get_item_config()["item"] == "RICE-1KG"
    assert worker.last_attempt_succeeded is True


def test_without_a_telemetry_source_the_pull_sends_no_query(erp, store, tmp_path):
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    worker.pull_config()

    assert erp.requests[0][0] == "/api/method/ob_packstation.api.get_station_config"


def test_a_failing_telemetry_source_never_stops_the_pull(erp, store, tmp_path, caplog):
    def broken():
        raise RuntimeError("token key:secret leaked")

    worker = SyncWorker(store, make_config(tmp_path, erp.url), telemetry=broken)

    assert worker.pull_config().item == "RICE-1KG"
    assert config_queries(erp) == [{}]
    assert "secret" not in caplog.text


def test_only_known_well_formed_telemetry_is_sent(erp, store, tmp_path):
    values = {
        "sync_pending": True,
        "scale_state": "x" * 500,
        "printer_state": None,
        "software_version": 1.5,
        "port": "/dev/ttyUSB0",
        "operator": "Asha",
    }
    worker = SyncWorker(store, make_config(tmp_path, erp.url), telemetry=lambda: values)

    worker.pull_config()

    assert config_queries(erp) == [{"scale_state": ["x" * 64]}]


def test_a_negative_or_fractional_backlog_is_not_sent(erp, store, tmp_path):
    for count in (-1, 2.5, "3"):
        erp.requests.clear()
        worker = SyncWorker(
            store,
            make_config(tmp_path, erp.url),
            telemetry=lambda count=count: {"sync_pending": count},
        )
        worker.pull_config()
        assert config_queries(erp) == [{}], count


BOX_FIXTURE = Path(__file__).parent / "fixtures" / "box_contract" / "station_config.json"


def test_box_settings_from_the_erp_are_cached_per_item(erp, store, tmp_path):
    erp.config_message = json.loads(BOX_FIXTURE.read_text())["message"]

    default = SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert (default.packing_weight_g, default.box_tolerance_g) == (350, 50)
    assert (default.pack_hold_s, default.box_hold_s) == (10, 3)
    box_keys = ("packing_weight_g", "box_tolerance_g", "pack_hold_s", "box_hold_s")
    assert [(entry["item"], *(entry[key] for key in box_keys))
            for entry in store.get_item_list()] == [
        ("ITEM-001", 350, 50, 10, 3), ("ITEM-NOBOX", 0, 0, 10, 3)]


def test_an_older_erp_without_box_keys_gives_box_weigh_off_and_default_holds(erp, store, tmp_path):
    default = SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert (default.packing_weight_g, default.box_tolerance_g) == (0, 0)
    assert (default.pack_hold_s, default.box_hold_s) == (10, 3)
    assert store.get_item_config() == RICE_CACHED


def test_a_default_item_with_a_hold_out_of_range_refuses_the_pull(erp, store, tmp_path, caplog):
    store.save_item_config(GOOD_CONFIG)
    erp.config_message = {**CONFIG_REPLY, "pack_hold_seconds": 61}

    assert SyncWorker(store, make_config(tmp_path, erp.url)).pull_config() is None

    assert store.get_item_config() == GOOD_CONFIG
    assert "pack_hold_s" in caplog.text


def test_an_extra_item_with_a_box_tolerance_not_below_the_lightest_pack_is_left_out(
    erp, store, tmp_path, caplog
):
    bad = {**BEANS_REPLY, "box_tolerance_grams": 980}
    erp.config_message = listing(bad)

    default = SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert default.item == "RICE-1KG"
    assert [entry["item"] for entry in store.get_item_list()] == ["RICE-1KG"]
    assert "BEANS-1KG" in caplog.text


@pytest.mark.parametrize(
    "change",
    [
        {"pack_hold_seconds": 2.5},
        {"pack_hold_seconds": True},
        {"box_hold_seconds": 2.5},
        {"packing_weight_grams": "350"},
        {"box_tolerance_grams": 50.5},
    ],
)
def test_non_whole_box_settings_are_refused(erp, store, tmp_path, change):
    store.save_item_config(GOOD_CONFIG)
    erp.config_message = {**CONFIG_REPLY, **change}

    assert SyncWorker(store, make_config(tmp_path, erp.url)).pull_config() is None

    assert store.get_item_config() == GOOD_CONFIG


@pytest.mark.parametrize("key", ["pack_hold_seconds", "box_hold_seconds"])
def test_a_null_hold_refuses_the_pull(erp, store, tmp_path, key):
    """Documented behaviour: a hold the ERP sends as null is not replaced by the default, the
    pull is refused and the cached config stays (only a missing key means the default)."""
    store.save_item_config(GOOD_CONFIG)
    erp.config_message = {**CONFIG_REPLY, key: None}

    assert SyncWorker(store, make_config(tmp_path, erp.url)).pull_config() is None

    assert store.get_item_config() == GOOD_CONFIG


BOX_FIXTURES = Path(__file__).parent / "fixtures" / "box_contract"
FIXTURE_CLOSED_AT = "2026-12-12T10:00:00+00:00"


def carton_from_fixture(name):
    from packstation.store import CartonRecord, PackRecord

    row = json.loads((BOX_FIXTURES / name).read_text())["carton"]
    gross = row["gross_weight_grams"]
    return row, CartonRecord(
        id=1, code=row["carton_code"], item=row["item"], target_g=row["target_weight_grams"],
        tolerance_g=row["tolerance_grams"], packs_per_carton=row["packs_per_carton"],
        status="closed", is_partial=row["is_partial"], closed_at=row["closed_at"],
        reprint_count=row["reprint_count"],
        packs=[PackRecord(pack["weight_grams"], pack["weighed_at"]) for pack in row["packs"]],
        item_name=row["item_name"], items_per_pack=row["items_per_pack"],
        operator_id=row["operator_id"], closed_by_id=row["closed_by_id"],
        packing_weight_g=row["packing_weight_grams"], box_tolerance_g=row["box_tolerance_grams"],
        expected_gross_g=row["expected_gross_grams"], gross_weight_g=gross,
        box_override=row["box_override"], override_reason=row["override_reason"],
        override_supervisor=row["override_supervisor"],
    )


def test_payload_of_a_box_weighed_carton_matches_the_contract(tmp_path):
    from packstation.sync import carton_payload

    row, carton = carton_from_fixture("carton_box_weighed.json")
    payload = carton_payload(carton, StationConfig("STN1", "http://erp", "key", "secret", tmp_path / "station.db"))
    assert payload["gross_weight_grams"] == 10362 and payload["box_weighed"] is True
    assert payload == row


def test_payload_of_an_override_matches_the_contract(tmp_path):
    from packstation.sync import carton_payload

    row, carton = carton_from_fixture("carton_box_override.json")
    payload = carton_payload(carton, StationConfig("STN1", "http://erp", "key", "secret", tmp_path / "station.db"))
    assert payload["box_override"] is True and payload["override_supervisor"] == "SUP1"
    assert payload == row


def test_payload_of_a_carton_without_box_weigh_matches_the_contract(tmp_path):
    from packstation.sync import carton_payload

    row, carton = carton_from_fixture("carton_not_box_weighed.json")
    payload = carton_payload(carton, StationConfig("STN1", "http://erp", "key", "secret", tmp_path / "station.db"))
    assert payload["box_weighed"] is False and payload["gross_weight_grams"] is None
    assert payload == row


def test_payload_of_a_legacy_carton_says_not_box_weighed(erp, store, tmp_path):
    from packstation.sync import carton_payload

    payload = carton_payload(close_carton(store), make_config(tmp_path, erp.url))
    assert payload["box_weighed"] is False
    assert payload["packing_weight_grams"] == 0 and payload["box_tolerance_grams"] == 0
    assert payload["expected_gross_grams"] is None and payload["gross_weight_grams"] is None
    assert payload["box_override"] is False
    assert payload["override_reason"] is None and payload["override_supervisor"] is None


def test_an_older_erp_reply_without_box_weighed_is_logged_once_and_the_carton_is_synced(
    erp, store, tmp_path, caplog
):
    erp.no_box_reply = True
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    for _ in range(2):
        carton = store.open_carton(
            "RICE-1KG", 1000.0, 5.0, 1,
            packing_weight_g=350, box_tolerance_g=50, pack_hold_s=10, box_hold_s=3,
        )
        store.add_pack(carton.id, 1000)
        store.close_weighed_carton(carton.id, 1352, "OP1")
    with caplog.at_level("WARNING"):
        assert worker.push_pending() == 2
    assert store.unsynced_cartons() == []
    assert all(row["box_weighed"] is True for row in erp.saved.values())
    warning = "The ERP did not store the box weight (older ob_packstation app)"
    assert caplog.text.count(warning) == 1


def test_every_answer_from_the_erp_records_when_the_station_was_last_online(erp, store, tmp_path):
    worker = SyncWorker(store, make_config(tmp_path, erp.url))
    assert store.last_online_at() is None

    worker.pull_config()
    first = store.last_online_at()
    assert first is not None

    erp.config_status = 503
    worker.pull_config()
    assert store.last_online_at() == first


def test_a_loose_count_is_sent_once(erp, store, tmp_path):
    store.add_loose(350, 40, "OP001", "RICE-1KG", None)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    worker.push_pending()
    worker.push_pending()

    sent = [request[2] for request in erp.requests if request[0].endswith("receive_loose")]
    assert len(sent) == 1
    count = sent[0]["count"]
    assert (count["packs_weight_g"], count["pieces_weight_g"], count["operator_id"]) == (350, 40, "OP001")
    assert count["station_code"] == "S1"
    assert count["uid"].startswith("S1-")


def test_an_erp_without_loose_counts_keeps_them_waiting(erp, store, tmp_path):
    erp.old_app = True
    store.add_loose(350, 0, None, "RICE-1KG", None)

    SyncWorker(store, make_config(tmp_path, erp.url)).push_pending()

    assert len(store.unsynced_loose()) == 1


def test_limits_and_the_open_roll_are_cached_with_the_config(erp, store, tmp_path):
    erp.config_message = {
        **CONFIG_REPLY, "allow_weight_per_roll": 3, "allow_weight_extra_g": 20,
        "reprint_limit_per_shift": 2, "needs_job_card": True,
        "shifts": [{"from_time": "9:00:00", "to_time": "20:00:00"}],
        "roll": {"name": "RUN-1", "batch_no": "R1", "job_card": "JC-1"},
    }
    SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert store.limits() == {
        "allow_weight_per_roll": 3, "allow_weight_extra_g": 20, "reprint_limit_per_shift": 2,
        "needs_job_card": True, "shifts": [["9:00:00", "20:00:00"]],
        "roll": {"name": "RUN-1", "batch_no": "R1", "job_card": "JC-1"},
    }


def closed_shift(store):
    shift = store.start_shift("Day", "2026-12-29", datetime(2026, 12, 29, 20, tzinfo=UTC))
    totals = {"boxes": 2, "first_box": 1, "last_box": 2, "packs": 20, "pieces": 20,
              "grams": 8800, "queued": 0, "open_packs": 0}
    store.close_shift(shift["id"], "OP001", "Asha Kumar", False, totals)


def test_a_closed_shift_is_sent_once(erp, store, tmp_path):
    closed_shift(store)
    worker = SyncWorker(store, make_config(tmp_path, erp.url))

    worker.push_pending()
    worker.push_pending()

    sent = [request[2] for request in erp.requests if request[0].endswith("receive_shift_close")]
    assert len(sent) == 1
    shift = sent[0]["shift"]
    assert (shift["shift_name"], shift["shift_date"], shift["boxes"], shift["closed_by_id"]) == (
        "Day", "2026-12-29", 2, "OP001")
    assert shift["total_weight_grams"] == 8800
    assert shift["uid"].startswith("S1-") and shift["closed_automatically"] is False


def test_an_erp_without_shift_closes_keeps_them_waiting(erp, store, tmp_path):
    erp.old_app = True
    closed_shift(store)

    SyncWorker(store, make_config(tmp_path, erp.url)).push_pending()

    assert len(store.unsynced_shifts()) == 1


def test_shift_names_are_cached_with_the_shift_times(erp, store, tmp_path):
    erp.config_message = {
        **CONFIG_REPLY,
        "shifts": [{"from_time": "9:00:00", "to_time": "20:00:00", "shift_name": "Morning"}],
    }
    SyncWorker(store, make_config(tmp_path, erp.url)).pull_config()

    assert store.limits()["shift_names"] == ["Morning"]
