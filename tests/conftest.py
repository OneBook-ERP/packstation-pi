import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(autouse=True)
def close_scales_left_running(monkeypatch):
    """Stop every scale reader a test started (e.g. through main()), so a reader thread never
    outlives its test and reads from another test's patched serial port."""
    from packstation.scale.serial_scale import SerialScale

    started = []
    original = SerialScale.__init__

    def tracking(self, *arguments, **options):
        started.append(self)
        original(self, *arguments, **options)

    monkeypatch.setattr(SerialScale, "__init__", tracking)
    yield
    for scale in started:
        scale.close()
