"""The label job in the station state: what the close/print animation is driven by."""

import json
from datetime import datetime

import pytest
from rig import FailingPrinter, Rig
from test_service import BlockingPrinter, close_on_a_thread

from packstation.config import StationConfig
from packstation.printing.transport import SimulatedPrinter
from packstation.service import StationState


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_no_label_job_before_any_carton_closes(rig):
    assert rig.service.tick().label_job is None


def test_closing_a_carton_reports_a_printed_close_job_with_the_label_preview(rig):
    rig.weigh_packs(10)
    carton = rig.service.close_carton()

    job = rig.service.tick().label_job

    assert job["kind"] == "close"
    assert job["phase"] == "printed"
    assert job["error"] is None
    assert job["code"] == carton.code
    assert job["item_name"] == "Masala Peanuts"
    assert (job["pack_count"], job["qty"], job["total_weight_g"]) == (10, 10, 10000)
    assert job["reprint"] == 0
    assert job["is_partial"] is False
    assert datetime.fromisoformat(job["closed_at"]).tzinfo is not None
    assert isinstance(job["id"], str) and job["id"]


def test_the_job_holds_printing_until_the_printer_reports_done(tmp_path):
    printer = BlockingPrinter()
    rig = Rig(tmp_path, printer=printer)
    rig.weigh_packs(2)
    thread, _outcome = close_on_a_thread(rig)
    assert printer.started.wait(5)

    printing = rig.service.tick().label_job
    assert (printing["kind"], printing["phase"]) == ("close", "printing")
    assert printing["is_partial"] is True

    printer.release.set()
    thread.join(5)
    printed = rig.service.tick().label_job
    assert printed["phase"] == "printed"
    assert printed["id"] == printing["id"]


