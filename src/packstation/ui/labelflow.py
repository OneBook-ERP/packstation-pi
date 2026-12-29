"""Which stage of the close / print / label sequence the screen shows, from the station state.

The stages follow the label job the service reports, never a timer alone: "printing" holds
until the service says the printer is done. Each stage stays at least MIN_STAGE_S so it can
be read; the station itself never waits for the screen. A screen that starts (or reconnects)
in the middle of a print resumes at the stage the state shows.
"""

import time
from collections.abc import Callable
from datetime import datetime

from packstation.units import format_weight

CLOSING, PRINTING, PRINTED, FAILED = "closing", "printing", "printed", "failed"
MIN_STAGE_S = 1.2
PRINTED_HOLD_S = 6.0
TARGET_FPS = 25.0
MIN_MEASURED_S = 0.5
EPSILON_S = 1e-6
MIN_FRAMES = 2


KNOWN_PHASES = ("printing", "printed", "failed", "skipped")
PRINT_DEADLINE_S = 15.0  # when the service does not say how long a print may take
WATCHDOG_MARGIN_S = 5.0


def phase_of(job: dict) -> str:
    """The job phase; a phase this screen does not know counts as a failure."""
    phase = job.get("phase")
    return phase if phase in KNOWN_PHASES else "failed"


class LabelSequence:
    """Stage of the sequence for the latest label job; None when nothing is shown.

    A failure shows at once. "Printing" holds until the service reports the result, but never
    longer than the print deadline plus a margin: then the stage becomes FAILED with
    is_stalled ("Printer not responding"), which the operator can always leave.
    """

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
        self.is_stalled = False
        self._stall_dismissed = False
        self._started = 0.0
        self._phase_since = 0.0
        self._job_since = 0.0
        self._last_id: str | None = None  # job ids are new for every print
        self._is_resuming = True
        self._is_unprinted = False
        self._has_moved_on = False

    def reset(self) -> None:
        """The connection is gone: show nothing; the next state decides where to resume."""
        self.stage = None
        self.is_stalled = self._stall_dismissed = False
        self._is_resuming = True

    def update(self, state) -> str | None:
        """Take a state snapshot and return the stage to show now."""
        job = state.label_job
        self._is_unprinted = state.is_label_unprinted
        self._has_moved_on = not state.is_carton_closed and (
            state.pack_count > 0 or state.verdict not in ("empty", "scale_unavailable")
        )
        if job is not None and (self._is_resuming or job.get("id") != self._last_id):
            self._last_id = job.get("id")
            self._start(job)
        elif job is not None and self.job is not None and job.get("id") == self.job.get("id"):
            if phase_of(job) != phase_of(self.job):
                self._phase_since = self.clock()
                self.job = job
                self._after_stall()
            self.job = job
        self._is_resuming = False
        return self.advance()

    def _start(self, job: dict) -> None:
        self.job = job
        self.is_stalled = self._stall_dismissed = False
        self._phase_since = self._job_since = self.clock()
        phase = phase_of(job)
        if self._is_resuming:
            stage = {"printing": PRINTING, "failed": FAILED if self._is_unprinted else None}
            self._enter(stage.get(phase))
        elif phase == "failed":
            self._enter(FAILED)
        else:
            self._enter(CLOSING if job.get("kind") == "close" else PRINTING)

    def _after_stall(self) -> None:
        """A print the operator stopped watching has ended: show how it ended."""
        if self._stall_dismissed and self.stage is None:
            self._stall_dismissed = False
            self._enter({"printed": PRINTED, "failed": FAILED}.get(phase_of(self.job)))

    def _enter(self, stage: str | None, at: float | None = None) -> None:
        self.stage = stage
        self._started = self.clock() if at is None else at

    def advance(self) -> str | None:
        """Move on as far as the state and the minimum times allow."""
        while True:
            stage, stalled = self._next_stage()
            if stage == self.stage and stalled == self.is_stalled:
                return self.stage
            # The new stage began when the old one had been read and the state allowed it.
            if stalled:
                began = self._job_since + self._watchdog_limit_s()
            elif stage == FAILED or self.stage == FAILED:
                began = self._phase_since
            elif self.stage == CLOSING:
                began = self._started + self._min_stage_s
            else:
                began = max(self._started + self._min_stage_s, self._phase_since)
            self.is_stalled = stalled
            self._enter(stage, min(began, self.clock()))

    def _watchdog_limit_s(self) -> float:
        return (self.job.get("deadline_s") or PRINT_DEADLINE_S) + WATCHDOG_MARGIN_S

    def _watchdog_s(self) -> float:
        """Seconds left before a print without a result counts as stalled."""
        return self._watchdog_limit_s() - (self.clock() - self._job_since)

    def _next_stage(self) -> tuple[str | None, bool]:
        if self.stage is None or self.job is None:
            return None, False
        phase = phase_of(self.job)
        if phase == "skipped":
            return None, False
        if phase == "failed" and not self.is_stalled and not (
            self.stage == FAILED and self._is_unprinted
        ):
            return FAILED, False  # a real failure never waits for the stage minimum
        if self.stage == FAILED and phase == "printed" and not self.is_stalled:
            return PRINTED, False  # the waiting label has come out
        elapsed = self.clock() - self._started
        is_read = elapsed >= self._min_stage_s - EPSILON_S
        if self.stage == CLOSING:
            return (PRINTING if is_read else CLOSING), False
        if self.stage == PRINTING:
            if phase == "printed":
                return (PRINTED if is_read else PRINTING), False
            return (FAILED, True) if self._watchdog_s() <= EPSILON_S else (PRINTING, False)
        if self.stage == FAILED and self._is_unprinted and not self.is_stalled:
            # It stays, with Retry and the skip on it, until the next pack is put on.
            return (None if is_read and self._has_moved_on else FAILED), False
        if self.stage == PRINTED:
            is_over = elapsed >= self._printed_hold_s - EPSILON_S or self._has_moved_on
            return (None if is_read and is_over else PRINTED), False
        if self.is_stalled:
            return {"printed": PRINTED, "failed": FAILED}.get(phase, FAILED), phase == "printing"
        return FAILED, False

    def seconds_to_next(self) -> float | None:
        """When to look again; None while only a new state can move the sequence on."""
        if self.stage is None:
            return None
        elapsed = self.clock() - self._started
        if self.stage == CLOSING or (self.stage == PRINTING and phase_of(self.job) == "printed"):
            return max(0.0, self._min_stage_s - elapsed)
        if self.stage == PRINTING:
            return max(0.0, self._watchdog_s())
        if self.stage == FAILED and self._is_unprinted and self._has_moved_on:
            return max(0.0, self._min_stage_s - elapsed)
        if self.stage == PRINTED:
            limit = self._min_stage_s if self._has_moved_on else self._printed_hold_s
            return max(0.0, max(limit, self._min_stage_s) - elapsed)
        return None

    @property
    def is_queued(self) -> bool:
        return self.stage == FAILED and self._is_unprinted and not self.is_stalled

    @property
    def can_dismiss(self) -> bool:
        return self.stage in (PRINTED, FAILED)

    def dismiss(self) -> bool:
        """Operator tap: the printed stage, a stalled print, or a failure that blocks nothing."""
        if not self.can_dismiss:
            return False
        self._stall_dismissed = self.is_stalled
        self.is_stalled = False
        self.stage = None
        return True


