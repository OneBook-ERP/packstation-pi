"""Station configuration loaded from a JSON file."""

import json
from dataclasses import dataclass
from pathlib import Path

from packstation.printing.label import (
    DEFAULT_LABEL_HEIGHT_MM,
    DEFAULT_LABEL_WIDTH_MM,
    LabelSize,
)
from packstation.scale.base import DEFAULT_STALE_AFTER_SECONDS
from packstation.weighing import DEFAULT_STABLE_BAND_G, HOLD_MS

DEFAULT_SCALE_STALE_AFTER_S = DEFAULT_STALE_AFTER_SECONDS
LABEL_WIDTH_RANGE_MM = (50, 120)
LABEL_HEIGHT_RANGE_MM = (30, 300)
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
        return LabelSize(self.label_width_mm, self.label_height_mm)

    def __post_init__(self) -> None:
        for name, (low, high) in (
            ("label_width_mm", LABEL_WIDTH_RANGE_MM),
            ("label_height_mm", LABEL_HEIGHT_RANGE_MM),
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{name} must be a whole number of mm from {low} to {high}, got {value!r}")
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
                f"scale_stable_band_g must be a whole number of grams from {low} to {high}"
                f" (and below half the item tolerance to matter), got {band!r}"
            )
        if not 0 < self.scale_stale_after_s < HOLD_MS / 1000:
            raise ValueError(
                f"scale_stale_after_s must be above 0 and below the {HOLD_MS / 1000:g} s hold,"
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
            reduce_motion=values.get("reduce_motion", False),
            login_required=values.get("login_required", False),
            auto_lock_minutes=values.get("auto_lock_minutes", DEFAULT_AUTO_LOCK_MINUTES),
            label_show_operator=values.get("label_show_operator", False),
            scale_stable_band_g=values.get("scale_stable_band_g", DEFAULT_STABLE_BAND_G),
        )
