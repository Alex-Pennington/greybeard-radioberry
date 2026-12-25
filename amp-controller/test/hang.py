"""Hangs the simulated Nano while keyed. Usage: hang.py hang.elf (see run.sh)"""
import subprocess as sp, os, time, re, threading, sys
here=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","build")
sim=sp.Popen([here+"/sim",sys.argv[1]],stdin=sp.PIPE,stdout=sp.PIPE,text=True,bufsize=1)
port=next(s for s in sim.stdout if s.startswith("port ")).split()[1]; ev=[]
threading.Thread(target=lambda:[ev.append((time.monotonic(),s.strip())) for s in sim.stdout],daemon=True).start()
p=os.open(port,os.O_RDWR|os.O_NONBLOCK|os.O_NOCTTY); time.sleep(.5)
def msg(tx,f):
    b=b"C,1,%d,%d"%(tx,f); x=0
    for c in b:x^=c
    os.write(p,b+b"*%02X\n"%x)
for _ in range(4): msg(0,7100000); time.sleep(.05)
for _ in range(6): msg(1,7100000); time.sleep(.05)
n=len(ev); t=time.monotonic(); msg(1,7199999); time.sleep(1.5)
for a,s in ev: print(f"{(a-t)*1000:8.0f} ms  {s}")
last=ev[-1][1]; ok="TR=0 BIAS=0" in last and any("TR=1 BIAS=1" in s for _,s in ev[:n]) and any("TR=1 BIAS=0" in s for _,s in ev[n:])
print("ok: program hang drops bias, then T/R" if ok else "FAIL"); sim.kill(); sys.exit(not ok)