def stage_title(stage: str, job: dict, stalled: bool = False) -> str:
    """Headline of a stage, with the reprint number for a reprint."""
    if stalled:
        return "Printer not responding"
    reprint = f"Reprint {job.get('reprint')}" if job.get("kind") == "reprint" else None
    if stage == CLOSING:
        return "Closing carton"
    if stage == PRINTING:
        return f"{reprint} - printing label" if reprint else "Printing label"
    if stage == PRINTED:
        return f"{reprint} printed - stick it on the carton" if reprint else (
            "Label printed - stick it on the carton"
        )
    return f"{reprint} not printed" if reprint else "Printer offline - label queued"


def stage_detail(stage: str, job: dict, stalled: bool = False) -> str:
    """Line under the picture: why a label did not print, otherwise nothing."""
    if stalled:
        return "The printer has not answered - retry, check the printer, or close this"
    if stage != FAILED:
        return ""
    if job.get("error"):
        return job["error"]
    if job.get("phase") not in KNOWN_PHASES:
        return f"The printer reported an unknown state: {job.get('phase')}"
    return "The printer did not answer"


def preview_lines(job: dict) -> tuple[str, str, str, str, str]:
    """What the label card shows: code, item, packs and pieces, weight, time closed."""
    packs, pieces = job.get("pack_count", 0), job.get("qty", 0)
    count = (
        f"{packs} {'pack' if packs == 1 else 'packs'} - {pieces} {'piece' if pieces == 1 else 'pieces'}"
    )
    if job.get("is_partial"):
        count += " (partial)"
    try:
        closed = datetime.fromisoformat(job["closed_at"]).strftime("%d %b %H:%M")
    except (KeyError, TypeError, ValueError):
        closed = ""
    try:
        weight = format_weight(job["total_weight_g"])
    except (KeyError, TypeError):
        weight = ""
    return (str(job.get("code") or ""), str(job.get("item_name") or ""), count, weight, closed)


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


class MotionMode:
    """Full or light animation, from the measured frame rate; light is not for ever.

    Two slow full-speed animations in a row switch to the light animation. While light, every
    PROBE_EVERY-th animation runs at full speed as a probe; a good probe switches back. Light
    animations draw few frames by design, so they are never judged.
    """

    SLOW_IN_A_ROW = 2
    PROBE_EVERY = 4

    def __init__(self):
        self.is_light = False
        self._slow = 0
        self._light_runs = 0
        self._running_light = False

    def start_animation(self) -> bool:
        """Whether the animation starting now runs light."""
        if not self.is_light:
            self._running_light = False
        else:
            self._light_runs += 1
            self._running_light = self._light_runs % self.PROBE_EVERY != 0
        return self._running_light

    def record(self, fps: float | None) -> None:
        """Frame rate of the animation that just ended (None: nothing to judge)."""
        if fps is None or self._running_light:
            return
        if not is_too_slow(fps):
            self._slow = 0
            self.is_light = False
        elif not self.is_light:
            self._slow += 1
            if self._slow >= self.SLOW_IN_A_ROW:
                self.is_light = True
                self._light_runs = 0
