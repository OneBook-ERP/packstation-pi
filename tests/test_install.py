import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
MARKER = "# managed by packstation install.sh"
UI_LINE = f"systemctl --user start packstation-ui.service {MARKER}"
OTHER_LINES = "/usr/bin/lwrespawn /usr/bin/pcmanfm-pi &\n/usr/bin/kanshi &\n"


def run_installer_function(home, function, *arguments):
    script = f'source "{DEPLOY}/install.sh"; {function} "$@"'
    subprocess.run(["bash", "-c", script, "installer", *arguments],
                   env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, check=True)


def autostart_path(home):
    return home / ".config/labwc/autostart"


def legacy_line(home):
    socket = '"$XDG_RUNTIME_DIR/packstation/ui.sock"'
    return (f"QT_QPA_PLATFORM=wayland {home}/packstation/venv/bin/python"
            f" -m packstation.ui --socket {socket} &")


@pytest.fixture
def home(tmp_path):
    autostart_path(tmp_path).parent.mkdir(parents=True)
    return tmp_path


def test_a_fresh_autostart_gets_the_managed_line_and_keeps_the_user_lines(home):
    autostart_path(home).write_text(OTHER_LINES)

    run_installer_function(home, "install_autostart")

    assert autostart_path(home).read_text() == OTHER_LINES + UI_LINE + "\n"


def test_the_legacy_direct_launch_line_is_replaced(home):
    autostart_path(home).write_text(OTHER_LINES + legacy_line(home) + "\n/usr/bin/extra &\n")

    run_installer_function(home, "install_autostart")

    text = autostart_path(home).read_text()
    assert "packstation.ui" not in text
    assert text == OTHER_LINES + "/usr/bin/extra &\n" + UI_LINE + "\n"


def test_running_twice_changes_nothing(home):
    autostart_path(home).write_text(OTHER_LINES)
    run_installer_function(home, "install_autostart")
    first = autostart_path(home).read_text()

    run_installer_function(home, "install_autostart")

    assert autostart_path(home).read_text() == first


def test_a_missing_final_newline_does_not_glue_lines_together(home):
    autostart_path(home).write_text("/usr/bin/kanshi &")

    run_installer_function(home, "install_autostart")

    assert autostart_path(home).read_text() == "/usr/bin/kanshi &\n" + UI_LINE + "\n"


def test_a_user_line_that_only_mentions_packstation_is_never_removed(home):
    mine = "echo packstation.ui is started by systemd  # my own note\n"
    autostart_path(home).write_text(mine)

    run_installer_function(home, "install_autostart")

    assert autostart_path(home).read_text() == mine + UI_LINE + "\n"


def test_an_old_managed_line_is_replaced_in_place_of_duplicating(home):
    old = f"systemctl --user start packstation-ui {MARKER}\n"
    autostart_path(home).write_text(old + OTHER_LINES)

    run_installer_function(home, "install_autostart")

    text = autostart_path(home).read_text()
    assert text.count(MARKER) == 1
    assert text.endswith(UI_LINE + "\n")


def test_the_units_are_installed_with_the_simulation_flags(home):
    run_installer_function(home, "install_unit_files", " --simulate-scale")

    service = (home / ".config/systemd/user/packstation.service").read_text()
    assert "--socket %t/packstation/ui.sock --simulate-scale\n" in service
    operator_app = (home / ".config/systemd/user/packstation-ui.service").read_text()
    assert "Restart=always" in operator_app
    assert "WAYLAND_DISPLAY=wayland-0" in operator_app


ROTATE_LINE = "wlr-randr --output DSI-1 --transform 180 &\n"


def test_a_rotation_line_in_autostart_is_always_kept(home):
    autostart_path(home).write_text(ROTATE_LINE + OTHER_LINES)

    run_installer_function(home, "install_autostart")
    run_installer_function(home, "install_autostart")

    assert autostart_path(home).read_text() == ROTATE_LINE + OTHER_LINES + UI_LINE + "\n"


def config_values(home):
    import json

    return json.loads((home / "packstation/config.json").read_text())


def test_a_new_install_writes_login_required_true_explicitly(home):
    (home / "packstation").mkdir()

    run_installer_function(home, "install_config")

    assert config_values(home)["login_required"] is True
    assert (home / "packstation/config.json").stat().st_mode & 0o777 == 0o600


def test_an_upgrade_never_adds_login_required_to_an_existing_config(home):
    import json

    from packstation.config import StationConfig

    (home / "packstation").mkdir()
    existing = {"station_code": "S1", "erp_url": "http://erp", "api_key": "k", "api_secret": "s",
                "db_path": str(home / "packstation/station.db")}
    (home / "packstation/config.json").write_text(json.dumps(existing))

    run_installer_function(home, "install_config")

    assert config_values(home) == existing
    assert StationConfig.from_file(home / "packstation/config.json").login_required is False
