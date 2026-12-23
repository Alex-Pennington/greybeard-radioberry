// Decisions only, no hardware, so the same code can be tested on a PC.
#pragma once
#include "config.h"

enum Fault : uint8_t { OK = 0, LINK = 1, NO_FILTER = 2, SENSOR = 3, HOT = 4, SWR = 5, TOO_LONG = 6 };
enum State : uint8_t { IDLE = 0, RELAY = 1, TX = 2, RELEASE = 3 };

struct Inputs  { uint32_t ms; bool host_tx; uint32_t freq; int16_t c10; bool temp_ok; uint16_t fwd, rev; };
struct Outputs { uint8_t filter; bool tr, bias; uint8_t fan; };   // filter: 0 = none, 1..5

static inline uint8_t pick_filter(uint32_t f) {
  for (uint8_t i = 0; i < 5; i++) if (f >= FILTERS[i].lo_hz && f <= FILTERS[i].hi_hz) return i + 1;
  return 0;
}

class Controller {
 public:
  State state = IDLE;
  Fault fault = OK;
  bool  armed = false;          // needs to see "not transmitting" first, after start-up and every fault
  Outputs out = {0, false, false, 100};

  void heard(uint32_t ms) { last_cmd = ms; have_cmd = true; }

  const Outputs &step(const Inputs &in) {
    const uint32_t t = in.ms;
    const bool link = have_cmd && (uint32_t)(t - last_cmd) <= LINK_MS;
    const bool busy = state != IDLE;
    const uint8_t need = pick_filter(in.freq);

    if (!in.temp_ok) fault = SENSOR;
    else if (in.c10 >= HOT_C10) fault = HOT;
    if (!link) { if (busy && !fault) fault = LINK; armed = false; }
    if (link && in.host_tx && !need && !fault) fault = NO_FILTER;
    if (state == TX) {
      if ((uint32_t)(t - state_ms) >= MAX_TX_MS && !fault) fault = TOO_LONG;
      const bool bad = in.fwd >= FWD_MIN && (uint32_t)in.rev * 100 > (uint32_t)in.fwd * SWR_TRIP_PCT;
      if (!bad) swr_ms = t;
      else if ((uint32_t)(t - swr_ms) >= SWR_MS && !fault) fault = SWR;
    }
    if (fault) armed = false;

    // Clear a fault only when the Pi has stopped asking to transmit and the cause has gone.
    if (link && !in.host_tx && state == IDLE) {
      const bool still = !in.temp_ok || (fault == HOT && in.c10 >= COOL_C10);
      if (!still) { fault = OK; armed = true; }
    }

    const bool want = link && in.host_tx && armed && !fault && need && need == out.filter;

    switch (state) {
      case IDLE:
        out.tr = out.bias = false;
        if (need != out.filter) { out.filter = need; filter_ms = t; }
        else if (want && (uint32_t)(t - filter_ms) >= RELAY_MS) { out.tr = true; go(RELAY, t); }
        break;
      case RELAY:
        if (!want) go(RELEASE, t);
        else if ((uint32_t)(t - state_ms) >= RELAY_MS) { out.bias = true; swr_ms = t; go(TX, t); }
        break;
      case TX:
        if (!want) { out.bias = false; go(RELEASE, t); }
        break;
      case RELEASE:
        out.bias = false;
        if ((uint32_t)(t - state_ms) >= RELAY_MS) { out.tr = false; tx_end = t; ran = true; go(IDLE, t); }
        break;
    }

    if (ran && (uint32_t)(t - tx_end) >= FAN_RUN_ON_MS) ran = false;
    out.fan = (state != IDLE || ran || !in.temp_ok || in.c10 >= FAN_C10) ? 100 : FAN_IDLE_PCT;
    return out;
  }

 private:
  void go(State s, uint32_t t) { state = s; state_ms = t; }
  uint32_t last_cmd = 0, state_ms = 0, filter_ms = 0, swr_ms = 0, tx_end = 0;
  bool have_cmd = false, ran = false;
};
