#!/bin/bash
# Runs all tests as this user and lists every skipped one at the end. The exit code is that of the tests.
set -o pipefail
python3 - <<'P'
import os, platform, subprocess
import numpy
print(platform.machine(), "Python", platform.python_version(), "NumPy", numpy.__version__, "user id", os.getuid(),
      "vfork", getattr(subprocess, "_USE_VFORK", "name gone"))
P
echo "rtprio limit $(ulimit -r), memlock limit $(ulimit -l), /tmp on $(stat -f -c %T /tmp)"
if chrt -f 20 true; then echo "real-time priority: allowed"; else echo "real-time priority: NOT ALLOWED here"; fi
log=$(mktemp)
python3 -m unittest discover -v -s tools "$@" 2>&1 | tee "$log"
code=$?
echo "==== skipped tests:"
grep -B1 -E "skipped ['\"]" "$log" || echo none        # with the line before it: a test with a description has its name there
exit $code
