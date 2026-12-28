"""What the station computer reports about itself; a reading it cannot take is left out."""

from packstation.health import read_health
from packstation.sync import telemetry_query


def fake_root(tmp_path):
    files = {
        "sys/class/thermal/thermal_zone0/temp": "61300\n",
        "proc/meminfo": "MemTotal: 8005632 kB\nMemAvailable: 6879232 kB\n",
        "proc/uptime": "3600.55 1000.00\n",
        "proc/net/wireless": "header\nheader\n wlan0: 0000   55.  -55.  -256  0 0 0 0 0 0\n",
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_reads_temperature_memory_uptime_wifi_and_power(tmp_path):
    health = read_health(fake_root(tmp_path), throttled=lambda: "throttled=0x50005\n")

    assert health["cpu_temp_c"] == 61.3
    assert health["mem_free_mb"] == 6718
    assert health["uptime_s"] == 3600
    assert health["wifi_dbm"] == -55
    assert health["under_voltage"] == 1 and health["throttled"] == 1
    assert health["disk_free_mb"] > 0


def test_past_throttling_alone_is_not_a_fault_now(tmp_path):
    health = read_health(tmp_path, throttled=lambda: "throttled=0x50000\n")

    assert health["under_voltage"] == 0 and health["throttled"] == 0


def test_a_machine_without_the_sources_reports_what_it_can(tmp_path):
    def missing():
        raise FileNotFoundError("vcgencmd")

    health = read_health(tmp_path, throttled=missing)

    assert not {"cpu_temp_c", "under_voltage", "mem_free_mb", "uptime_s", "wifi_dbm"} & set(health)


def test_the_readings_travel_with_the_config_pull():
    query = telemetry_query({"cpu_temp_c": 61.3, "under_voltage": 0, "wifi_dbm": -55, "junk": 1})

    assert query == {"cpu_temp_c": 61.3, "under_voltage": 0, "wifi_dbm": -55}
