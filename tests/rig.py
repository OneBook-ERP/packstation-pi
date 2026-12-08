from packstation.config import StationConfig
from packstation.printing.transport import PrinterError, SimulatedPrinter
from packstation.scale.simulated import SimulatedScale
from packstation.service import RuntimeOptions, StationService
from packstation.store import CartonStore
from packstation.weighing import PackCounter

ITEM_CONFIG = {
    "item": "ITEM-1",
    "item_name": "Masala Peanuts",
    "target_g": 1000,
    "tolerance_g": 20,
    "packs_per_carton": 10,
}


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FailingPrinter(SimulatedPrinter):
    def __init__(self):
        super().__init__()
        self.is_broken = True

    def send(self, data):
        if self.is_broken:
            raise PrinterError("Cannot write to printer device /dev/usb/lp0")
        super().send(data)


class Rig:
    def __init__(self, tmp_path, printer=None, options=None, with_config=True, store_clock=None):
        self.clock = FakeClock()
        self.scale = SimulatedScale()
        self.printer = printer or SimulatedPrinter()
        self.store = CartonStore(
            tmp_path / "station.db", station_code="PS-1", **({"clock": store_clock} if store_clock else {})
        )
        if with_config:
            self.store.save_item_config(ITEM_CONFIG)
        self.config = StationConfig("PS-1", "http://erp", "key", "secret", tmp_path / "station.db")
        self.options = options or RuntimeOptions()
        self.service = self.build_service()

    def build_service(self, online_probe=lambda: False, **extra):
        service = self.new_service(online_probe, **extra)
        service.tick()
        return service

    def new_service(self, online_probe=lambda: False, **extra):
        return StationService(
            self.config,
            self.scale,
            self.printer,
            self.store,
            counter_factory=self.make_counter,
            options=self.options,
            online_probe=online_probe,
            **extra,
        )

    def make_counter(self, target_g, tolerance_g, packs_per_carton):
        return PackCounter(
            round(target_g), round(tolerance_g), packs_per_carton, clock=self.clock
        )

    def weigh_pack(self, grams=1000):
        self.scale.set_weight(grams)
        self.service.tick()
        self.clock.advance(1.1)
        state = self.service.tick()
        self.scale.set_weight(0)
        self.service.tick()
        return state

    def weigh_packs(self, count):
        return [self.weigh_pack() for _ in range(count)][-1]
