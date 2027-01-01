#!/bin/bash
# The receive-only ALE scan on the Pi: run_ale.sh install|start|stop|status|uninstall
# install writes four systemd units, starts them and has them start at boot. stop lasts until the next boot.
# ALE_BIN holds ale-scan and ale-engine (build_ale.sh); ALE_PLAN is the scan plan; logs go to ALE_LOG, those of the radio program to /run; RB_DIR is the
# upstream device_driver directory with the built driver and radio program.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
BIN=${ALE_BIN:-$HOME/ale/bin} PLAN=${ALE_PLAN:-$HOME/ale/hfn-amateur} LOG=${ALE_LOG:-$HOME/ale/log}
RB=${RB_DIR:-$HOME/rb/device_driver}
UNITS="rb-driver rb-host rb-ale-engine rb-ale-scan"

put() { sudo tee "/etc/systemd/system/$1.service" >/dev/null; }

service() {  # OUT LOG [FOLDER]: the lines every long-running unit shares
    local dir=${3:-$LOG}
    cat <<U
User=$(id -un)
Group=$(id -gn)
WorkingDirectory=$LOG
StandardOutput=append:$dir/$1
StandardError=append:$dir/$2.log
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
U
}

install_units() {
    for f in "$BIN/ale-scan" "$BIN/ale-engine" "$PLAN" "$RB/driver/radioberry.ko" "$RB/firmware/radioberry"; do
        [ -e "$f" ] || { echo "missing: $f"; exit 1; }
    done
    mkdir -p "$LOG/captures"
    put rb-driver <<U
[Unit]
Description=Radioberry driver and gateware

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/bash $HERE/load_driver.sh $RB/driver $(id -gn)

[Install]
WantedBy=multi-user.target
U
    { cat <<U
[Unit]
Description=Radioberry radio program
Requires=rb-driver.service
After=rb-driver.service

[Service]
ExecStart=$RB/firmware/radioberry
KillSignal=SIGINT
TimeoutStopSec=5
U
    # In memory: its transmit thread writes a line each second, and a slow SD card would empty the transmit buffer (issue 32).
    service rb-host.out rb-host /run; } | put rb-host
    { cat <<U
[Unit]
Description=ALE decoder

[Service]
ExecStart=$BIN/ale-engine --listen 127.0.0.1:7373 --status $LOG/engine.json --captures $LOG/captures
U
    service engine.out rb-ale-engine; } | put rb-ale-engine
    # The Pi has no clock of its own and ale-scan takes the time once, at its start: wait up to 2 minutes for NTP.
    { cat <<U
[Unit]
Description=ALE scan on the Radioberry, receive only
Wants=rb-host.service rb-ale-engine.service
After=rb-host.service rb-ale-engine.service

[Service]
Environment=PATH=$HERE:/usr/bin:/bin
TimeoutStartSec=150
ExecStartPre=/bin/sh -c 'for i in \$\$(seq 120); do [ -e /run/systemd/timesync/synchronized ] && exit 0; sleep 1; done; echo "no network time: word times may be wrong" >&2'
ExecStart=$BIN/ale-scan --source cat-audio --plan $PLAN --data-file $HERE/radioberry.json --cat-port $LOG/audio.sock --audio-device $LOG/audio.sock --cat-helper $HERE/rb_ale_radio.py --engine 127.0.0.1:7373 --control $LOG/control.sock --no-wwv
U
    service words.jsonl rb-ale-scan; } | put rb-ale-scan
    sudo systemctl daemon-reload
    # shellcheck disable=SC2086
    sudo systemctl enable -q $UNITS
}

case ${1:-} in
install) install_units; sudo systemctl start $UNITS ;;
start) sudo systemctl start $UNITS ;;
stop) sudo systemctl stop rb-ale-scan rb-ale-engine rb-host ;;
uninstall)
    sudo systemctl disable -q --now rb-ale-scan rb-ale-engine rb-host rb-driver
    for u in $UNITS; do sudo rm -f "/etc/systemd/system/$u.service"; done
    sudo systemctl daemon-reload ;;
status)
    for u in $UNITS; do echo "$u $(systemctl is-active "$u") $(systemctl is-enabled "$u" 2>/dev/null)"; done
    grep "visits, interval" "$LOG/rb-ale-scan.log" | tail -n 3 || true
    grep -o '"station_backlog_s":[0-9.]*' "$LOG/engine.json" || true
    python3 - "$LOG/words.jsonl" <<'P'
import json
import sys
heard = []
for line in open(sys.argv[1]):
    try:
        w = json.loads(line)
    except ValueError:
        continue
    if heard and heard[-1][-1]["khz"] == w["khz"] and w["unix"] - heard[-1][-1]["unix"] < 10:
        heard[-1].append(w)
    else:
        heard.append([w])
print(f"heard {len(heard)} transmissions; the last 10:")
for h in heard[-10:]:
    print(h[0]["utc"][:19], h[0]["khz"], len(h), "words:", " ".join(w["type"] + ":" + w["chars"] for w in h[:6]))
P
    ;;
*) echo "usage: run_ale.sh install|start|stop|status|uninstall"; exit 2 ;;
esac
