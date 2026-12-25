#!/bin/bash
# hours_run.py with the recorder "on a second computer": a real ssh to this computer, a folder of its own for the recorder's
# side, the real rx_record.py and the fake SDRplay program. A rehearsal: simulated radio, 20 s for the hour. For CI only: it
# adds a key to ~/.ssh and starts the ssh server.
set -euo pipefail
[ "${CI:-}" = true ] || { echo "for CI only"; exit 2; }
top=$PWD w=$PWD/two-hosts
there=$w/there
mkdir -p "$there/tools/sdrplay/build" "$w/store/sent" "$w/store/refused" "$w/set" ~/.ssh
chmod go-w ~

[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
sudo systemctl start ssh
ssh-keyscan localhost >> ~/.ssh/known_hosts 2> /dev/null
ssh -o BatchMode=yes localhost true

# What the second computer needs, and nothing else.
cp tools/rec_host.py tools/rx_record.py tools/rb_rx.py "$there/tools/"
make -s -C tools/sdrplay fake OUT="$w/fake"
cp "$w/fake/sdrplay_iq_fake" "$there/tools/sdrplay/build/sdrplay_iq"

python3 - "$w/set" <<'PY'
import hashlib, json, sys
sys.path.insert(0, "tools")
from rb_play_selftest import write_wav
for number, mode in ((1, "75S"), (2, "75L")):
    wav = f"{sys.argv[1]}/{mode}.wav"
    write_wav(wav, 21.0)
    open(f"{sys.argv[1]}/{mode}.bin", "wb").write(mode.encode())
    open(f"{sys.argv[1]}/{mode}.json", "w").write(json.dumps(dict(
        schema="hour/1", number=number, mode=mode, file=f"{mode}.wav", payload=f"{mode}.bin", receiver="serial", tool_mode=mode,
        length_s=21.0, bytes=3, sha256=hashlib.sha256(open(wav, "rb").read()).hexdigest())))
PY

# The stand-in for the transfer.
(while sleep 0.5; do for f in "$w"/*/hours-*/rx-*-run.json; do [ -e "$f" ] && touch "$w/store/sent/$(basename "$(dirname "$f")")"; done; done) &
feeder=$!
trap 'kill $feeder 2> /dev/null || true' EXIT

run() {     # run OUT ARGS...
    local out=$1
    shift
    python3 -u "$top/tools/hours_run.py" "$w/set" --rehearse --real-receiver --dummy-load-confirmed --tx-freq 10000000 \
        --out-dir "$w/$out" --transfer-state "$w/store" --transfer-hours 0.05 \
        --recorder-host localhost --recorder-tools "$there/tools" --recorder-dir "$there/rec" "$@"
}
left_there() { find "$there/rec" -mindepth 1 -maxdepth 1 -name 'hours-*' | wc -l; }
no_recorder() {                             # within 30 s no recorder and no receiver program is left
    for _ in $(seq 60); do
        pgrep -f "rx_record.py|sdrplay/build/sdrplay_iq" > /dev/null || return 0
        sleep 0.5
    done
    pgrep -af "rx_record.py|sdrplay_iq"
    return 1
}
sending() {                                 # sending OUT PID: wait until the player of a new hour has started
    for _ in $(seq 600); do
        compgen -G "$w/$1/hours-*/rb_play_*.json" > /dev/null && return 0
        kill -0 "$2" || return 1
        sleep 0.2
    done
    return 1
}
complete() {                                # complete OUT HOURS: that many whole hours, each recording right
    python3 - "$w/$1" "$2" <<'PY'
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, "tools")
import hours_run
whole = [f for f in sorted(Path(sys.argv[1]).glob("hours-*")) if hours_run.whole(f)]
assert len(whole) == int(sys.argv[2]), whole
for folder in Path(sys.argv[1]).glob("hours-*"):
    for report in folder.glob("rx-*-run.json"):
        data = [p for p in folder.glob("rx-*") if p.suffix in (".cs24_32", ".wav")]
        assert len(data) >= 2, folder
        for p in data:
            assert hashlib.sha256(p.read_bytes()).hexdigest() == json.loads(Path(f"{p}.json").read_text())["sha256"], p
        assert json.loads(report.read_text())["gap_count"] == 0
        assert set(json.loads((folder / "clock.json").read_text())) == {"before", "after"}
PY
}

echo "=== two modes"
run normal
complete normal 2
[ "$(left_there)" = 0 ]
no_recorder

echo "=== ssh stands still for 10 s in an hour: it goes on"
run pause --modes 75S > "$w/pause.log" 2>&1 & pid=$!
sending pause $pid
sleep 3
pkill -STOP -x ssh
sleep 10
pkill -CONT -x ssh
wait $pid || { cat "$w/pause.log"; exit 1; }
complete pause 1
[ "$(left_there)" = 0 ]

echo "=== the connection is lost in an hour, and stays lost"
run lost --modes 75S > "$w/lost.log" 2>&1 & pid=$!
sending lost $pid
sleep 3
sudo systemctl stop ssh ssh.socket 2> /dev/null || sudo systemctl stop ssh
pkill -TERM -x ssh
code=0; wait $pid || code=$?
cat "$w/lost.log"
[ $code = 3 ]
grep -q "the recorder ended with exit code" "$w/lost.log"
grep -q "is not fetched whole\|the recorder host:" "$w/lost.log"
no_recorder
[ "$(left_there)" = 1 ]
sudo systemctl start ssh
run lost --modes 75S
complete lost 1
[ "$(find "$w/lost" -name 'rx-*-run.json' | wc -l)" = 2 ]
[ "$(left_there)" = 0 ]

echo "=== the runner is killed in an hour"
run killed --modes 75S > "$w/killed.log" 2>&1 & pid=$!
sending killed $pid
sleep 3
pkill -KILL -f "hours_run.py .*--out-dir $w/killed"
wait $pid || true
no_recorder
[ "$(left_there)" = 1 ]
sleep 30                                    # the player ends the hour by itself
run killed --modes 75S
complete killed 1
[ "$(left_there)" = 0 ]

echo "=== another program has the receiver"
cp /bin/sleep "$w/sdrplay_iq"
"$w/sdrplay_iq" 600 & other=$!
code=0; run busy --modes 75S > "$w/busy.log" 2>&1 || code=$?
cat "$w/busy.log"
[ $code = 3 ]
grep -q "in use: sdrplay_iq (process $other)" "$w/busy.log"
kill -0 $other                              # it was not stopped
kill $other
