"""Real Arduino program (simulated Nano) + real Pi-side code. Usage: end_to_end.py fw.elf"""
import json, math, os, re, subprocess as sp, sys, threading, time
here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build"); ev = []; fails = 0
sim = sp.Popen([here + "/sim", sys.argv[1]], stdin=sp.PIPE, stdout=sp.PIPE, text=True, bufsize=1)
port = next(s for s in sim.stdout if s.startswith("port ")).split()[1]; pins = {"F": 0, "TR": 0, "BIAS": 0}; fan = []
def reader():
    for s in sim.stdout:
        m = re.match(r"([\d.]+) F=(\d+) TR=(\d) BIAS=(\d)", s)
        if m:
            pins.update(F=int(m[2]), TR=int(m[3]), BIAS=int(m[4])); ev.append((time.monotonic(), float(m[1]), dict(pins)))
        elif s.startswith("fan"): fan.append(s.strip())
        elif "crash" in s: print("SIM", s)
threading.Thread(target=reader, daemon=True).start()
st = f"/dev/shm/amp_test_{os.getpid()}"; env = dict(os.environ, RB_AMP_PORT=port, RB_AMP_STATUS=st)
def start(): return sp.Popen([here + "/link"], stdin=sp.PIPE, stderr=sp.DEVNULL, text=True, bufsize=1, env=env)
link = start()
def sdr(s): link.stdin.write(s + "\n"); return time.monotonic()
def adc(c, mv): sim.stdin.write(f"adc {c} {mv}\n")
def status(): return json.load(open(st))
def check(name, ok, extra=""):
    global fails; fails += not ok; print(("ok    " if ok else "FAIL  ") + name, extra)
def when(t0, key, val, lim=2):
    while time.monotonic() < t0 + lim:
        for t, _, p in list(ev):
            if t >= t0 and p[key] == val: return round((t - t0) * 1000)
        time.sleep(.005)
    return None
OFF = {"F": 0, "TR": 0, "BIAS": 0}
check("everything off at power-up", pins == OFF, pins)
sdr("0 7100000"); time.sleep(3)
check("40 m filter picked, idle", pins == {"F": 4, "TR": 0, "BIAS": 0}, status())
t = sdr("1 7100000"); a, b = when(t, "TR", 1), when(t, "BIAS", 1); check("keys: relay, then bias", a is not None and b is not None and b - a >= 18, f"relay {a} ms, bias {b} ms after the SDR program keys")
time.sleep(.3); t = sdr("0 7100000"); a, b = when(t, "BIAS", 0), when(t, "TR", 0); check("unkeys: bias, then relay", a is not None and b is not None and b - a >= 18, f"{a} ms, {b} ms")
time.sleep(.2); sdr("1 7100000"); time.sleep(.3); t = sdr("quiet"); a = when(t, "BIAS", 0); check("SDR program dies while keyed", a is not None and a < 700, f"amp off after {a} ms")
sdr("0 7100000"); time.sleep(.2); sdr("1 7100000"); time.sleep(.3); check("keys again after that", pins["BIAS"] == 1)
t = time.monotonic(); link.kill(); a = when(t, "BIAS", 0); check("Pi program crashes while keyed", a is not None and a < 400, f"amp off after {a} ms")
link = start(); sdr("1 7100000"); time.sleep(3.2); check("restarted while still keyed: stays off", pins["BIAS"] == 0)
sdr("0 7100000"); time.sleep(.3); sdr("1 14100000"); time.sleep(.3); check("20 m filter on 20 m", pins["F"] == 8 and pins["BIAS"] == 1, pins)
i = len(ev); sdr("1 3600000"); time.sleep(.4); seq = [p for _, _, p in ev[i:]]
check("band change while keyed never switches a filter under power", pins["F"] == 1 and pins["BIAS"] == 1 and any(p["F"] == 1 and not p["TR"] for p in seq) and all(p["F"] in (8,) or not p["BIAS"] or p["TR"] for p in seq), [tuple(p.values()) for p in seq])
sdr("0 18100000"); time.sleep(.2); sdr("1 18100000"); time.sleep(.3); check("no filter for 17 m: refused", pins == OFF and status()["fault"].startswith("no filter"), status())
r = lambda c: 10000 * math.exp(3950 * (1 / (c + 273.15) - 1 / 298.15))
mv = lambda c: round(5000 * r(c) / (r(c) + 10000))
check("thermistor at 25 C", abs(status()["temp_c"] - 25) < 1, status()["temp_c"])
def faulted(name, ch, bad, back, word):
    sdr("0 7100000"); time.sleep(.3); sdr("1 7100000"); time.sleep(.3); on = pins["BIAS"]; t = time.monotonic(); adc(ch, bad); a = when(t, "BIAS", 0); time.sleep(.2); s = status(); adc(ch, back)
    check(name, on == 1 and a is not None and s["fault"] == word, f"off in {a} ms, {s}")
faulted("heatsink reaches 72 C", 2, mv(72), mv(25), "too hot")
faulted("thermistor unplugged", 2, 5000, mv(25), "temperature sensor")
faulted("thermistor shorted", 2, 0, mv(25), "temperature sensor")
adc(0, 2000); faulted("high SWR", 1, 1200, 0, "high SWR")
sdr("0 7100000"); time.sleep(.3); link.kill(); time.sleep(.2)
p = os.open(port, os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
for bad in (b"C,1,1,7100000*00\n", b"C,1,1,7100000\n", b"garbage" * 20 + b"\n", b"\x00\xff\xfe\n", b"C,1,2,7100000*FF\n", b"*\n", b"C,1,1,*5F\n"): os.write(p, bad); time.sleep(.05)
time.sleep(.3); check("corrupt messages ignored", pins["BIAS"] == 0 and pins["TR"] == 0); os.close(p)
sim.stdin.write("fan\n"); time.sleep(.1); check("fan PWM timer set for 25 kHz", bool(fan) and "top=639" in fan[-1], fan)
sim.stdin.write("quit\n"); os.path.exists(st) and os.unlink(st)
print("\n" + ("ALL PASSED" if not fails else f"{fails} FAILED")); sys.exit(bool(fails))
