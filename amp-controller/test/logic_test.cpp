// Runs the controller's decisions on a PC. See run.sh.
#include <cstdio>
#include <cstdlib>
#include <random>
#include "logic.h"
static int fails = 0;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); if (++fails > 20) exit(1); } } while (0)
struct Rig {
  Controller c; Inputs in{1000, false, 7000000, 250, true, 0, 0}; bool link = true;
  void run(uint32_t ms) { for (uint32_t i = 0; i < ms; i++) { in.ms++; if (link && in.ms % 50 == 0) c.heard(in.ms); c.step(in); } }
  void key(bool on) { in.host_tx = on; c.heard(in.ms); }
};
int main() {
  { Rig r; r.run(200); CHECK(r.c.armed && r.c.out.filter == 3 && !r.c.out.tr);
    r.key(true); r.run(2); CHECK(r.c.out.tr && !r.c.out.bias); r.run(RELAY_MS - 3); CHECK(!r.c.out.bias); r.run(5); CHECK(r.c.out.bias && r.c.state == TX);
    r.key(false); r.run(1); CHECK(!r.c.out.bias && r.c.out.tr); r.run(RELAY_MS + 2); CHECK(!r.c.out.tr); }
  { Rig r; r.in.host_tx = true; r.run(2000); CHECK(!r.c.out.bias && !r.c.out.tr); r.key(false); r.run(60); r.key(true); r.run(100); CHECK(r.c.out.bias); }      // keyed at start-up
  { Rig r; r.run(200); r.key(true); r.run(100); r.link = false; r.run(302); CHECK(!r.c.out.bias && r.c.fault == LINK); r.run(RELAY_MS + 10); CHECK(!r.c.out.tr);
    r.link = true; r.run(1000); CHECK(!r.c.out.bias); r.key(false); r.run(100); r.key(true); r.run(100); CHECK(r.c.out.bias); }                              // link loss
  for (uint32_t f : {0u, 1900000u, 8000000u, 9999999u, 18100000u, 30000000u, 4294967295u}) { Rig r; r.in.freq = f; r.run(200); r.key(true); r.run(500); CHECK(!r.c.out.tr && !r.c.out.bias && r.c.fault == NO_FILTER); }
  { Rig r; r.run(200); r.key(true); r.run(100); r.in.freq = 14200000; bool gap = false; for (int i = 0; i < 200; i++) { r.run(1); if (!r.c.out.tr) gap = true; } CHECK(gap && r.c.out.bias && r.c.out.filter == 4); }
  { Rig r; r.run(200); r.key(true); r.run(100); r.in.c10 = 700; r.run(1); CHECK(r.c.fault == HOT); r.run(1); CHECK(!r.c.out.bias); r.key(false); r.in.c10 = 600; r.run(500); CHECK(r.c.fault == HOT); r.in.c10 = 540; r.run(500); CHECK(r.c.fault == OK); }
  { Rig r; r.run(200); r.key(true); r.run(100); r.in.temp_ok = false; r.run(2); CHECK(!r.c.out.bias && r.c.fault == SENSOR); }
  { Rig r; r.run(200); r.key(true); r.run(100); r.in.fwd = 400; r.in.rev = 190; r.run(1000); CHECK(r.c.out.bias); r.in.rev = 210; r.run(90); CHECK(r.c.out.bias); r.run(15); CHECK(!r.c.out.bias && r.c.fault == SWR); r.run(3000); CHECK(!r.c.out.bias); }
  // Voice and keying dip often. Short gaps in forward power must not hide a bad antenna.
  { Rig r; r.run(200); r.key(true); r.run(100); r.in.rev = 380; for (int i = 0; i < 5; i++) { r.in.fwd = 400; r.run(88); r.in.fwd = 0; r.run(2); } CHECK(!r.c.out.bias && r.c.fault == SWR); }
  { Rig r; r.run(200); r.key(true); r.run(100); r.in.fwd = 400; for (int i = 0; i < 20; i++) { r.in.rev = 380; r.run(60); r.in.rev = 20; r.run(5); } CHECK(r.c.out.bias); }   // short tuning blips are allowed
  { Rig r; r.run(200); r.key(true); r.run(MAX_TX_MS + 100); CHECK(!r.c.out.bias && r.c.fault == TOO_LONG); }
  { Rig r; r.in.ms = 0xFFFFFF00u; r.run(200); r.key(true); r.run(500); CHECK(r.c.out.bias); }                                                                  // clock wrap
  // Random abuse. These must hold whatever the inputs do.
  std::mt19937 g(1); long tx = 0;
  const uint32_t fr[] = {0, 1900000, 3600000, 5000000, 7000000, 7400000, 14100000, 21000000, 28000000};
  for (int run = 0; run < 400; run++) {
    Controller c; Inputs in{(uint32_t)g(), false, 7000000, 250, true, 0, 0};
    bool link = true; uint32_t tr_on = 0, bias_off = in.ms - 1000, heard = in.ms - 100000, filt = in.ms; Outputs p = c.out;
    for (int i = 0; i < 20000; i++) {
      in.ms += 1 + (g() % 4 == 0) + (g() % 500 == 0 ? g() % 60 : 0);
      if (g() % 150 == 0) in.host_tx = !in.host_tx;
      if (g() % 700 == 0) in.freq = fr[g() % 9];
      if (g() % 3000 == 0) link = !link;
      if (g() % 4000 == 0) in.temp_ok = false; else if (g() % 100 == 0) in.temp_ok = true;
      if (g() % 4000 == 0) in.c10 = 720; else if (g() % 300 == 0) in.c10 = 300;
      if (g() % 1000 == 0) { in.fwd = g() % 1024; in.rev = g() % 1024; }
      if (link && g() % 30 == 0) { c.heard(in.ms); heard = in.ms; }
      const Outputs o = c.step(in);
      if (o.tr && !p.tr) { tr_on = in.ms; CHECK(in.ms - filt >= RELAY_MS); }
      if (!o.bias && p.bias) bias_off = in.ms;
      if (o.bias && !p.bias) CHECK(p.tr && in.ms - tr_on >= RELAY_MS);
      if (!o.tr && p.tr) CHECK(!p.bias && in.ms - bias_off >= RELAY_MS);
      if (o.filter != p.filter) { CHECK(!o.tr && !p.tr && !o.bias); filt = in.ms; }
      if (o.bias) { tx++; CHECK(o.tr && o.filter && o.filter == pick_filter(in.freq) && in.host_tx && in.temp_ok && in.c10 < HOT_C10 && in.ms - heard <= LINK_MS && !c.fault); }
      p = o;
    }
  }
  CHECK(tx > 100000);
  printf("%s: 8,000,000 random steps, %ld of them transmitting\n", fails ? "FAILED" : "all passed", tx);
  return fails != 0;
}
