"""Which stage of the close / print / label sequence the screen shows, from the station state.

The stages follow the label job the service reports, never a timer alone: "printing" holds
until the service says the printer is done. Each stage stays at least MIN_STAGE_S so it can
be read; the station itself never waits for the screen. A screen that starts (or reconnects)
in the middle of a print resumes at the stage the state shows.
"""

import time
from collections.abc import Callable
from datetime import datetime

CLOSING, PRINTING, PRINTED, FAILED = "closing", "printing", "printed", "failed"
MIN_STAGE_S = 1.2
PRINTED_HOLD_S = 6.0
TARGET_FPS = 25.0
MIN_MEASURED_S = 0.5
EPSILON_S = 1e-6
MIN_FRAMES = 2


class LabelSequence:
    """Stage of the sequence for the latest label job; None when nothing is shown."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        min_stage_s: float = MIN_STAGE_S,
        printed_hold_s: float = PRINTED_HOLD_S,
    ):
        self.clock = clock
        self._min_stage_s = min_stage_s
        self._printed_hold_s = printed_hold_s
        self.stage: str | None = None
        self.job: dict | None = None
        self._started = 0.0
        self._phase_since = 0.0
        self._last_id: str | None = None  # job ids are new for every print
        self._is_resuming = True
        self._is_unprinted = False
        self._has_moved_on = False

    def reset(self) -> None:
        """The connection is gone: show nothing; the next state decides where to resume."""
        self.stage = None
        self._is_resuming = True

    def update(self, state) -> str | None:
        """Take a state snapshot and return the stage to show now."""
        job = state.label_job
        self._is_unprinted = state.is_label_unprinted
        self._has_moved_on = not state.is_carton_closed and (
            state.pack_count > 0 or state.verdict not in ("empty", "scale_unavailable")
        )
        if job is not None and (self._is_resuming or job["id"] != self._last_id):
            self._last_id = job["id"]
            self._start(job)
        elif job is not None and self.job is not None and job["id"] == self.job["id"]:
            if job["phase"] != self.job["phase"]:
                self._phase_since = self.clock()
            self.job = job
        self._is_resuming = False
        return self.advance()

    def _start(self, job: dict) -> None:
        self.job = job
        self._phase_since = self.clock()
        if self._is_resuming:
            stage = {"printing": PRINTING, "failed": FAILED if self._is_unprinted else None}
            self._enter(stage.get(job["phase"]))
        else:
            self._enter(CLOSING if job["kind"] == "close" else PRINTING)

    def _enter(self, stage: str | None, at: float | None = None) -> None:
        self.stage = stage
        self._started = self.clock() if at is None else at

    def advance(self) -> str | None:
        """Move on as far as the state and the minimum times allow."""
        while True:
            stage = self._next_stage()
            if stage == self.stage:
                return self.stage
            # The new stage began when the old one had been read and the state allowed it.
            began = self._started + self._min_stage_s
            if self.stage == PRINTING:
                began = max(began, self._phase_since)
            self._enter(stage, min(began, self.clock()))

    def _next_stage(self) -> str | None:
        if self.stage is None or self.job is None:
            return None
        phase = self.job["phase"]
        if phase == "skipped":
            return None
        elapsed = self.clock() - self._started
        is_read = elapsed >= self._min_stage_s - EPSILON_S
        if self.stage == CLOSING:
            return PRINTING if is_read else CLOSING
        if self.stage == PRINTING:
            if is_read and phase in ("printed", "failed"):
                return PRINTED if phase == "printed" else FAILED
            return PRINTING
        if self.stage == PRINTED:
            is_over = elapsed >= self._printed_hold_s - EPSILON_S or self._has_moved_on
            return None if is_read and is_over else PRINTED
        if self.job["kind"] != "reprint" and not self._is_unprinted:
            return None  # the label was printed or skipped by another way
        return FAILED

    def seconds_to_next(self) -> float | None:
        """When to look again; None while only a new state can move the sequence on."""
        if self.stage is None:
            return None
        elapsed = self.clock() - self._started
        if self.stage == CLOSING or (self.stage == PRINTING and self.job["phase"] != "printing"):
            return max(0.0, self._min_stage_s - elapsed)
        if self.stage == PRINTED:
            limit = self._min_stage_s if self._has_moved_on else self._printed_hold_s
            return max(0.0, max(limit, self._min_stage_s) - elapsed)
        return None

    @property
    def is_blocking(self) -> bool:
        """A failure that must be printed or skipped before packing goes on."""
        return self.stage == FAILED and self._is_unprinted

    @property
    def can_dismiss(self) -> bool:
        return self.stage == PRINTED or (self.stage == FAILED and not self._is_unprinted)

    def dismiss(self) -> bool:
        """Operator tap: only the printed stage or a failure that blocks nothing can go."""
        if not self.can_dismiss:
            return False
        self.stage = None
        return True


def stage_title(stage: str, job: dict) -> str:
    """Headline of a stage, with the reprint number for a reprint."""
    reprint = f"Reprint {job['reprint']}" if job.get("kind") == "reprint" else None
    if stage == CLOSING:
        return "Closing carton"
    if stage == PRINTING:
        return f"{reprint} - printing label" if reprint else "Printing label"
    if stage == PRINTED:
        return f"{reprint} printed - stick it on the carton" if reprint else (
            "Label printed - stick it on the carton"
        )
    return f"{reprint} not printed" if reprint else "Label not printed"


def stage_detail(stage: str, job: dict) -> str:
    """Line under the picture: the printer error on a failure, otherwise nothing."""
    if stage == FAILED:
        return job.get("error") or "The printer did not answer"
    return ""


def preview_lines(job: dict) -> tuple[str, str, str, str, str]:
    """What the label card shows: code, item, packs and pieces, weight, time closed."""
    packs, pieces = job["pack_count"], job["qty"]
    count = (
        f"{packs} {'pack' if packs == 1 else 'packs'} - {pieces} {'piece' if pieces == 1 else 'pieces'}"
    )
    if job.get("is_partial"):
        count += " (partial)"
    closed_at = job.get("closed_at")
    closed = datetime.fromisoformat(closed_at).strftime("%d %b %H:%M") if closed_at else ""
    return (
        job["code"],
        job["item_name"],
        count,
        f"{job['total_weight_g'] / 1000:.3f} kg",
        closed,
    )


class FrameMeter:
    """Frames drawn during one animation, to tell whether the display keeps up."""

    def __init__(self):
        self._started: float | None = None
        self._frames = 0

    def begin(self, now: float) -> None:
        self._started = now
        self._frames = 0

    def frame(self) -> None:
        if self._started is not None:
            self._frames += 1

    def finish(self, now: float) -> float | None:
        """Frames per second, or None when the animation was too short to tell."""
        started, self._started = self._started, None
        if started is None or now - started < MIN_MEASURED_S or self._frames < MIN_FRAMES:
            return None  # too short, or nothing drawn (screen covered): nothing to judge
        return self._frames / (now - started)


def is_too_slow(fps: float | None) -> bool:
    return fps is not None and fps < TARGET_FPS
