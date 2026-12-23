/* From the receiver's samples to stdout: filter, loss accounting, buffer, writer. Knows nothing of the SDRplay API.
 *
 * The stream thread (the API's callback) calls path_packet(). It filters and stores; it never waits for anything.
 * The writer thread sends samples to one descriptor and JSON lines about losses to another.
 *
 * Output sample k is centred on input sample k * D: the filter delay is removed. A lost input sample makes
 * every output sample whose D inputs include it "lost": those are left out of the stream and reported.
 */
#ifndef IQ_PATH_H
#define IQ_PATH_H

#include <errno.h>
#include <math.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define LANES 8
#define CHUNK 2048                  /* most input samples filtered at once */
#define MAX_STAGES 5
#define STOPBAND_DB 85.0
#define PASSBAND 0.4                /* of the output rate, each side of the centre */
#define MAX_GAP_SECONDS 10          /* a larger jump in the sample numbers is not believed: length unknown */
#define MARKS 1024
#define NOTES 256
#define POLL_NS 20000000L

typedef float Lanes __attribute__((vector_size(LANES * sizeof(float))));

typedef struct {
    int m, taps, half, padded, have;    /* padded: taps and zeros, a multiple of LANES */
    float *h, *x[2];
} Stage;

typedef struct { uint64_t at, sample; int64_t length; const char *cause; } Mark;   /* length 0: a reset; -1: unknown */
typedef struct { uint64_t sample; bool on; } Note;

typedef struct {
    /* filter: used by the stream thread only */
    int d, stages;
    Stage stage[MAX_STAGES + 1];        /* the last one only holds the output */
    uint32_t span, max_gap;             /* span: input samples until zeros have replaced everything in the filter */
    uint64_t in, k, end_k;              /* input samples and output samples since the filter was started; limit of k */
    uint64_t lost_from, lost_to;        /* output samples to leave out, in terms of k */
    bool started;
    uint32_t expected;                  /* number of the next input sample */
    uint64_t next;                      /* position in the output, lost samples included */
    bool gap_open, dropping;
    uint64_t gap_from;
    int64_t gap_length;
    const char *gap_cause;
    /* between the threads */
    size_t frame, room;                 /* bytes per output sample; samples in the buffer */
    unsigned char *ring;
    _Atomic uint64_t head, tail, position, packets;
    Mark mark[MARKS];
    atomic_uint mark_head, mark_tail;
    Note note[NOTES];                   /* overload: written by the API's event callback */
    atomic_uint note_head, note_tail, notes_lost;
    atomic_bool done, broken, finished;
    /* set before done */
    const char *end_reason;
    bool end_ok;
    int out_fd, events_fd;
} Path;

static inline void nap(long ns)
{
    nanosleep(&(struct timespec){0, ns}, NULL);
}

/* ---- filter design ---- */

static double bessel_i0(double x)
{
    double sum = 1, term = 1;
    for (int k = 1; k < 60; k++) {
        term *= (x / 2 / k) * (x / 2 / k);
        sum += term;
    }
    return sum;
}

/* A moving average of m samples, applied order times; f relative to its input rate. */
static double averager(double f, int m, int order)
{
    double s = sin(M_PI * f);
    return fabs(s) < 1e-12 ? 1 : pow(sin(M_PI * f * m) / (m * s), order);
}

static void *zeroed(size_t n, size_t size)
{
    void *p = calloc(n, size);
    if (!p) {
        fputs("sdrplay_iq: out of memory\n", stderr);
        exit(1);
    }
    return p;
}

static void stage_reset(Stage *s)
{
    s->have = s->half;
    for (int c = 0; c < 2; c++)
        memset(s->x[c], 0, sizeof(float) * (size_t)(s->padded + CHUNK));
}

static void stage_open(Stage *s, int m, int taps)
{
    s->m = m;
    s->taps = taps;
    s->half = taps / 2;
    s->padded = (taps + LANES - 1) / LANES * LANES;
    s->h = zeroed((size_t)s->padded, sizeof(float));
    for (int c = 0; c < 2; c++)
        s->x[c] = zeroed((size_t)(s->padded + CHUNK), sizeof(float));
    s->have = s->half;
}

