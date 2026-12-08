import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from packstation.config import StationConfig
from packstation.store import CartonStore
from packstation.sync import SyncWorker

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
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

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
                if erp.config_status != 200:
                    return self._reply(erp.config_status, {"exc": "boom"})
                self._reply(200, {"message": CONFIG_REPLY})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                erp.requests.append((self.path, self.headers.get("Authorization"), body))
                carton = body["carton"]
                created = carton["carton_code"] not in erp.saved
                erp.saved[carton["carton_code"]] = carton
                if erp.drop_next_reply:
                    erp.drop_next_reply = False
                    self.close_connection = True
                    self.connection.close()
                    return
                self._reply(200, {"message": {"carton_code": carton["carton_code"],
                                              "created": created}})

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


def make_config(tmp_path, url):
    return StationConfig("S1", url, "key", "secret", tmp_path / "station.db")


def close_carton(store, weights=(1000.0, 1001.0)):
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
    assert payload["total_weight_grams"] == 2001.0
    assert payload["target_weight_grams"] == 1000.0
    assert payload["tolerance_grams"] == 5.0
    assert [pack["sequence"] for pack in payload["packs"]] == [1, 2]
    assert payload["packs"][1]["weight_grams"] == 1001.0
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
            return type("Reply", (), {"status_code": 500, "json": lambda self: {}})()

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
