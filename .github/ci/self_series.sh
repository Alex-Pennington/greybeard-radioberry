#!/bin/bash
# self_series.py and series_keeper.py with what the unit tests only stand in for: systemd's timers and unit, sudo, the tap on the
# real loopback, the real player, and ssh to this same machine as "the Pi" and as "the store". A rehearsal: the radio is
# simulated and the timers run /usr/bin/true. 21 s stand for the hour. For CI only: it adds a key to ~/.ssh and a unit to systemd.
set -euo pipefail
[ "${CI:-}" = true ] || { echo "for CI only"; exit 2; }
top=$PWD w=$PWD/self-series
mkdir -p "$w/set" ~/.ssh
chmod go-w ~
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
sudo systemctl start ssh
ssh-keyscan localhost >> ~/.ssh/known_hosts 2> /dev/null

python3 - "$w/set" <<'PY'
import hashlib, json, sys
sys.path.insert(0, "tools")
from rb_play_selftest import write_wav
for number, mode in ((1, "75S"), (2, "75L")):
    wav = f"{sys.argv[1]}/{mode}.wav"
    write_wav(wav, 21.0)
    open(f"{sys.argv[1]}/{mode}.json", "w").write(json.dumps(dict(
        schema="hour/1", number=number, mode=mode, file=f"{mode}.wav", length_s=21.0,
        sha256=hashlib.sha256(open(wav, "rb").read()).hexdigest())))
PY

# shellcheck disable=SC2046  # the words of args are meant to be split
args() { echo "$w/set --rehearse --dummy-load-confirmed --tx-freq 10000000 --rx-gain 0 --out-dir $w/$1"; }
timers() { systemctl list-units --type=timer --state=active --no-legend --plain 'self-*'; }
wait_for() {                                # wait_for SECONDS COMMAND...
    local n=$1; shift
    for _ in $(seq $((2 * n))); do "$@" > /dev/null && return 0; sleep 0.5; done
    echo "it did not happen: $*"; cat "$w"/*/self_record.log; return 1
}
keyed() { timers | grep -q -- '-key.timer'; }
no_timer() { [ -z "$(timers)" ]; }
no_runner() { ! pgrep -f 'tools/(self_record|rb_play).py' > /dev/null; }
fired() { sudo journalctl --no-pager -o cat -u "${1%.timer}.service" | tee /dev/stderr | grep -q "Started\|Deactivated"; }
doing() { grep -q "\"doing\": \"$2\"" "$w/$1/now.json"; }
last() { python3 - "$w/$1" "$2" <<'PY'      # last DIR EXPRESSION: true of the newest hour's run.json (r) and player's log (p)?
import json, sys
from pathlib import Path
f = [x for x in sorted(Path(sys.argv[1]).glob("self-*")) if x.is_dir() and not x.name.endswith("tone-shot")][-1]
r, p = json.loads((f / "run.json").read_text()), [json.loads(x.read_text()) for x in f.glob("rb_play_*.json")][0]
print(f.name, {k: v for k, v in r.items() if k != "steps"}, p["cutoff"], p["result"])
assert eval(f"({sys.argv[2]})"), sys.argv[2]
PY
}

echo "=== as a unit: one hour, stopped while it waits for the receipt"
sed -e "s|^User=.*|User=$USER|" -e "s|/opt/greybeard-radioberry|$top|" tools/self-series.service | sudo tee /etc/systemd/system/self-series.service
sudo systemctl daemon-reload
echo "SELF_SERIES_ARGS=$(args unit)" | sudo tee /run/self-series.env
sudo systemctl start self-series
wait_for 180 doing unit "waiting for the receipt" || { journalctl --no-pager -u self-series; exit 1; }
last unit 'r["exit_code"] == 0 and r["timer"] == "cancelled"'
sudo systemctl stop self-series
no_timer

echo "=== the keeper over ssh; first the store does not answer"
keeper() { python3 -u tools/series_keeper.py --pi "$USER@localhost" --pi-dir "$w/unit" --store "$1" --store-dir "$w/store" \
    --store-tools "$top/tools" --once; }
if keeper "$USER@127.0.0.9"; then exit 1; fi           # its host key is not known, so ssh refuses
[ -z "$(ls "$w/unit/receipt")" ]
keeper "$USER@localhost"
# The simulated radio sends the same signal with and without the key, so the keeper cannot find its beginning and end, and says so.
# What counts here is the way over ssh. The receipt is then set to "clean" by hand.
python3 - "$w/unit" <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0, "tools")
import rb_play
receipt, = Path(sys.argv[1]).glob("receipt/*.json")
r = json.loads(receipt.read_text())
print(r)
assert r["sha256"] == json.loads((Path(sys.argv[1]) / receipt.stem / "tap.bin.json").read_text())["sha256"]
assert r["figures"]["missing_packets"] == r["figures"]["dropped_packets"] == r["figures"]["gaps"] == 0
assert "s on the air for a file of" in r["verdict"]
rb_play.write_json(str(receipt), {**r, "verdict": "clean"})
PY

echo "=== the unit goes on with the second hour, and systemctl stop ends it while it is keyed"
sudo systemctl start self-series
wait_for 180 keyed
sleep 5
sudo systemctl stop self-series
no_runner
# The player unkeyed by itself, its cutoff was there until the end, and self_record.py did its checks: nothing was killed.
last unit 'r["file"] == "75L.wav" and r["exit_code"] == 1 and r["player_exit"] == 1 and r["cutoff"] == "not needed" and r["level_back"]
           and r["timer"] == "armed" and p["result"] == "interrupted by SIGTERM"'
timer=$(timers | cut -d' ' -f1)
if python3 tools/self_series.py $(args unit); then exit 1; else [ $? = 2 ]; fi          # refused: the timer is armed
wait_for 90 no_timer
fired "$timer"

echo "=== the series program is killed: self_record.py ends the hour and takes the timer away"
python3 -u tools/self_series.py $(args killed) --modes 75S & pid=$!
wait_for 180 keyed
kill -KILL $pid
wait $pid || true
keyed
wait_for 60 no_runner
last killed 'r["exit_code"] == 0 and r["timer"] == "cancelled" and p["result"] == "ok"'
no_timer

echo "=== the series program is killed, then the hour is stopped with the command of the manual"
python3 -u tools/self_series.py $(args now) --modes 75L & pid=$!
wait_for 180 keyed
kill -KILL $pid
wait $pid || true
sleep 5
pkill -TERM -f '[s]elf_record.py'
wait_for 30 no_runner
last now 'r["exit_code"] == 1 and r["level_back"] and r["timer"] == "armed" and p["result"] == "interrupted by SIGTERM" and p["cutoff"] == "not needed"'
timer=$(timers | cut -d' ' -f1)
wait_for 90 no_timer
fired "$timer"

echo "=== the series program and self_record.py are killed: the timer acts without them"
python3 -u tools/self_series.py $(args both) --modes 75S & pid=$!
wait_for 180 keyed
timer=$(timers | cut -d' ' -f1)
kill -KILL $pid
pkill -KILL -f 'tools/self_record.py'
wait $pid || true
keyed
wait_for 90 no_timer
fired "$timer"
last both '"ended" not in r'
