"""Station configuration loaded from a JSON file."""

import json
from dataclasses import dataclass
from pathlib import Path

from packstation.printing.label import (
    DEFAULT_DENSITY,
    DEFAULT_LABEL_HEIGHT_MM,
    DEFAULT_LABEL_WIDTH_MM,
    DEFAULT_MARGIN_LEFT_MM,
    DEFAULT_ROW_GAP_MM,
    DEFAULT_SPEED,
    LabelSize,
)
from packstation.scale.base import DEFAULT_STALE_AFTER_SECONDS
from packstation.weighing import DEFAULT_STABLE_BAND_G, MIN_HOLD_S

DEFAULT_SCALE_STALE_AFTER_S = DEFAULT_STALE_AFTER_SECONDS
# One label (one column of the roll). Below 50 x 30 mm the compact layout is used.
LABEL_WIDTH_RANGE_MM = (25, 120)
LABEL_HEIGHT_RANGE_MM = (20, 300)
LABEL_COLUMNS_RANGE = (1, 4)
LABEL_ROW_WIDTH_MAX_MM = 120  # the printer page: no 4-inch printer takes more
# Printable width of the print head. 104 mm (832 dots) is a typical 4-inch head; the Helett
# H30C Pro's real width is NOT verified - confirm it from the manual or the SELFTEST page.
DEFAULT_LABEL_HEAD_WIDTH_MM = 104
LABEL_HEAD_WIDTH_RANGE_MM = (25, 120)
LABEL_MARGIN_RANGE_MM = (0, 10)
LABEL_ROW_GAP_RANGE_MM = (0, 10)
LABEL_DENSITY_RANGE = (0, 15)  # TSPL DENSITY: darkness
LABEL_SPEED_RANGE = (1, 6)  # TSPL SPEED: inches per second
DEFAULT_AUTO_LOCK_MINUTES = 15
AUTO_LOCK_RANGE_MINUTES = (0, 720)  # 0: never lock on idle
# How far a reading of the 1 s hold may stray from the hold's mean. 5 g is one division of the
# OPAL scale; the counter never uses more than half the item's tolerance.
STABLE_BAND_RANGE_G = (1, 50)


