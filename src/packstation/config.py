"""Station configuration loaded from a JSON file."""

import json
from dataclasses import dataclass
from pathlib import Path

from packstation.scale.base import DEFAULT_STALE_AFTER_SECONDS
from packstation.weighing import HOLD_MS

DEFAULT_SCALE_STALE_AFTER_S = DEFAULT_STALE_AFTER_SECONDS


@dataclass(frozen=True)
class StationConfig:
    station_code: str
    erp_url: str
    api_key: str
    api_secret: str
    db_path: Path
    scale_stale_after_s: float = DEFAULT_SCALE_STALE_AFTER_S

    def __post_init__(self) -> None:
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
        )
