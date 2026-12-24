// Amp and filter controller for the Radioberry station. Arduino Nano, 5 V, 16 MHz.
// It is soldered to a bought 8-relay board (12 V relays) whose inputs turn a relay ON when pulled LOW.
//
//   D2..D6  IN8..IN4  filter relays 1..5
//   D7      IN3       T/R switch key
//   D8      IN2       amp bias, /TX
//   D9      IN1       stops the fan. The fan is on the normally closed contact, so it runs by default.
//   D13     on-board light: steady = transmitting, blinks = fault number
//   A0, A1  SWR bridge forward, reverse
//   A2      heatsink thermistor, 10k NTC (B 3950) to ground, 10k to 5 V
//
// Pi to Arduino, every 50 ms:  C,<seq>,<0|1 transmit>,<transmit Hz>*<checksum>
// Arduino to Pi, one reply:    S,<seq>,<state>,<fault>,<filter>,<C x10>,<fwd>,<rev>*<checksum>
// The checksum is the XOR of every character before the *, as two hex digits.
#include <avr/interrupt.h>
#include <avr/wdt.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include "logic.h"

const uint8_t FILTER_PIN[5] = {2, 3, 4, 5, 6};
const uint8_t TR_PIN = 7, BIAS_PIN = 8, FAN_PIN = 9, LIGHT_PIN = 13;
const uint8_t ON = LOW, OFF = HIGH;       // relay board inputs

Controller ctl;
bool host_tx = false;
uint32_t host_freq = 0;
char line[48];
uint8_t len = 0;
bool overflow = false;

// If the main loop ever stalls, drop the amp and stay off until the Pi reopens the port.
// An interrupt rather than a watchdog reset, because older Nano bootloaders hang after one.
ISR(WDT_vect) {
  PORTB |= _BV(PB0);                        // bias off first
  for (volatile uint32_t i = 0; i < 30000; i++) {}  // roughly 60 ms
  PORTD |= _BV(PD7);                        // then the T/R switch
  for (;;) {}
}

void watchdog_on() {
  cli();
  wdt_reset();
  MCUSR &= ~_BV(WDRF);
  WDTCSR = _BV(WDCE) | _BV(WDE);
  WDTCSR = _BV(WDIE) | _BV(WDP2) | _BV(WDP0);   // interrupt only, 0.5 s
  sei();
}

void setup() {
  // HIGH before OUTPUT, so no relay ever clicks at power-up.
  for (uint8_t p = 2; p <= 9; p++) { digitalWrite(p, OFF); pinMode(p, OUTPUT); }
  pinMode(LIGHT_PIN, OUTPUT);
  Serial.begin(115200);
  watchdog_on();
}

bool temperature(int16_t &c10) {
  const int a = analogRead(A2);
  if (a < 20 || a > 1000) { c10 = 0; return false; }   // shorted, or unplugged
  const float r = (float)a / (1023 - a);               // relative to 10k
  c10 = (int16_t)((1.0f / (1.0f / 298.15f + log(r) / 3950.0f) - 273.15f) * 10);
  return true;
}

uint8_t checksum(const char *s) { uint8_t x = 0; while (*s) x ^= (uint8_t)*s++; return x; }

int8_t hex(char c) { return c >= '0' && c <= '9' ? c - '0' : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1; }

// True if the line is a good command. Anything odd at all is ignored.
bool parse(char *s, uint16_t &seq) {
  char *star = strchr(s, '*');
  if (!star || strlen(star) != 3) return false;
  const int8_t h = hex(star[1]), l = hex(star[2]);
  if (h < 0 || l < 0) return false;
  *star = 0;
  if (checksum(s) != (uint8_t)(h << 4 | l)) return false;
  if (s[0] != 'C' || s[1] != ',') return false;
  char *p = s + 2, *e;
  const unsigned long q = strtoul(p, &e, 10);
  if (e == p || *e != ',' || q > 65535UL) return false;
  p = e + 1;
  if ((p[0] != '0' && p[0] != '1') || p[1] != ',') return false;
  const bool tx = p[0] == '1';
  p += 2;
  const unsigned long f = strtoul(p, &e, 10);
  if (e == p || *e) return false;
  seq = q; host_tx = tx; host_freq = f;
  return true;
}

void reply(uint16_t seq, const Inputs &in) {
  char b[56];
  snprintf(b, sizeof b, "S,%u,%u,%u,%u,%d,%u,%u", seq, ctl.state, ctl.fault, ctl.out.filter, in.c10, in.fwd, in.rev);
  char c[5];
  snprintf(c, sizeof c, "*%02X\n", checksum(b));
  Serial.print(b);
  Serial.print(c);
}

void light(uint32_t ms) {
  bool on = ctl.state == TX;
  if (ctl.fault) { const uint32_t p = ms % 3000; on = p / 300 < ctl.fault && p % 300 < 150; }
  digitalWrite(LIGHT_PIN, on);
}

void loop() {
  wdt_reset();
  bool answer = false;
  uint16_t seq = 0;
  while (Serial.available()) {
    const char c = Serial.read();
    if (c == '\n') {
      line[len] = 0;
      if (!overflow && parse(line, seq)) { ctl.heard(millis()); answer = true; }
      len = 0; overflow = false;
    } else if (len < sizeof line - 1) line[len++] = c;
    else overflow = true;
  }
  Inputs in;
  in.host_tx = host_tx;
  in.freq = host_freq;
  in.fwd = analogRead(A0);
  in.rev = analogRead(A1);
  in.temp_ok = temperature(in.c10);
  in.ms = millis();
  const Outputs &o = ctl.step(in);
  digitalWrite(BIAS_PIN, o.bias ? ON : OFF);
  digitalWrite(TR_PIN, o.tr ? ON : OFF);
  for (uint8_t i = 0; i < 5; i++) if (o.filter != i + 1) digitalWrite(FILTER_PIN[i], OFF);  // old one off first
  if (o.filter) digitalWrite(FILTER_PIN[o.filter - 1], ON);
  digitalWrite(FAN_PIN, o.fan ? OFF : ON);
  light(in.ms);
  if (answer) reply(seq, in);
}