/* The cheapest of those measured: docs/SDRPLAY.md. The input rate is the output rate times the factors:
 * 2112000, 2112000 and 2304000, the lowest multiples of 192000 above the receiver's 2 MS/s that split well. */
static inline const char *default_plan(int rate)
{
    return rate == 48000 ? "a11,4" : rate == 96000 ? "a11,2" : rate == 192000 ? "a4,3" : NULL;
}

/* plan: the stages' decimation factors, for example "a8,6". "a": a repeated moving average, which has its zeros
 * where the aliases of the passband are and needs few taps. The last stage must be a Kaiser-window filter; it
 * also undoes the droop of the averages. False if the plan makes no sense. */
static bool path_design(Path *p, const char *plan, int out_rate, double full_scale)
{
    struct { int m, order; double rate; } avg[MAX_STAGES];
    int averages = 0;
    p->d = 1;
    for (const char *c = plan; *c; p->stages++) {
        bool a = *c == 'a';
        char *end;
        long m = strtol(c + a, &end, 10);
        if (end == c + a || m < 1 || m > 64 || p->stages == MAX_STAGES || (*end && *end != ',') || (a && !*end))
            return false;
        p->stage[p->stages].m = (int)m;
        p->stage[p->stages].taps = a;           /* for the loop below */
        p->d *= (int)m;
        c = *end ? end + 1 : end;
    }
    if (!p->stages)
        return false;
    double rate = (double)out_rate * p->d, pass = PASSBAND * out_rate;
    int before = 1;
    p->span = 0;
    for (int i = 0; i < p->stages; i++) {
        Stage *s = &p->stage[i];
        int m = s->m, taps;
        bool last = i == p->stages - 1;
        double low = rate / m;                  /* the stage's output rate; aliases of the passband begin at low - pass */
        if (s->taps) {
            int order = 1;
            while (20 * log10(fabs(averager((low - pass) / rate, m, order))) > -STOPBAND_DB)
                if (++order > 12)
                    return false;
            order += (order * (m - 1)) % 2;     /* an odd number of taps, so that the centre is on a sample */
            taps = order * (m - 1) + 1;
            stage_open(s, m, taps);
            s->h[0] = 1;
            for (int n = 0, have = 1; n < order; n++, have += m - 1)
                for (int j = have + m - 2; j >= 0; j--) {
                    double sum = 0;
                    for (int q = 0; q < m && q <= j; q++)
                        sum += j - q < have ? s->h[j - q] : 0;
                    s->h[j] = (float)(sum / m);
                }
            avg[averages].m = m;
            avg[averages].order = order;
            avg[averages++].rate = rate;
        } else {
            double width = (low - 2 * pass) / rate, beta = 0.1102 * (STOPBAND_DB - 8.7), sum = 0;
            taps = (int)ceil((STOPBAND_DB - 7.95) / (14.36 * width)) + 1;
            taps |= 1;
            stage_open(s, m, taps);
            double *h = zeroed((size_t)taps, sizeof(double));
            const double cut = low / 2 / rate;  /* the middle of the transition */
            const int grid = 512;               /* the wanted response is 1 / averages, by numerical integration */
            for (int g = 0; g < grid; g++) {
                double f = cut * (g + 0.5) / grid, want = 1;
                for (int q = 0; last && q < averages; q++)
                    want /= averager(f * rate / avg[q].rate, avg[q].m, avg[q].order);
                for (int n = 0; n < taps; n++) {
                    double t = n - s->half;
                    /* exact over each step of the grid */
                    double part = t == 0 ? 1 : sin(M_PI * t * cut / grid) / (M_PI * t * cut / grid);
                    h[n] += want * 2 * cut / grid * part * cos(2 * M_PI * f * t);
                }
            }
            for (int n = 0; n < taps; n++) {
                double t = (n - s->half) / (double)s->half;
                h[n] *= bessel_i0(beta * sqrt(fmax(0, 1 - t * t))) / bessel_i0(beta);
                sum += h[n];
            }
            for (int n = 0; n < taps; n++)
                s->h[n] = (float)(h[n] / sum * (last ? full_scale / 32768 : 1));
            free(h);
        }
        if (s->padded < m)
            return false;
        p->span += (uint32_t)((s->padded + m) * before);
        before *= m;
        rate = low;
    }
    stage_open(&p->stage[p->stages], 1, 1);
    p->stage[p->stages].have = 0;
    p->max_gap = (uint32_t)(MAX_GAP_SECONDS * out_rate * p->d);
    p->end_k = UINT64_MAX;
    return true;
}

