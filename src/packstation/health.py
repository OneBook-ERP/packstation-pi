"""The station computer's own health, read from Linux; each reading is optional."""

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

FIELDS = (
    "cpu_temp_c",
    "under_voltage",
    "throttled",
    "mem_free_mb",
    "disk_free_mb",
    "load_1m",
    "uptime_s",
    "wifi_dbm",
)
UNDER_VOLTAGE_NOW, THROTTLED_NOW = 0x1, 0x4


def firmware_throttled() -> str:
    """The Raspberry Pi firmware's flags, as "throttled=0x50005"."""
    reply = subprocess.run(
        ["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=3, check=True
    )
    return reply.stdout


def read_health(root: Path = Path("/"), throttled: Callable[[], str] = firmware_throttled) -> dict:
    health = {}

    def attempt(read: Callable[[], dict]) -> None:
        try:
            health.update(read())
        except (OSError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
            pass  # not this kind of machine, or a source that cannot be read just now

    def temperature() -> dict:
        millidegrees = (root / "sys/class/thermal/thermal_zone0/temp").read_text()
        return {"cpu_temp_c": round(int(millidegrees) / 1000, 1)}

    def power() -> dict:
        flags = int(throttled().strip().split("=")[1], 16)
        return {
            "under_voltage": int(bool(flags & UNDER_VOLTAGE_NOW)),
            "throttled": int(bool(flags & THROTTLED_NOW)),
        }

    def memory() -> dict:
        for line in (root / "proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return {"mem_free_mb": int(line.split()[1]) // 1024}
        return {}

    def uptime() -> dict:
        return {"uptime_s": int(float((root / "proc/uptime").read_text().split()[0]))}

    def wifi() -> dict:
        row = (root / "proc/net/wireless").read_text().splitlines()[2]
        return {"wifi_dbm": int(float(row.split()[3]))}

    attempt(temperature)
    attempt(power)
    attempt(memory)
    attempt(uptime)
    attempt(wifi)
    attempt(lambda: {"disk_free_mb": shutil.disk_usage(root).free // (1024 * 1024)})
    attempt(lambda: {"load_1m": round(os.getloadavg()[0], 2)})
    return health
