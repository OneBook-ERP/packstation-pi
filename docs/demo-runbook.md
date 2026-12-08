# Weigh-and-pack station demo runbook

## Install on the Pi (no sudo)

From the Mac, copy the repository and run the installer on the Pi:

    ssh pi@<pi-address> 'mkdir -p packstation/source'
    rsync -a --delete pyproject.toml README.md src deploy pi@<pi-address>:packstation/source/
    ssh pi@<pi-address> 'cd ~/packstation/source && bash deploy/install.sh --simulate'

The installer creates `~/packstation/venv`, installs the package, writes `~/packstation/config.json`
(only when missing, mode 600), installs the user unit `packstation.service`, enables it and appends
one line to `~/.config/labwc/autostart` that starts the operator app at login (once only).
Leave out `--simulate` for real hardware and set `scale_port` and `printer_path` in the config.

The default config points `erp_url` at `http://127.0.0.1:1` on purpose, so the station works
offline. Set the real `erp_url`, `api_key` and `api_secret` in `~/packstation/config.json`, then
`systemctl --user restart packstation.service`.

## Run the demo

    cd ~/packstation
    venv/bin/python -m packstation.seed --config config.json --item "Basmati 4.5 kg" \
        --target 4500 --tolerance 100 --packs 10
    systemctl --user start packstation.service
    systemctl --user status packstation.service

The operator app starts at the next desktop login. To start it now from an SSH shell:

    WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/1000 QT_QPA_PLATFORM=wayland \
        venv/bin/python -m packstation.ui --socket /run/user/1000/packstation/ui.sock &

Drive the simulated scale from SSH (the scale is unavailable until the first command):

    python3 ~/packstation/sim_weight.py 4500     # set a weight in grams, a pack counts after the hold
    python3 ~/packstation/sim_weight.py 0        # lift the pack
    python3 ~/packstation/sim_weight.py --sweep  # ramp 0 -> 4500 -> 0 g

Count ten packs: set 4500, wait 2 s, set 0, repeat; then press "Close carton and print label"
on the screen. Screenshot: `grim /tmp/shot.png`.

Timing measured on the Pi 4 (`deploy/measure_latency.py`, 10 packs, simulate mode): the weight is
seen at the next 100 ms tick (0.10 s), the 1.0 s hold then runs, and the pack is counted
1.11 s after the weight was set (max 1.13 s). The database commits cost 4-11 ms. A weight
held for less than about 1.2 s does not count as a pack, so wait 2 s for margin. The helper
needs a service started with `--simulate` and a socket path, for example:

    venv/bin/python ~/packstation/source/deploy/measure_latency.py \
        --socket /run/user/1000/packstation/ui.sock

(this counts real packs into the live carton; point it at a throwaway service for a clean test).

## Boot behaviour

The Pi logs in to the desktop automatically, so the user service and the app start with the
session. To start the service at boot without any login, a human must run once:

    sudo loginctl enable-linger pi

## Check against the dev ERPNext site

1. On `waorder.localhost` create one Pack Station and an API user; bind the bench to the Mac's
   LAN address so the Pi can reach it.
2. Put `erp_url`, `api_key` and `api_secret` into `~/packstation/config.json` and restart the service.
3. Run ten simulated packs, close the carton: one Carton with ten Carton Pack rows appears and
   `lookup_carton` returns it as a guest.
4. Cut the Pi's network, close another carton (the label still prints, the screen shows
   "waiting to sync"), restore the network: exactly one new Carton arrives, no duplicate.

## Logs and troubleshooting

    journalctl --user -u packstation.service -f
    systemctl --user restart packstation.service

Cartons live in `~/packstation/station.db`; nothing is lost if the service restarts mid-carton.
