#!/bin/bash
# Start, stop or show the receive-only ALE scan on the Pi: run_ale.sh start|stop|status
# The driver must be loaded. The units are transient: a reboot clears them.
# ALE_BIN holds ale-scan and ale-engine; ALE_PLAN is the scan plan; logs go to ALE_LOG.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
BIN=${ALE_BIN:-$HOME/ale/kz} PLAN=${ALE_PLAN:-$HOME/ale/hfn-amateur} LOG=${ALE_LOG:-$HOME/ale/log}
HOST=${RB_HOST:-$HOME/rb/device_driver/firmware/radioberry}
unit() {  # NAME OUT command...
    local n=$1 out=$2; shift 2
    sudo systemd-run -q --unit="$n" --uid="$(id -un)" --gid="$(id -gn)" -p Restart=always -p RestartSec=5 \
        -p WorkingDirectory="$LOG" -p StandardOutput="append:$LOG/$out" -p StandardError="append:$LOG/$n.log" \
        -E "PATH=$HERE:/usr/bin:/bin" "$@"
}
case ${1:-} in
start)
    mkdir -p "$LOG/captures"
    [ -e /dev/radioberry ] || { echo "load the driver first"; exit 1; }
    pkill -INT -x radioberry && sleep 2
    unit rb-host rb-host.out "$HOST"
    sleep 3
    # One engine decodes a channel on one core, a little slower than real time on a Pi 4. The second takes new
    # visits as soon as the first is behind.
    unit rb-ale-engine engine.out "$BIN/ale-engine" --listen 127.0.0.1:7373 --status "$LOG/engine.json" --captures "$LOG/captures"
    unit rb-ale-engine2 engine2.out "$BIN/ale-engine" --listen 127.0.0.1:7374 --tag second --status "$LOG/engine2.json" --captures "$LOG/captures"
    sleep 1
    unit rb-ale-scan words.jsonl "$BIN/ale-scan" --source cat-audio --plan "$PLAN" --data-file "$HERE/radioberry.json" \
        --cat-port "$LOG/audio.sock" --audio-device "$LOG/audio.sock" --cat-helper "$HERE/rb_ale_radio.py" \
        --engine 127.0.0.1:7373 --overflow-engine 127.0.0.1:7374 --route-hand-off 1 --route-hand-off-sustain 0 \
        --route-return 0.5 --route-return-sustain 0 --route-hard 2 --control "$LOG/control.sock" --no-wwv -v ;;
stop) sudo systemctl stop rb-ale-scan rb-ale-engine rb-ale-engine2 rb-host ;;
status)
    systemctl is-active rb-host rb-ale-engine rb-ale-engine2 rb-ale-scan
    echo "words: $(cat "$LOG/words.jsonl" 2>/dev/null | wc -l)"; tail -n 5 "$LOG/words.jsonl"; grep "visits, interval" "$LOG/rb-ale-scan.log" | tail -n 3
    grep -ho '"station_backlog_s":[0-9.]*' "$LOG/engine.json" ;;
*) echo "usage: run_ale.sh start|stop|status"; exit 2 ;;
esac
