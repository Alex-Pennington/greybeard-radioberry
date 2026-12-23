/* Needs no SDRplay API and no receiver.
 *
 *   iq_bench bench OUTPUT_RATE [PLAN [SECONDS]]     processor time of filter, buffer and writer; one JSON line
 *   iq_bench filter OUTPUT_RATE [PLAN [cs16]] <IN   16-bit I/Q at the input rate in, what sdrplay_iq would write out
 */
#include <pthread.h>
#include <sys/resource.h>
#include <fcntl.h>

#include "iq_path.h"

#define PACKET 1344

static double processor_seconds(void)
{
    struct rusage r;
    getrusage(RUSAGE_SELF, &r);
    return (double)(r.ru_utime.tv_sec + r.ru_stime.tv_sec) + (double)(r.ru_utime.tv_usec + r.ru_stime.tv_usec) / 1e6;
}

int main(int argc, char **argv)
{
    static Path path;
    int rate = argc > 2 ? atoi(argv[2]) : 0;
    const char *plan = argc > 3 && argv[3][0] ? argv[3] : default_plan(rate);
    bool bench = argc > 1 && !strcmp(argv[1], "bench");
    int out = bench ? open("/dev/null", O_WRONLY) : 1;
    if (!plan || (!bench && strcmp(argv[1], "filter"))
        || !path_open(&path, plan, rate, bench || argc < 5 || strcmp(argv[4], "cs16"), 2, out, 2)) {
        fputs("usage: iq_bench bench|filter 48000|96000|192000 [PLAN [SECONDS|cs16]]\n", stderr);
        return 2;
    }
    pthread_t writer;
    int events = open("/dev/null", O_WRONLY);
    path.events_fd = events;
    short xi[PACKET], xq[PACKET], both[2 * PACKET];
    long long total = 0;
    uint32_t noise = 1;
    double seconds = bench && argc > 4 ? atof(argv[4]) : 60;
    long long want = (long long)(seconds * rate * path.d);
    double input = 0;
    if (bench)                          /* prepared, so that making the signal costs nothing below */
        for (int i = 0; i < PACKET; i++) {
            xi[i] = (short)((noise = noise * 1664525 + 1013904223) >> 18);
            xq[i] = (short)((noise = noise * 1664525 + 1013904223) >> 18);
        }
    pthread_create(&writer, NULL, path_writer, &path);
    double start = processor_seconds();
    while (!bench || total < want) {
        size_t n = PACKET;
        if (!bench) {
            n = fread(both, 4, PACKET, stdin);
            for (size_t i = 0; i < n; i++) {
                xi[i] = both[2 * i];
                xq[i] = both[2 * i + 1];
            }
            if (!n)
                break;
        }
        while (atomic_load(&path.head) - atomic_load(&path.tail) > path.room / 2)
            nap(1000000);               /* faster than real time: here, unlike in the callback, wait for the writer */
        path_packet(&path, (uint32_t)total, xi, xq, (uint32_t)n, false);
        total += (long long)n;
    }
    path_finish(&path, "done", true);
    pthread_join(writer, NULL);
    input = (double)total / rate / path.d;
    if (bench) {
        double used = processor_seconds() - start;
        printf("{\"benchmark\": \"sdrplay_iq\", \"output_rate\": %d, \"input_rate\": %d, \"plan\": \"%s\", \"taps\": [",
               rate, rate * path.d, plan);
        double macs = 0, r = (double)rate * path.d;
        for (int i = 0; i < path.stages; i++) {
            r /= path.stage[i].m;
            macs += 2 * r * path.stage[i].taps;
            printf("%s%d", i ? ", " : "", path.stage[i].taps);
        }
        printf("], \"million_mac_per_s\": %.1f, \"signal_s\": %.1f, \"cpu_s_per_signal_s\": %.5f}\n",
               macs / 1e6, input, used / input);
    }
    path_close(&path);
    close(events);
    return 0;
}