def test_a_failed_print_reports_the_printer_error(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(3)
    rig.service.close_partial()

    state = rig.service.tick()

    assert state.label_job["phase"] == "failed"
    assert state.label_job["error"] == "Cannot write to printer device /dev/usb/lp0"
    assert state.is_label_unprinted


def test_retrying_an_unprinted_label_is_a_new_print_job_not_a_reprint(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(3)
    rig.service.close_partial()
    failed = rig.service.tick().label_job
    rig.printer.is_broken = False

    rig.service.reprint_last()

    job = rig.service.tick().label_job
    assert job["id"] != failed["id"]
    assert (job["kind"], job["phase"], job["reprint"]) == ("print", "printed", 0)


def test_reprints_are_numbered(rig):
    rig.weigh_packs(10)
    rig.service.close_carton()
    first_id = rig.service.tick().label_job["id"]

    rig.service.reprint_last()
    once = rig.service.tick().label_job
    rig.service.reprint_last()
    twice = rig.service.tick().label_job

    assert (once["kind"], once["phase"], once["reprint"]) == ("reprint", "printed", 1)
    assert (twice["kind"], twice["reprint"]) == ("reprint", 2)
    assert len({first_id, once["id"], twice["id"]}) == 3


def test_a_failed_reprint_keeps_its_number_and_the_error(rig):
    rig.weigh_packs(10)
    rig.service.close_carton()
    rig.printer = rig.service._printer = FailingPrinter()

    assert rig.service.handle_command({"cmd": "reprint"})["ok"] is False

    state = rig.service.tick()
    assert (state.label_job["kind"], state.label_job["phase"]) == ("reprint", "failed")
    assert state.label_job["reprint"] == 1
    assert not state.is_label_unprinted


def test_skipping_the_label_ends_the_job_as_skipped(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(2)
    rig.service.close_partial()

    rig.service.skip_label("Printer broken, labelled by hand")

    assert rig.service.tick().label_job["phase"] == "skipped"


def test_after_a_restart_an_unprinted_carton_comes_back_as_a_failed_job(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(2)
    carton = rig.service.close_partial()

    job = rig.build_service().tick().label_job

    assert (job["kind"], job["phase"], job["code"]) == ("print", "failed", carton.code)
    assert job["error"] == f"Label not printed for {carton.code}"


def test_after_a_restart_a_printed_carton_has_no_job(rig):
    rig.weigh_packs(2)
    rig.service.close_partial()

    assert rig.build_service().tick().label_job is None


def test_a_test_label_is_not_a_label_job(rig):
    assert rig.service.handle_command({"cmd": "test_device", "device": "printer"})["ok"] is True

    assert rig.service.tick().label_job is None


def test_a_simulated_printer_test_says_it_was_simulated(rig):
    reply = rig.service.handle_command({"cmd": "test_device", "device": "printer"})

    assert reply["simulated"] is True


def test_reduce_motion_comes_from_the_station_config(tmp_path):
    rig = Rig(tmp_path)
    assert rig.service.tick().reduce_motion is False
    rig.config = StationConfig("PS-1", "http://erp", "key", "secret", tmp_path / "station.db",
                               reduce_motion=True)

    assert rig.build_service().tick().reduce_motion is True


def test_reduce_motion_is_read_from_the_config_file_and_must_be_true_or_false(tmp_path):
    values = {"station_code": "S", "erp_url": "u", "api_key": "k", "api_secret": "s",
              "db_path": str(tmp_path / "db")}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(values))
    assert StationConfig.from_file(path).reduce_motion is False
    path.write_text(json.dumps({**values, "reduce_motion": True}))
    assert StationConfig.from_file(path).reduce_motion is True
    path.write_text(json.dumps({**values, "reduce_motion": "yes"}))
    with pytest.raises(ValueError, match="reduce_motion"):
        StationConfig.from_file(path)


class BrokenTransport(SimulatedPrinter):
    """A transport that fails with something other than PrinterError."""

    def __init__(self, error):
        super().__init__()
        self.error = error

    def send(self, data):
        if self.error is not None:
            raise self.error
        super().send(data)


@pytest.mark.parametrize("error", [ValueError("bad baud rate"), OSError(5, "I/O error")])
def test_any_transport_error_ends_the_job_as_failed_and_frees_the_printer(tmp_path, error):
    printer = BrokenTransport(error)
    rig = Rig(tmp_path, printer=printer)
    rig.weigh_packs(2)

    carton = rig.service.close_partial()

    state = rig.service.tick()
    assert state.label_job["phase"] == "failed"
    assert state.label_job["error"].startswith("The label could not be sent")
    assert state.is_label_unprinted
    assert state.printer_error
    printer.error = None
    rig.service.reprint_last()  # the print lock was released
    assert rig.store.last_closed_carton().printed_at is not None
    assert carton.code.encode() in printer.sent[-1]


def test_a_test_label_with_any_transport_error_is_reported(rig):
    rig.service._printer = BrokenTransport(ValueError("bad"))

    reply = rig.service.handle_command({"cmd": "test_device", "device": "printer"})

    assert reply["ok"] is False
    assert reply["error"].startswith("The label could not be sent")
    rig.service._printer = SimulatedPrinter()
    assert rig.service.handle_command({"cmd": "test_device", "device": "printer"})["ok"] is True


def test_failed_and_not_printing_are_set_together_under_the_lock(tmp_path):
    rig = Rig(tmp_path, printer=FailingPrinter())
    rig.weigh_packs(2)
    seen = []
    original = rig.service._end_print

    def end_print():
        seen.append((rig.service._lock._is_owned(), rig.service._label_job["phase"]))
        original()

    rig.service._end_print = end_print

    rig.service.close_partial()

    assert seen == [(True, "failed")]


def test_a_record_failure_after_printing_still_ends_the_job(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    rig.weigh_packs(2)

    def broken(_carton_id):
        raise OSError("disk full")

    monkeypatch.setattr(rig.store, "mark_printed", broken)
    with pytest.raises(OSError):
        rig.service.close_partial()

    job = rig.service.tick().label_job
    assert job["phase"] == "failed"
    assert job["error"]
    assert not rig.service._is_printing


def test_the_job_carries_the_print_deadline(tmp_path):
    rig = Rig(tmp_path)
    rig.weigh_packs(1)
    rig.service.close_partial()
    assert rig.service.tick().label_job["deadline_s"] == 15

    printer = SimulatedPrinter()
    printer.timeout_seconds = 5.0
    rig.service._printer = printer
    rig.service.reprint_last()
    assert rig.service.tick().label_job["deadline_s"] == 10


def test_an_older_screen_reads_a_newer_state_with_extra_keys(rig):
    text = rig.service.tick().to_json()
    newer = json.dumps({**json.loads(text), "something_new": 1})

    assert StationState.from_json(newer) == StationState.from_json(text)
