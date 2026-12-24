// Settings for the amp controller. This is the only file you should need to edit.
#pragma once
#include <stdint.h>

// ---- Filters, on relays IN8 down to IN4, which are D2..D6 ----
// lo_hz and hi_hz are the transmit range each filter may be used for. Anything outside every
// range is refused, because the wrong filter lets harmonics out or loads the amp badly.
// STARTING VALUES ONLY: set hi_hz from the measured cutoff of each filter you build, and keep
// lo_hz above about 0.6 x that cutoff so the second harmonic is well inside the stopband.
// The board has five slots and there are six kits, so one band (here 160 m) is left out.
struct Filter { const char *name; uint32_t lo_hz, hi_hz; };
static const Filter FILTERS[5] = {
  {"80m",  2700000UL,  4000000UL},   // D2
  {"60m",  4000001UL,  5500000UL},   // D3
  {"40m",  5500001UL,  7300000UL},   // D4
  {"20m", 10100000UL, 14350000UL},   // D5
  {"10m", 21000000UL, 29700000UL},   // D6, also covers 15 and 12 m
};

// ---- Timing, milliseconds ----
static const uint16_t RELAY_MS  = 40;      // two relays in a row (relay board, then T/R or filter) must settle
static const uint16_t LINK_MS   = 250;     // no good message from the Pi for this long: stop transmitting
static const uint32_t MAX_TX_MS = 600000;  // longest single transmission, 10 minutes

// ---- Temperature at the heatsink, tenths of a degree C ----
static const int16_t HOT_C10  = 700;       // stop transmitting at 70 C
static const int16_t COOL_C10 = 550;       // allow it again below 55 C
static const int16_t FAN_C10  = 350;       // fan always runs above 35 C

// ---- SWR trip ----
// rev/fwd detector voltage ratio: 0.33 is about 2:1, 0.50 about 3:1, 0.60 about 4:1.
static const uint16_t SWR_TRIP_PCT = 50;
static const uint16_t FWD_MIN = 40;        // ignore SWR when forward reads less than this (0-1023)
static const uint16_t SWR_MS  = 100;       // must stay bad for this long

// ---- Fan ----
static const bool     FAN_ALWAYS = true;      // the Pi shares this air. false lets the fan stop when the amp is cool
static const uint32_t FAN_RUN_ON_MS = 60000;  // keep running this long after transmitting
