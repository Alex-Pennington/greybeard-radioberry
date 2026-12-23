/* Runs the compiled Arduino program on a simulated ATmega328P in real time, on a pseudo serial port.
 * Prints "ms PINS" whenever an output changes. Control on stdin: "adc CH MV", "fan", "quit". */
#define _GNU_SOURCE
#include <fcntl.h>
#include <pty.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <termios.h>
#include <simavr/sim_avr.h>
#include <simavr/sim_elf.h>
#include <simavr/avr_adc.h>
#include <simavr/avr_uart.h>
static int m, room = 1; static avr_t *avr;
static void tx(struct avr_irq_t *i, uint32_t v, void *p) { (void)i; (void)p; unsigned char c = v; if (write(m, &c, 1) < 0) {} }
static void xon(struct avr_irq_t *i, uint32_t v, void *p) { (void)i; (void)p; (void)v; room = 1; }
static void xoff(struct avr_irq_t *i, uint32_t v, void *p) { (void)i; (void)p; (void)v; room = 0; }
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }
#define ADC(ch, mv) avr_raise_irq(avr_io_getirq(avr, AVR_IOCTL_ADC_GETIRQ, ADC_IRQ_ADC0 + (ch)), mv)
#define U(n) avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), n)
int main(int c, char **v) {
	(void)c; elf_firmware_t f; memset(&f, 0, sizeof f); int s; char name[64]; struct termios t;
	if (elf_read_firmware(v[1], &f)) return 1;
	avr = avr_make_mcu_by_name("atmega328p"); avr_init(avr); avr_load_firmware(avr, &f); avr->frequency = 16000000; avr->avcc = avr->vcc = avr->aref = 5000;
	openpty(&m, &s, name, NULL, NULL); tcgetattr(s, &t); cfmakeraw(&t); tcsetattr(s, TCSANOW, &t); fcntl(m, F_SETFL, O_NONBLOCK); fcntl(0, F_SETFL, O_NONBLOCK);
	uint32_t fl = 0; avr_ioctl(avr, AVR_IOCTL_UART_GET_FLAGS('0'), &fl); fl &= ~(AVR_UART_FLAG_STDIO | AVR_UART_FLAG_POLL_SLEEP); avr_ioctl(avr, AVR_IOCTL_UART_SET_FLAGS('0'), &fl);
	avr_irq_register_notify(U(UART_IRQ_OUTPUT), tx, NULL); avr_irq_register_notify(U(UART_IRQ_OUT_XON), xon, NULL); avr_irq_register_notify(U(UART_IRQ_OUT_XOFF), xoff, NULL);
	ADC(0, 0); ADC(1, 0); ADC(2, 2500);
	printf("port %s\n", name); fflush(stdout);
	double start = now(); int last = -1; char in[256]; size_t n = 0;
	unsigned char q[4096]; unsigned qh = 0, qt = 0; avr_cycle_count_t next = 0;
	for (;;) {
		avr_cycle_count_t goal = (avr_cycle_count_t)((now() - start) * 16000);
		while (avr->cycle < goal) {
			int st = avr_run(avr); if (st == cpu_Done || st == cpu_Crashed) { printf("crashed\n"); return 2; }
			int pins = (avr->data[0x2B] & 0xFC) | (avr->data[0x25] & 1);      /* PORTD 2..7, PB0 */
			if (pins != last) { last = pins; printf("%.1f F=%d TR=%d BIAS=%d\n", avr->cycle / 16000.0, (pins >> 2) & 31, pins >> 7, pins & 1); fflush(stdout); }
			if (qh != qt && room && avr->cycle >= next) { avr_raise_irq(U(UART_IRQ_INPUT), q[qh++ & 4095]); next = avr->cycle + 1389; }
		}
		unsigned char b[256]; ssize_t g = read(m, b, sizeof b); for (ssize_t i = 0; i < g; i++) q[qt++ & 4095] = b[i];
		char k; while (read(0, &k, 1) == 1) { if (k != '\n') { if (n < 255) in[n++] = k; continue; } in[n] = 0; n = 0; int ch, mv;
			if (sscanf(in, "adc %d %d", &ch, &mv) == 2) ADC(ch, mv);
			else if (!strcmp(in, "fan")) { printf("fan top=%d ocr=%d com=%d\n", avr->data[0x86] | avr->data[0x87] << 8, avr->data[0x88] | avr->data[0x89] << 8, avr->data[0x80] >> 6); fflush(stdout); }
			else if (!strcmp(in, "quit")) return 0; }
		usleep(200);
	}
}