@dataclass(frozen=True)
class StationConfig:
    station_code: str
    erp_url: str
    api_key: str
    api_secret: str
    db_path: Path
    scale_stale_after_s: float = DEFAULT_SCALE_STALE_AFTER_S
    label_width_mm: int = DEFAULT_LABEL_WIDTH_MM
    label_height_mm: int = DEFAULT_LABEL_HEIGHT_MM
    # Labels across the roll; the same label prints in every column (see LabelSize).
    label_columns: int = 1
    label_column_pitch_mm: float | None = None  # None: label width + 2 mm
    label_margin_left_mm: float = DEFAULT_MARGIN_LEFT_MM
    label_row_width_mm: float | None = None  # None: margins + columns
    label_row_gap_mm: float = DEFAULT_ROW_GAP_MM
    label_density: int = DEFAULT_DENSITY
    label_speed: int = DEFAULT_SPEED
    label_direction: int = 0  # TSPL DIRECTION 0 or 1
    label_head_width_mm: float = DEFAULT_LABEL_HEAD_WIDTH_MM
    reduce_motion: bool = False
    # Operator login. A config without the key keeps the earlier unlocked flow, so an upgraded
    # station never stops the line; new installs get "login_required": true from
    # deploy/config.example.json.
    login_required: bool = False
    auto_lock_minutes: int = DEFAULT_AUTO_LOCK_MINUTES
    label_show_operator: bool = False
    scale_stable_band_g: int = DEFAULT_STABLE_BAND_G

    @property
    def label_size(self) -> LabelSize:
        return LabelSize(
            self.label_width_mm,
            self.label_height_mm,
            columns=self.label_columns,
            column_pitch_mm=self.label_column_pitch_mm,
            margin_left_mm=self.label_margin_left_mm,
            fixed_row_width_mm=self.label_row_width_mm,
            row_gap_mm=self.label_row_gap_mm,
            density=self.label_density,
            speed=self.label_speed,
            direction=self.label_direction,
        )

    def _check_label_row(self) -> None:
        for name, (low, high) in (
            ("label_columns", LABEL_COLUMNS_RANGE),
            ("label_density", LABEL_DENSITY_RANGE),
            ("label_speed", LABEL_SPEED_RANGE),
            ("label_direction", (0, 1)),
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{name} must be a whole number from {low} to {high}, got {value!r}")
        for name, (low, high) in (
            ("label_margin_left_mm", LABEL_MARGIN_RANGE_MM),
            ("label_row_gap_mm", LABEL_ROW_GAP_RANGE_MM),
            ("label_column_pitch_mm", (1, LABEL_ROW_WIDTH_MAX_MM)),
            ("label_row_width_mm", (1, LABEL_ROW_WIDTH_MAX_MM)),
            ("label_head_width_mm", LABEL_HEAD_WIDTH_RANGE_MM),
        ):
            value = getattr(self, name)
            if value is None and name in ("label_column_pitch_mm", "label_row_width_mm"):
                continue
            if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
                raise ValueError(f"{name} must be a number of mm from {low} to {high}, got {value!r}")
        size = self.label_size
        if size.columns > 1 and size.pitch_mm < size.width_mm:
            raise ValueError(
                f"label_column_pitch_mm {size.pitch_mm:g} is less than the label width"
                f" {size.width_mm} mm: the columns would overlap"
            )
        if size.cells_width_mm > size.row_width_mm or size.row_width_mm > LABEL_ROW_WIDTH_MAX_MM:
            raise ValueError(
                f"label_row_width_mm {size.row_width_mm:g} must hold the {size.columns} column(s)"
                f" ({size.cells_width_mm:g} mm) and be at most {LABEL_ROW_WIDTH_MAX_MM} mm"
            )
        if size.row_width_mm > self.label_head_width_mm:
            raise ValueError(
                f"the label row is {size.row_width_mm:g} mm wide ({size.columns} x"
                f" {size.width_mm} mm labels, pitch {size.pitch_mm:g} mm, margin"
                f" {size.margin_left_mm:g} mm) but the print head is label_head_width_mm"
                f" {self.label_head_width_mm:g} mm: the right side would not print. Set"
                " label_head_width_mm to the printer's real printable width (manual or SELFTEST"
                " page), or narrow the row (label_row_width_mm, label_column_pitch_mm,"
                " label_margin_left_mm, label_columns)"
            )

    def __post_init__(self) -> None:
        for name, (low, high) in (
            ("label_width_mm", LABEL_WIDTH_RANGE_MM),
            ("label_height_mm", LABEL_HEIGHT_RANGE_MM),
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{name} must be a whole number of mm from {low} to {high}, got {value!r}")
        self._check_label_row()
        for name in ("reduce_motion", "login_required", "label_show_operator"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(  # noqa: TRY004 - every config error is a ValueError
                    f"{name} must be true or false, got {getattr(self, name)!r}"
                )
        low, high = AUTO_LOCK_RANGE_MINUTES
        minutes = self.auto_lock_minutes
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not low <= minutes <= high:
            raise ValueError(
                f"auto_lock_minutes must be a whole number from {low} (never) to {high}, got {minutes!r}"
            )
        low, high = STABLE_BAND_RANGE_G
        band = self.scale_stable_band_g
        if isinstance(band, bool) or not isinstance(band, int) or not low <= band <= high:
            raise ValueError(
                f"scale_stable_band_g must be a whole number of grams from {low} to {high},"
                f" got {band!r}"
            )
        if not 0 < self.scale_stale_after_s < MIN_HOLD_S:
            raise ValueError(
                f"scale_stale_after_s must be above 0 and below the {MIN_HOLD_S} s shortest hold,"
                f" got {self.scale_stale_after_s}"
            )

    @classmethod
    def from_file(cls, path: Path) -> "StationConfig":
        """Read the configuration file at the given path."""
        values = json.loads(Path(path).read_text())
        return cls(
            station_code=values["station_code"],
            erp_url=values["erp_url"],
            api_key=values["api_key"],
            api_secret=values["api_secret"],
            db_path=Path(values["db_path"]),
            scale_stale_after_s=values.get("scale_stale_after_s", DEFAULT_SCALE_STALE_AFTER_S),
            label_width_mm=values.get("label_width_mm", DEFAULT_LABEL_WIDTH_MM),
            label_height_mm=values.get("label_height_mm", DEFAULT_LABEL_HEIGHT_MM),
            label_columns=values.get("label_columns", 1),
            label_column_pitch_mm=values.get("label_column_pitch_mm"),
            label_margin_left_mm=values.get("label_margin_left_mm", DEFAULT_MARGIN_LEFT_MM),
            label_row_width_mm=values.get("label_row_width_mm"),
            label_row_gap_mm=values.get("label_row_gap_mm", DEFAULT_ROW_GAP_MM),
            label_density=values.get("label_density", DEFAULT_DENSITY),
            label_speed=values.get("label_speed", DEFAULT_SPEED),
            label_direction=values.get("label_direction", 0),
            label_head_width_mm=values.get("label_head_width_mm", DEFAULT_LABEL_HEAD_WIDTH_MM),
            reduce_motion=values.get("reduce_motion", False),
            login_required=values.get("login_required", False),
            auto_lock_minutes=values.get("auto_lock_minutes", DEFAULT_AUTO_LOCK_MINUTES),
            label_show_operator=values.get("label_show_operator", False),
            scale_stable_band_g=values.get("scale_stable_band_g", DEFAULT_STABLE_BAND_G),
        )