static bool path_open(Path *p, const char *plan, int out_rate, bool wide, double seconds, int out_fd, int events_fd)
{
    memset(p, 0, sizeof *p);
    p->frame = wide ? 8 : 4;
    p->room = (size_t)(seconds * out_rate);
    p->out_fd = out_fd;
    p->events_fd = events_fd;
    if (!path_design(p, plan, out_rate, wide ? 8388608 : 32768))
        return false;
    p->ring = zeroed(p->room, p->frame);
    memset(p->ring, 1, p->room * p->frame);     /* have the memory now, not in the callback */
    return true;
}

static void path_close(Path *p)
{
    for (int i = 0; i <= p->stages; i++) {
        free(p->stage[i].h);
        free(p->stage[i].x[0]);
        free(p->stage[i].x[1]);
    }
    free(p->ring);
}

/* ---- stream thread ---- */

/* Fixed order of additions, so the result does not depend on how the input was cut or where it is in memory. */
static inline float dot(const float *h, const float *x, int n)
{
    Lanes sum = {0}, a, b;
    for (int i = 0; i < n; i += LANES) {
        memcpy(&a, h + i, sizeof a);
        memcpy(&b, x + i, sizeof b);
        sum += a * b;
    }
    float t = 0;
    for (int i = 0; i < LANES; i++)
        t += sum[i];
    return t;
}

static void stage_run(Stage *s, Stage *to)
{
    int at = 0, n = 0;
    for (; at + s->padded <= s->have; at += s->m, n++)
        for (int c = 0; c < 2; c++)
            to->x[c][to->have + n] = dot(s->h, s->x[c] + at, s->padded);
    to->have += n;
    s->have -= at;
    for (int c = 0; c < 2; c++)
        memmove(s->x[c], s->x[c] + at, sizeof(float) * (size_t)s->have);
}

static bool push_mark(Path *p, Mark m)
{
    unsigned head = atomic_load_explicit(&p->mark_head, memory_order_relaxed);
    if (head - atomic_load_explicit(&p->mark_tail, memory_order_acquire) == MARKS)
        return false;
    p->mark[head % MARKS] = m;
    atomic_store_explicit(&p->mark_head, head + 1, memory_order_release);
    return true;
}

/* n output samples are missing here; n < 0: an unknown number. Joined with a gap that is still open. */
static void miss(Path *p, int64_t n, const char *cause)
{
    if (!p->gap_open) {
        p->gap_open = true;
        p->gap_from = p->next;
        p->gap_length = 0;
        p->gap_cause = cause;
    }
    if (n < 0) {
        p->gap_length = -1;
        p->next = p->gap_from;
    } else if (p->gap_length >= 0) {
        p->gap_length += n;
        p->next += (uint64_t)n;
    }
}

static bool close_gap(Path *p)
{
    uint64_t head = atomic_load_explicit(&p->head, memory_order_relaxed);
    if (p->gap_open && !push_mark(p, (Mark){head, p->gap_from, p->gap_length, p->gap_cause}))
        return false;
    p->gap_open = false;
    return true;
}

static int32_t to_int(float v, int32_t top)
{
    return v >= (float)top ? top : v <= (float)-top ? -top : (int32_t)lrintf(v);
}

static void store(Path *p, const float *i, const float *q, size_t n)
{
    uint64_t head = atomic_load_explicit(&p->head, memory_order_relaxed);
    size_t free_now = p->room - (size_t)(head - atomic_load_explicit(&p->tail, memory_order_acquire));
    if (n > free_now || (p->dropping && free_now < p->room / 8) || !close_gap(p)) {
        p->dropping = true;                     /* until an eighth is free: one long gap, not many short ones */
        miss(p, (int64_t)n, "output too slow");
        return;
    }
    p->dropping = false;
    for (size_t j = 0; j < n; j++) {
        unsigned char *to = p->ring + (head + j) % p->room * p->frame;
        if (p->frame == 8) {
            int32_t v[2] = {to_int(i[j], 8388607), to_int(q[j], 8388607)};
            memcpy(to, v, 8);
        } else {
            int16_t v[2] = {(int16_t)to_int(i[j], 32767), (int16_t)to_int(q[j], 32767)};
            memcpy(to, v, 4);
        }
    }
    p->next += n;
    atomic_store_explicit(&p->head, head + n, memory_order_release);
}

