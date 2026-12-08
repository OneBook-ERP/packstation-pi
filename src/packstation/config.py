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
from packstation.weighing import HOLD_MS

DEFAULT_SCALE_STALE_AFTER_S = DEFAULT_STALE_AFTER_SECONDS
LABEL_WIDTH_RANGE_MM = (50, 120)
LABEL_HEIGHT_RANGE_MM = (30, 300)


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
        if not isinstance(self.reduce_motion, bool):
            raise ValueError(  # noqa: TRY004 - every config error is a ValueError
                f"reduce_motion must be true or false, got {self.reduce_motion!r}"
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
        )
