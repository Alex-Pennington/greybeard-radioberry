/* Link from the Radioberry program on the Pi to the Arduino amp controller, over USB serial.
 *
 * Does nothing unless RB_AMP_PORT names the Arduino's port, for example
 *   RB_AMP_PORT=/dev/serial/by-path/... ./radioberry
 * It repeats the transmit state and transmit frequency every 50 ms, and at once when they change.
 * If the SDR program goes quiet for 0.5 s, it tells the Arduino to stop transmitting.
 * The latest status is in RB_AMP_STATUS (default /dev/shm/rb_amp_status).
 */
#ifndef AMPCTL_H
#define AMPCTL_H

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/select.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#define AMP_PERIOD_MS 50
#define AMP_QUIET_MS  500
#define AMP_REPLY_MS  1000

static pthread_mutex_t amp_lock = PTHREAD_MUTEX_INITIALIZER;
static int      amp_wake[2] = {-1, -1};
static int      amp_tx = 0;
static uint32_t amp_freq = 0;
static int64_t  amp_heard = 0;
static const char *amp_port, *amp_status;

static int64_t amp_ms(void) {
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static uint32_t amp_word(const unsigned char *p) {
	return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

/* Call for every data packet from the SDR program. Never waits on the serial port. */
static void ampctl_packet(const char *buffer, int cwx) {
	const unsigned char *b = (const unsigned char *)buffer;
	if (!amp_port) return;
	pthread_mutex_lock(&amp_lock);
	const int tx = (b[11] & 1) || cwx;
	uint32_t f = amp_freq;
	if ((b[11]  & 0xFE) == 0x02) f = amp_word(b + 12);    /* register 1: transmit frequency */
	if ((b[523] & 0xFE) == 0x02) f = amp_word(b + 524);
	const int changed = tx != amp_tx || f != amp_freq;
	amp_tx = tx; amp_freq = f; amp_heard = amp_ms();
	pthread_mutex_unlock(&amp_lock);
	if (changed && write(amp_wake[1], "x", 1) < 0) { /* pipe full: a wake-up is already waiting */ }
}

/* Call when the SDR program sends Stop. */
static void ampctl_stop(void) {
	if (!amp_port) return;
	pthread_mutex_lock(&amp_lock);
	amp_tx = 0;
	pthread_mutex_unlock(&amp_lock);
	if (write(amp_wake[1], "x", 1) < 0) { }
}

static int amp_open(void) {
	struct termios t;
	const int fd = open(amp_port, O_RDWR | O_NOCTTY | O_NONBLOCK | O_CLOEXEC);
	if (fd < 0) return -1;
	if (ioctl(fd, TIOCEXCL) < 0 || tcgetattr(fd, &t) < 0) { close(fd); return -1; }
	cfmakeraw(&t);
	cfsetispeed(&t, B115200);
	cfsetospeed(&t, B115200);
	t.c_cflag |= CLOCAL | CREAD;
	if (tcsetattr(fd, TCSANOW, &t) < 0) { close(fd); return -1; }
	usleep(2000000);                    /* opening the port restarts the Arduino */
	tcflush(fd, TCIOFLUSH);
	return fd;
}

static unsigned amp_sum(const char *s, size_t n) {
	unsigned x = 0;
	while (n--) x ^= (unsigned char)*s++;
	return x;
}

static void amp_report(const char *text) {
	char tmp[256];
	snprintf(tmp, sizeof tmp, "%s.new", amp_status);
	FILE *f = fopen(tmp, "w");
	if (!f) return;
	fputs(text, f);
	if (fclose(f) == 0) rename(tmp, amp_status);
}

/* Returns 1 for a good status line. */
static int amp_line(char *s) {
	static const char *const states[] = {"idle", "switching", "transmitting", "releasing"};
	static const char *const faults[] = {"none", "link lost", "no filter for this frequency",
		"temperature sensor", "too hot", "high SWR", "transmitted too long"};
	static unsigned last = 0;
	unsigned seq, st, fault, filt, fwd, rev, sum;
	int c10;
	char *star = strrchr(s, '*'), text[256];
	if (!star || sscanf(star + 1, "%2x", &sum) != 1 || amp_sum(s, star - s) != sum) return 0;
	if (sscanf(s, "S,%u,%u,%u,%u,%d,%u,%u", &seq, &st, &fault, &filt, &c10, &fwd, &rev) != 7) return 0;
	if (st > 3 || fault > 6) return 0;
	if (fault != last) fprintf(stderr, "Amp controller: fault %s\n", faults[fault]);
	last = fault;
	snprintf(text, sizeof text, "{\"state\":\"%s\",\"fault\":\"%s\",\"filter\":%u,\"temp_c\":%.1f,\"fwd\":%u,\"rev\":%u}\n",
		states[st], faults[fault], filt, c10 / 10.0, fwd, rev);
	amp_report(text);
	return 1;
}

static void *amp_thread(void *arg) {
	unsigned seq = 0;
	int complained = 0;
	(void)arg;
	for (;;) {
		const int fd = amp_open();
		if (fd < 0) {
			if (!complained) fprintf(stderr, "Amp controller: can't open %s (%s); still trying\n", amp_port, strerror(errno));
			complained = 1;
			amp_report("{\"state\":\"not connected\"}\n");
			sleep(1);
			continue;
		}
		complained = 0;
		fprintf(stderr, "Amp controller: port open\n");
		char in[128];
		size_t n = 0;
		int64_t next = 0, good = amp_ms();
		for (;;) {
			char junk[64];
			struct timeval tv;
			fd_set r;
			int64_t now = amp_ms();
			if (now - good > AMP_REPLY_MS) { fprintf(stderr, "Amp controller: no answer; reopening\n"); break; }
			if (now >= next) {
				char m[64];
				pthread_mutex_lock(&amp_lock);
				const int tx = amp_tx && now - amp_heard <= AMP_QUIET_MS;
				const uint32_t f = amp_freq;
				pthread_mutex_unlock(&amp_lock);
				int k = snprintf(m, sizeof m - 4, "C,%u,%d,%u", seq++ & 0xFFFF, tx, f);
				k += snprintf(m + k, sizeof m - k, "*%02X\n", amp_sum(m, k));
				if (write(fd, m, k) != k && errno != EAGAIN) { fprintf(stderr, "Amp controller: write failed\n"); break; }
				next = now + AMP_PERIOD_MS;
			}
			int64_t left = next - amp_ms();
			if (left < 0) left = 0;
			tv.tv_sec = 0; tv.tv_usec = left * 1000;
			FD_ZERO(&r); FD_SET(fd, &r); FD_SET(amp_wake[0], &r);
			if (select((fd > amp_wake[0] ? fd : amp_wake[0]) + 1, &r, NULL, NULL, &tv) < 0) { if (errno == EINTR) continue; break; }
			if (FD_ISSET(amp_wake[0], &r)) { while (read(amp_wake[0], junk, sizeof junk) > 0) { } next = 0; }
			if (FD_ISSET(fd, &r)) {
				const ssize_t got = read(fd, junk, sizeof junk);
				if (got == 0 || (got < 0 && errno != EAGAIN)) { fprintf(stderr, "Amp controller: unplugged\n"); break; }
				for (ssize_t i = 0; i < got; i++) {
					if (junk[i] == '\n') { in[n] = 0; if (amp_line(in)) good = amp_ms(); n = 0; }
					else if (n < sizeof in - 1) in[n++] = junk[i];
					else n = 0;
				}
			}
		}
		close(fd);
		amp_report("{\"state\":\"not connected\"}\n");
		sleep(1);
	}
	return NULL;
}

/* Call once at start-up. */
static void ampctl_start(void) {
	pthread_t id;
	const char *p = getenv("RB_AMP_PORT");
	if (!p || !*p) return;
	amp_status = getenv("RB_AMP_STATUS");
	if (!amp_status || !*amp_status) amp_status = "/dev/shm/rb_amp_status";
	if (pipe2(amp_wake, O_NONBLOCK | O_CLOEXEC) < 0) { perror("amp controller pipe"); return; }
	amp_port = p;
	if (pthread_create(&id, NULL, amp_thread, NULL)) { fprintf(stderr, "Amp controller: no thread\n"); amp_port = NULL; }
}
#endif