/* n <= CHUNK; xi NULL: zeros */
static void filter(Path *p, const short *xi, const short *xq, int n)
{
    Stage *s = &p->stage[0], *out = &p->stage[p->stages];
    float *a = s->x[0] + s->have, *b = s->x[1] + s->have;
    for (int j = 0; j < n; j++)
        a[j] = xi ? xi[j] : 0;
    for (int j = 0; j < n; j++)
        b[j] = xi ? xq[j] : 0;
    s->have += n;
    p->in += (uint64_t)n;
    for (int i = 0; i < p->stages; i++)
        stage_run(&p->stage[i], &p->stage[i + 1]);
    uint64_t have = (uint64_t)out->have, at = 0;
    if (p->k + have > p->end_k)
        have = p->end_k - p->k;
    while (at < have) {                         /* up to three pieces: before, in and after the lost range */
        uint64_t k = p->k + at, to = p->k + have;
        bool lost = k >= p->lost_from && k < p->lost_to;
        if (lost && p->lost_to < to)
            to = p->lost_to;
        if (k < p->lost_from && p->lost_from < to)
            to = p->lost_from;
        if (lost)
            miss(p, (int64_t)(to - k), "samples lost before the program");
        else
            store(p, out->x[0] + at, out->x[1] + at, (size_t)(to - k));
        at += to - k;
    }
    p->k += have;
    out->have = 0;
}

static void zeros(Path *p, uint32_t n)
{
    for (; n > CHUNK; n -= CHUNK)
        filter(p, NULL, NULL, CHUNK);
    filter(p, NULL, NULL, (int)n);
}

/* n input samples are missing here. */
static void lose(Path *p, uint32_t n)
{
    uint64_t d = (uint64_t)p->d, from = p->in / d, to = (p->in + n + d - 1) / d;
    if (p->lost_to <= p->k)                     /* else the last loss is still in the filter: joined with this one */
        p->lost_from = from;
    p->lost_to = to;
    if (n > p->span + d) {
        zeros(p, p->span);
        uint64_t skip = (n - p->span) / d;      /* the filter holds only zeros: nothing to calculate */
        p->in += skip * d;
        p->k += skip;
        miss(p, (int64_t)skip, "samples lost before the program");
        n -= p->span + (uint32_t)(skip * d);
    }
    zeros(p, n);
}

/* Bring out what is in the filter, up to the last input sample, and start it again. */
static void path_flush(Path *p)
{
    p->end_k = (p->in + (uint64_t)p->d - 1) / (uint64_t)p->d;
    zeros(p, p->span);
    for (int i = 0; i < p->stages; i++)
        stage_reset(&p->stage[i]);
    p->in = p->k = p->lost_from = p->lost_to = 0;
    p->end_k = UINT64_MAX;
}

/* first: the API's number of the first sample. It has 32 bits and wraps, about every half hour. */
static void path_packet(Path *p, uint32_t first, const short *xi, const short *xq, uint32_t n, bool reset)
{
    uint32_t jump = first - p->expected;        /* modulo 2^32: right across the wrap */
    if (p->started && reset)
        push_mark(p, (Mark){atomic_load(&p->head), p->next, 0, NULL});
    if (p->started && jump) {
        if (jump <= p->max_gap && !reset) {
            lose(p, jump);
        } else {
            path_flush(p);
            miss(p, -1, reset ? "stream reset" : "sample numbers jumped");
        }
    }
    p->started = true;
    p->expected = first + n;
    for (uint32_t at = 0; at < n; at += CHUNK)
        filter(p, xi + at, xq + at, n - at < CHUNK ? (int)(n - at) : CHUNK);
    atomic_store_explicit(&p->position, p->next, memory_order_relaxed);
    atomic_fetch_add_explicit(&p->packets, 1, memory_order_relaxed);
}

/* After the last packet, from any thread. The writer then empties the buffer and closes the output. */
static void path_finish(Path *p, const char *reason, bool ok)
{
    if (p->started)
        path_flush(p);
    while (!close_gap(p) && !atomic_load(&p->broken))
        nap(POLL_NS);
    p->end_reason = reason;
    p->end_ok = ok;
    atomic_store(&p->done, true);
}

