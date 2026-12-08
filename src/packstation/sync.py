"""Background sync of closed cartons to ERPNext."""

import logging
import threading
from dataclasses import dataclass

import requests

from packstation.config import StationConfig
from packstation.store import CartonRecord, CartonStore

LOGGER = logging.getLogger(__name__)

INITIAL_BACKOFF_S = 5
MAXIMUM_BACKOFF_S = 300
REQUEST_TIMEOUT_S = 10
METHOD_PATH = "/api/method/ob_packstation.api."


@dataclass(frozen=True)
class ItemConfig:
    item: str
    item_name: str
    target_g: float
    tolerance_g: float
    packs_per_carton: int


class SyncWorker:
    """Pushes cartons and pulls item config without ever raising on network errors."""

    def __init__(
        self,
        store: CartonStore,
        config: StationConfig,
        session: requests.Session | None = None,
    ):
        self._store = store
        self._config = config
        self._session = session or requests.Session()
        self._stop = threading.Event()
        self.retry_delay_s = 0

    def push_pending(self) -> int:
        """Send unsynced cartons oldest first; stop at the first failure."""
        synced = 0
        for carton in self._store.unsynced_cartons():
            if not self._push(carton):
                break
            self._store.mark_synced(carton.code)
            synced += 1
        return synced

    def pull_config(self) -> ItemConfig | None:
        """Fetch the station's item config and cache it; None when unreachable."""
        message = self._call("get", "get_station_config")
        if message is None:
            return None
        item_config = ItemConfig(
            item=message["item"],
            item_name=message["item_name"],
            target_g=message["target_weight_grams"],
            tolerance_g=message["tolerance_grams"],
            packs_per_carton=message["packs_per_carton"],
        )
        self._store.save_item_config(vars(item_config))
        return item_config

    def run_forever(self, interval_s: float = 10.0) -> None:
        """Sync in a loop until stop() is called, backing off while offline."""
        while not self._stop.is_set():
            self.push_pending()
            if not self.retry_delay_s:
                self.pull_config()
            self._stop.wait(self.retry_delay_s or interval_s)

    def stop(self) -> None:
        self._stop.set()

    def _push(self, carton: CartonRecord) -> bool:
        """Posting is safe to repeat: ERPNext dedupes on the carton code."""
        message = self._call("post", "receive_carton", {"carton": carton_payload(carton, self._config)})
        return message is not None

    def _call(self, verb: str, method: str, body: dict | None = None) -> dict | None:
        try:
            reply = self._request(verb, method, body)
            if reply.status_code != 200:
                raise requests.HTTPError(f"status {reply.status_code}")
            message = reply.json()["message"]
        except (requests.RequestException, ValueError, KeyError) as error:
            LOGGER.warning("Sync call %s failed: %s", method, type(error).__name__)
            self._record_failure()
            return None
        self.retry_delay_s = 0
        return message

    def _request(self, verb: str, method: str, body: dict | None):
        send = getattr(self._session, verb)
        return send(
            self._config.erp_url.rstrip("/") + METHOD_PATH + method,
            headers={"Authorization": f"token {self._config.api_key}:{self._config.api_secret}"},
            timeout=REQUEST_TIMEOUT_S,
            **({"json": body} if body is not None else {}),
        )

    def _record_failure(self) -> None:
        doubled = self.retry_delay_s * 2 or INITIAL_BACKOFF_S
        self.retry_delay_s = min(doubled, MAXIMUM_BACKOFF_S)


def carton_payload(carton: CartonRecord, config: StationConfig) -> dict:
    """Build the receive_carton payload for a closed carton."""
    return {
        "carton_code": carton.code,
        "station_code": config.station_code,
        "item": carton.item,
        "pack_count": len(carton.packs),
        "total_weight_grams": sum(pack.weight_g for pack in carton.packs),
        "target_weight_grams": carton.target_g,
        "tolerance_grams": carton.tolerance_g,
        "is_partial": carton.is_partial,
        "closed_at": carton.closed_at,
        "reprint_count": carton.reprint_count,
        "packs": [
            {"sequence": number, "weight_grams": pack.weight_g, "weighed_at": pack.weighed_at}
            for number, pack in enumerate(carton.packs, start=1)
        ],
    }
