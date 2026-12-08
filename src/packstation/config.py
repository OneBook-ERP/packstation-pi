"""Station configuration loaded from a JSON file."""

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class StationConfig:
    station_code: str
    erp_url: str
    api_key: str
    api_secret: str
    db_path: Path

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
        )