/* From the API's event callback. */
static inline void path_overload(Path *p, bool on)
{
    unsigned head = atomic_load_explicit(&p->note_head, memory_order_relaxed);
    if (head - atomic_load_explicit(&p->note_tail, memory_order_acquire) == NOTES) {
        atomic_fetch_add(&p->notes_lost, 1);
        return;
    }
    p->note[head % NOTES] = (Note){atomic_load_explicit(&p->position, memory_order_relaxed), on};
    atomic_store_explicit(&p->note_head, head + 1, memory_order_release);
}

/* ---- writer thread ---- */

static bool send_all(Path *p, int fd, const void *data, size_t n)
{
    const char *c = data;
    while (n && !atomic_load(&p->broken)) {
        ssize_t w = write(fd, c, n);
        if (w >= 0) {
            c += w;
            n -= (size_t)w;
        } else if (errno != EINTR) {
            atomic_store(&p->broken, true);
        }
    }
    return !n;
}

static void send_notes(Path *p)
{
    char line[200];
    for (unsigned t = atomic_load(&p->note_tail); t != atomic_load_explicit(&p->note_head, memory_order_acquire); t++) {
        Note e = p->note[t % NOTES];
        atomic_store_explicit(&p->note_tail, t + 1, memory_order_release);
        int n = snprintf(line, sizeof line, "{\"event\": \"overload\", \"sample\": %llu, \"on\": %s}\n",
                         (unsigned long long)e.sample, e.on ? "true" : "false");
        send_all(p, p->events_fd, line, (size_t)n);
    }
}

static void send_mark(Path *p, const Mark *m)
{
    char line[200], length[24] = "null";
    int n;
    if (m->length > 0)
        snprintf(length, sizeof length, "%lld", (long long)m->length);
    if (m->length)
        n = snprintf(line, sizeof line, "{\"event\": \"gap\", \"sample\": %llu, \"length\": %s, \"cause\": \"%s\"}\n",
                     (unsigned long long)m->sample, length, m->cause);
    else
        n = snprintf(line, sizeof line, "{\"event\": \"reset\", \"sample\": %llu}\n", (unsigned long long)m->sample);
    send_all(p, p->events_fd, line, (size_t)n);
}

static void *path_writer(void *arg)
{
    Path *p = arg;
    uint64_t tail = 0;
    while (!atomic_load(&p->broken)) {
        /* In this order: a gap is queued before the samples after it, so it cannot be overlooked. */
        bool done = atomic_load(&p->done);
        uint64_t head = atomic_load_explicit(&p->head, memory_order_acquire), to = head;
        unsigned m = atomic_load(&p->mark_tail);
        bool marked = m != atomic_load_explicit(&p->mark_head, memory_order_acquire);
        send_notes(p);
        if (marked && p->mark[m % MARKS].at <= tail) {
            send_mark(p, &p->mark[m % MARKS]);
            atomic_store_explicit(&p->mark_tail, m + 1, memory_order_release);
            continue;
        }
        if (marked && p->mark[m % MARKS].at < to)
            to = p->mark[m % MARKS].at;
        size_t from = (size_t)(tail % p->room), n = (size_t)(to - tail);
        if (n > p->room - from)
            n = p->room - from;
        if (n > 65536 / p->frame)
            n = 65536 / p->frame;
        if (n) {
            if (send_all(p, p->out_fd, p->ring + from * p->frame, n * p->frame))
                atomic_store_explicit(&p->tail, tail += n, memory_order_release);
        } else if (done && !marked) {
            char line[300];
            int w = snprintf(line, sizeof line, "{\"event\": \"end\", \"sample\": %llu, \"ok\": %s, \"reason\": \"%s\", "
                             "\"overload_events_lost\": %u}\n", (unsigned long long)p->next, p->end_ok ? "true" : "false",
                             p->end_reason, atomic_load(&p->notes_lost));
            send_all(p, p->events_fd, line, (size_t)w);
            break;
        } else {
            nap(POLL_NS);
        }
    }
    close(p->out_fd);
    atomic_store(&p->finished, true);
    return NULL;
}

#endif
