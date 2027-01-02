/* Drives the real Pi-side code with SDR packets described on stdin: "TX FREQ" every packet, "quiet", "stop". */
#define _GNU_SOURCE
#include "../pi/ampctl.h"
int main(void) {
	char b[1032] = {0}, l[64]; int on = 0, tx = 0, reg = 0; unsigned f = 0;
	fcntl(0, F_SETFL, O_NONBLOCK); ampctl_start();
	for (;;) {
		ssize_t n = read(0, l, sizeof l - 1);
		if (n == 0) return 0;
		if (n > 0) { l[n] = 0; if (l[0] == 'q') on = 0; else if (l[0] == 's') { ampctl_stop(); on = 0; } else if (sscanf(l, "%d %u", &tx, &f) == 2) on = 1; }
		if (on) { b[11] = (reg ? 0x02 : 0x00) | tx; b[523] = 0x04 | tx; b[12] = f >> 24; b[13] = f >> 16; b[14] = f >> 8; b[15] = f; reg = !reg; ampctl_packet(b, 0); }
		usleep(2625);
	}
}
