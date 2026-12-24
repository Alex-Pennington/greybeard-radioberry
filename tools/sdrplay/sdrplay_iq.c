/* I/Q from an SDRplay receiver to stdout at 48, 96 or 192 kHz, with every loss reported. Receive only.
 * Use, output and event lines: docs/SDRPLAY.md.
 *
 * Written for SDRplay API version 3 without its header or manual at hand: every name, type and call order of
 * the API below is FROM MEMORY, CHECK AGAINST THE INSTALLED HEADER. Only names are used, no values, so what is
 * wrong with a name, a type or a field stops the build. What the compiler cannot check is marked "UNPROVEN".
 * Checked up to 50 MHz: for RSP2, RSPdx and RSPdxR2 the inputs, the hardware numbers (2, 4, 7) and the highest LNA
 * states. The project's coordinator compared them with tested station code built on SDRplay's API guide 3.15, section 5.
 *
 * Exit codes: 0 stopped by a signal; 1 the receiver, the API or the output failed; 2 bad arguments.
 */
#include <fcntl.h>
#include <getopt.h>
#include <pthread.h>
#include <signal.h>
#include <sys/resource.h>

#include <sdrplay_api.h>

#include "iq_path.h"

#define SILENCE_SECONDS 5               /* no samples for this long: the receiver is gone */
#define STUCK_SECONDS 10                /* the reader takes nothing for this long while we stop */
#define FREQ_MAX 50000000
#define AUDIO_BAND 3600                 /* rx_record.py's audio, above its offset */

/* The path does arithmetic modulo 2^32 on the sample number, and the filter takes 16-bit samples. */
_Static_assert(sizeof(((sdrplay_api_StreamCbParamsT *)0)->firstSampleNum) == 4, "sample numbers are not 32 bits");
_Static_assert(sizeof(short) == 2, "samples are not 16 bits");
_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "little-endian only");

static Path path;
static atomic_bool closed, in_callback, removed, ack_wanted;
static atomic_int odd_event = -1;
static volatile sig_atomic_t stopped, exit_code;

/* Never allowed to wait: see iq_path.h. */
static void on_samples(short *xi, short *xq, sdrplay_api_StreamCbParamsT *params, unsigned int n, unsigned int reset, void *c)
{
    (void)c;
    atomic_store(&in_callback, true);
    if (!atomic_load(&closed))
        path_packet(&path, params->firstSampleNum, xi, xq, n, reset != 0);
    atomic_store(&in_callback, false);
}

static void on_samples_b(short *xi, short *xq, sdrplay_api_StreamCbParamsT *params, unsigned int n, unsigned int reset, void *c)
{
    (void)xi, (void)xq, (void)params, (void)n, (void)reset, (void)c;    /* the second tuner is never started */
}

static void on_event(sdrplay_api_EventT event, sdrplay_api_TunerSelectT tuner, sdrplay_api_EventParamsT *params, void *c)
{
    (void)tuner, (void)c;
    switch (event) {
    case sdrplay_api_PowerOverloadChange:
        path_overload(&path, params->powerOverloadParams.powerOverloadChangeType == sdrplay_api_Overload_Detected);
        atomic_store(&ack_wanted, true);        /* the main thread answers; without it the API sends no more */
        break;
    case sdrplay_api_DeviceRemoved:
        atomic_store(&removed, true);
        break;
    case sdrplay_api_GainChange:
        break;
    default:
        atomic_store(&odd_event, (int)event);
    }
}

static void on_signal(int number)
{
    (void)number;
    stopped = 1;
}

static void on_alarm(int number)
{
    (void)number;
    static const char text[] = "sdrplay_iq: the API did not close; leaving without it\n";
    ssize_t ignored = write(2, text, sizeof text - 1);
    (void)ignored;
    _exit(exit_code ? exit_code : 1);
}

static double now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}

/* ---- models ---- */

typedef enum { COMMON, RSP2, DX } Family;

static const char *model_name(unsigned char id, Family *family)
{
    *family = COMMON;
    switch (id) {
    case SDRPLAY_RSP2_ID: *family = RSP2; return "RSP2";
    case SDRPLAY_RSPdx_ID: *family = DX; return "RSPdx";
#ifdef SDRPLAY_RSPdxR2_ID               /* not in older headers */
    case SDRPLAY_RSPdxR2_ID: *family = DX; return "RSPdxR2";
#endif
#ifdef SDRPLAY_RSP1B_ID
    case SDRPLAY_RSP1B_ID: return "RSP1B";
#endif
    case SDRPLAY_RSP1_ID: return "RSP1";
    case SDRPLAY_RSP1A_ID: return "RSP1A";
    case SDRPLAY_RSPduo_ID: return "RSPduo";
    default: return "unknown model";
    }
}

/* The highest LNA state for the input and the frequency, up to 50 MHz: SDRplay's API guide 3.15, section 5, by way of
 * tested station code (see the top). 27 for the other models is only the largest value the API has: UNPROVEN. */
static int highest_lna_state(Family family, char antenna, double rf)
{
    return family == RSP2 ? (antenna == 'H' ? 4 : 8) : family == DX ? (rf <= 12e6 ? 18 : 19) : 27;
}

/* The end of the serial number, enough to tell two receivers apart. */
static const char *serial_end(const char *serial)
{
    size_t n = strlen(serial);
    return n >= 8 ? serial + n - 4 : "(hidden)";
}

/* ---- start and stop ---- */

static bool ok(sdrplay_api_ErrT e, const char *what)
{
    if (e != sdrplay_api_Success)
        fprintf(stderr, "sdrplay_iq: %s failed: %s\n", what, sdrplay_api_GetErrorString(e));
    return e == sdrplay_api_Success;
}

static bool choose(const char *serial, sdrplay_api_DeviceT *chosen)
{
    sdrplay_api_DeviceT all[SDRPLAY_MAX_DEVICES];
    unsigned int n = 0, hits = 0;
    Family family;
    if (!ok(sdrplay_api_GetDevices(all, &n, SDRPLAY_MAX_DEVICES), "looking for receivers"))
        return false;
    for (unsigned int i = 0; i < n; i++) {
        size_t have = strlen(all[i].SerNo), want = serial ? strlen(serial) : 0;
        if (want <= have && !strcmp(all[i].SerNo + have - want, serial ? serial : "") && !hits++)
            *chosen = all[i];
    }
    if (hits == 1)
        return true;
    fprintf(stderr, "sdrplay_iq: %s\n", !n ? "no free SDRplay receiver found: not connected, or used by another program"
            : !hits ? "no receiver has that serial number" : "more than one receiver fits; choose with --serial");
    for (unsigned int i = 0; i < n; i++)
        fprintf(stderr, "sdrplay_iq: found %s, serial number ends in %s\n", model_name(all[i].hwVer, &family),
                serial_end(all[i].SerNo));
    return false;
}

typedef struct {
    const char *serial, *antenna;
    double freq, tuner_offset;
    int lna_state, if_gr, rate;
} Settings;

static bool configure(const sdrplay_api_DeviceT *device, const Settings *w, char *antenna)
{
    Family family;
    const char *model = model_name(device->hwVer, &family);
    double rf = w->freq + w->tuner_offset;
    static const char *const inputs[] = {[COMMON] = "", [RSP2] = "ABH", [DX] = "ABC"};
    *antenna = w->antenna ? (strcmp(w->antenna, "HiZ") ? w->antenna[0] : 'H') : 'A';
    if (family == COMMON) {
        if (w->antenna) {
            fprintf(stderr, "sdrplay_iq: --antenna is not supported for this model (%s); leave it out\n", model);
            return false;
        }
        *antenna = '-';
        fprintf(stderr, "sdrplay_iq: %s: only the common settings are supported. NOT supported: choice of antenna, "
                "bias T, notch filters, second tuner. The LNA state is not checked here\n", model);
    } else if (!strchr(inputs[family], *antenna)) {
        fprintf(stderr, "sdrplay_iq: %s has antennas %s\n", model, family == RSP2 ? "A, B and HiZ" : "A, B and C");
        return false;
    }
    int most = highest_lna_state(family, *antenna, rf);
    if (w->lna_state > most) {
        fprintf(stderr, "sdrplay_iq: --lna-state is 0 to %d for %s, antenna %c, at this frequency\n", most, model, *antenna);
        return false;
    }

    sdrplay_api_DeviceParamsT *all = NULL;
    if (!ok(sdrplay_api_GetDeviceParams(device->dev, &all), "reading the settings"))
        return false;
    if (!all || !all->devParams || !all->rxChannelA) {
        fputs("sdrplay_iq: the API gave no settings for this receiver\n", stderr);
        return false;
    }
    sdrplay_api_RxChannelParamsT *rx = all->rxChannelA;
    all->devParams->fsFreq.fsHz = (double)w->rate * path.d;
    rx->tunerParams.ifType = sdrplay_api_IF_Zero;
    rx->tunerParams.bwType = w->rate == 192000 ? sdrplay_api_BW_0_300 : sdrplay_api_BW_0_200;
    rx->tunerParams.rfFreq.rfHz = rf;
    rx->tunerParams.gain.minGr = sdrplay_api_NORMAL_MIN_GR;
    rx->tunerParams.gain.gRdB = w->if_gr;
    rx->tunerParams.gain.LNAstate = (unsigned char)w->lna_state;
    rx->ctrlParams.agc.enable = sdrplay_api_AGC_DISABLE;
    rx->ctrlParams.decimation.enable = 0;       /* docs/SDRPLAY.md says why */
    rx->ctrlParams.dcOffset.DCenable = 1;
    rx->ctrlParams.dcOffset.IQenable = 1;
    if (family == RSP2) {
        rx->rsp2TunerParams.biasTEnable = 0;
        rx->rsp2TunerParams.antennaSel = *antenna == 'B' ? sdrplay_api_Rsp2_ANTENNA_B : sdrplay_api_Rsp2_ANTENNA_A;
        /* UNPROVEN: AMPORT_1 is the Hi-Z input, AMPORT_2 the 50 ohm inputs. */
        rx->rsp2TunerParams.amPortSel = *antenna == 'H' ? sdrplay_api_Rsp2_AMPORT_1 : sdrplay_api_Rsp2_AMPORT_2;
    } else if (family == DX) {
        all->devParams->rspDxParams.biasTEnable = 0;
        all->devParams->rspDxParams.hdrEnable = 0;
        all->devParams->rspDxParams.antennaSel = *antenna == 'B' ? sdrplay_api_RspDx_ANTENNA_B
            : *antenna == 'C' ? sdrplay_api_RspDx_ANTENNA_C : sdrplay_api_RspDx_ANTENNA_A;
    }
    return true;
}

/* Runs until something ends it; returns the reason, and whether that is a proper end. */
static const char *watch(const sdrplay_api_DeviceT *device, bool *good)
{
    uint64_t seen = 0;
    double last = now();
    *good = false;
    for (;;) {
        if (stopped) {
            *good = true;
            return "stopped";
        }
        if (atomic_load(&removed))
            return "the receiver was removed";
        if (atomic_load(&path.broken))
            return "the reader closed";
        if (atomic_exchange(&ack_wanted, false))
            ok(sdrplay_api_Update(device->dev, device->tuner, sdrplay_api_Update_Ctrl_OverloadMsgAck,
                                  sdrplay_api_Update_Ext1_None), "answering an overload message");
        int odd = atomic_exchange(&odd_event, -1);
        if (odd >= 0)
            fprintf(stderr, "sdrplay_iq: the API sent an event of a kind not handled here: %d\n", odd);
        uint64_t packets = atomic_load(&path.packets);
        if (packets != seen) {
            seen = packets;
            last = now();
        } else if (now() - last > SILENCE_SECONDS) {
            return "no samples from the receiver";
        }
        nap(50000000);
    }
}

/* Samples first, then the API: if the API hangs, nothing that was received is lost. */
static bool finish(const char *reason, bool good, pthread_t writer)
{
    atomic_store(&closed, true);
    while (atomic_load(&in_callback))
        nap(1000000);
    path_finish(&path, reason, good);
    uint64_t seen = 0;
    double last = now();
    while (!atomic_load(&path.finished)) {
        uint64_t tail = atomic_load(&path.tail);
        if (tail != seen) {
            seen = tail;
            last = now();
        } else if (now() - last > STUCK_SECONDS) {
            fprintf(stderr, "sdrplay_iq: the reader takes nothing; %llu samples not delivered\n",
                    (unsigned long long)(atomic_load(&path.head) - tail));
            return false;                       /* the writer may be stuck in write(): it cannot be joined */
        }
        nap(POLL_NS);
    }
    pthread_join(writer, NULL);
    return true;
}

static int run(const Settings *w, const char *format)
{
    sdrplay_api_DeviceT device;
    memset(&device, 0, sizeof device);
    float version = 0;
    if (!ok(sdrplay_api_Open(), "opening the API (is the sdrplay service running?)"))
        return 1;
    bool locked = false, selected = false, streaming = false, joined = true;
    pthread_t writer;
    char antenna = 'A';
    int code = 1;
    exit_code = 1;
    if (!ok(sdrplay_api_ApiVersion(&version), "reading the API version"))
        goto out;
    if (version != SDRPLAY_API_VERSION) {
        fprintf(stderr, "sdrplay_iq: built for API %.2f, but %.2f is running; build again\n",
                (double)SDRPLAY_API_VERSION, (double)version);
        goto out;
    }
    if (!(locked = ok(sdrplay_api_LockDeviceApi(), "locking the API")) || !choose(w->serial, &device))
        goto out;
    if (device.hwVer == SDRPLAY_RSPduo_ID) {
        device.tuner = sdrplay_api_Tuner_A;
        device.rspDuoMode = sdrplay_api_RspDuoMode_Single_Tuner;
    }
    if (!(selected = ok(sdrplay_api_SelectDevice(&device), "taking the receiver")))
        goto out;
    sdrplay_api_UnlockDeviceApi();
    locked = false;
    if (!configure(&device, w, &antenna))
        goto out;

    Family family;
    const char *model = model_name(device.hwVer, &family);
    /* Before the first sample, and before the writer starts, so that it is the first event line. */
    char line[600];
    int n = snprintf(line, sizeof line, "{\"event\": \"start\", \"model\": \"%s\", \"api\": %.2f, \"input_rate\": %d, "
                     "\"rate\": %d, \"format\": \"%s\", \"audio_offset_hz\": %.0f, \"antenna\": \"%s\", \"lna_state\": %d, "
                     "\"if_gain_reduction_db\": %d}\n", model, (double)version, w->rate * path.d, w->rate, format,
                     -w->tuner_offset, antenna == 'H' ? "HiZ" : (char[]){antenna, 0}, w->lna_state, w->if_gr);
    send_all(&path, path.events_fd, line, (size_t)n);
    fprintf(stderr, "sdrplay_iq: %s, serial number ends in %s, %d samples/s in, %d out, %s. rx_record.py finds the "
            "dial by itself; from a pipe it needs --audio-offset-hz %.0f\n", model, serial_end(device.SerNo), w->rate * path.d,
            w->rate, format, -w->tuner_offset);
    if (pthread_create(&writer, NULL, path_writer, &path)) {
        fputs("sdrplay_iq: no thread for the output\n", stderr);
        goto out;
    }
    sdrplay_api_CallbackFnsT calls;
    memset(&calls, 0, sizeof calls);
    calls.StreamACbFn = on_samples;
    calls.StreamBCbFn = on_samples_b;
    calls.EventCbFn = on_event;
    streaming = ok(sdrplay_api_Init(device.dev, &calls, NULL), "starting the receiver");
    bool good = false;
    const char *reason = streaming ? watch(&device, &good) : "the receiver did not start";
    joined = finish(reason, good, writer);
    fprintf(stderr, "sdrplay_iq: %s\n", reason);
    code = good && joined ? 0 : 1;
    exit_code = code;
    if (path.packets) {
        struct rusage r;
        getrusage(RUSAGE_SELF, &r);
        fprintf(stderr, "sdrplay_iq: processor seconds per second of signal, this process only: %.4f\n",
                ((double)(r.ru_utime.tv_sec + r.ru_stime.tv_sec) + (double)(r.ru_utime.tv_usec + r.ru_stime.tv_usec) / 1e6)
                * w->rate / (double)(path.next ? path.next : 1));
    }
out:
    alarm(10);
    if (streaming)
        for (int i = 0; i < 40; i++) {          /* UNPROVEN: Uninit may ask to be called again */
            sdrplay_api_ErrT e = sdrplay_api_Uninit(device.dev);
            if (e != sdrplay_api_StopPending) {
                ok(e, "stopping the receiver");
                break;
            }
            nap(50000000);
        }
    if (selected)
        sdrplay_api_ReleaseDevice(&device);
    if (locked)
        sdrplay_api_UnlockDeviceApi();
    sdrplay_api_Close();
    alarm(0);
    if (joined)
        path_close(&path);
    return code;
}

static void usage(FILE *to)
{
    fputs("usage: sdrplay_iq --freq HZ [options] >SAMPLES\n"
          "  --freq HZ              dial frequency: 0 Hz of the audio\n"
          "  --rate N               48000, 96000 or 192000 (default 48000)\n"
          "  --tuner-offset-hz N    tune this far from the dial (default 10000)\n"
          "  --antenna X            RSP2: A, B, HiZ; RSPdx, RSPdxR2: A, B, C (default A)\n"
          "  --lna-state N          0 is the most gain (default 3)\n"
          "  --if-gain-reduction N  20 to 59 dB (default 40)\n"
          "  --serial TEXT          the serial number, or enough of its end\n"
          "  --format F             cs24_32 (default) or cs16\n"
          "  --events-fd N          descriptor for the JSON lines (default 2, stderr)\n"
          "  --buffer-seconds N     1 to 60 (default 10)\n", to);
}

/* The value is not repeated in the message: it may be the frequency. */
static double number(const char *name, const char *text, double low, double high)
{
    char *end;
    double v = strtod(text, &end);
    if (end == text || *end || !(v >= low && v <= high) || v != floor(v)) {
        fprintf(stderr, "sdrplay_iq: %s must be a whole number from %.0f to %.0f\n", name, low, high);
        exit(2);
    }
    return v;
}

int main(int argc, char **argv)
{
    static const struct option options[] = {
        {"freq", 1, 0, 'f'}, {"rate", 1, 0, 'r'}, {"tuner-offset-hz", 1, 0, 'o'}, {"antenna", 1, 0, 'a'},
        {"lna-state", 1, 0, 'l'}, {"if-gain-reduction", 1, 0, 'g'}, {"serial", 1, 0, 's'}, {"format", 1, 0, 'F'},
        {"events-fd", 1, 0, 'e'}, {"buffer-seconds", 1, 0, 'b'}, {"help", 0, 0, 'h'}, {0, 0, 0, 0}};
    Settings w = {.tuner_offset = 10000, .lna_state = 3, .if_gr = 40, .rate = 48000};
    const char *format = "cs24_32";
    int events_fd = 2, c;
    double buffer = 10;
    while ((c = getopt_long(argc, argv, "", options, NULL)) != -1)
        switch (c) {
        case 'f': w.freq = number("--freq", optarg, 1000, FREQ_MAX); break;
        case 'r': w.rate = (int)number("--rate", optarg, 48000, 192000); break;
        case 'o': w.tuner_offset = number("--tuner-offset-hz", optarg, -80000, 80000); break;
        case 'a': w.antenna = optarg; break;
        case 'l': w.lna_state = (int)number("--lna-state", optarg, 0, 27); break;
        case 'g': w.if_gr = (int)number("--if-gain-reduction", optarg, 20, 59); break;
        case 's': w.serial = optarg; break;
        case 'F': format = optarg; break;
        case 'e': events_fd = (int)number("--events-fd", optarg, 2, 1023); break;
        case 'b': buffer = number("--buffer-seconds", optarg, 1, 60); break;
        case 'h': usage(stdout); return 0;
        default: usage(stderr); return 2;
        }
    const char *plan = default_plan(w.rate), *wrong = NULL;
    double edge = PASSBAND * w.rate - AUDIO_BAND, rf = w.freq + w.tuner_offset;
    if (optind < argc || !w.freq)
        wrong = "--freq is needed, and nothing but options";
    else if (!plan)
        wrong = "--rate must be 48000, 96000 or 192000";
    else if (strcmp(format, "cs24_32") && strcmp(format, "cs16"))
        wrong = "--format must be cs24_32 or cs16";
    else if (w.antenna && strcmp(w.antenna, "A") && strcmp(w.antenna, "B") && strcmp(w.antenna, "C") && strcmp(w.antenna, "HiZ"))
        wrong = "--antenna must be A, B, C or HiZ";
    else if (w.serial && !*w.serial)
        wrong = "--serial is empty";
    else if (rf < 1000 || rf > FREQ_MAX)
        wrong = "--freq with --tuner-offset-hz is outside 1 kHz to 50 MHz";
    else if (fcntl(events_fd, F_GETFD) < 0)
        wrong = "--events-fd is not open";
    else if (isatty(1))
        wrong = "stdout must be a pipe or a file";
    if (wrong) {
        fprintf(stderr, "sdrplay_iq: %s\n", wrong);
        return 2;
    }
    if (fabs(w.tuner_offset) < 5000 || fabs(w.tuner_offset) > edge) {
        fprintf(stderr, "sdrplay_iq: at this --rate, --tuner-offset-hz must be 5000 to %.0f, or the same below 0: the audio "
                "must be clear of the receiver's DC spur and inside the filter\n", edge);
        return 2;
    }
    if (!path_open(&path, plan, w.rate, !strcmp(format, "cs24_32"), buffer, 1, events_fd))
        return 1;

    struct sigaction s;
    memset(&s, 0, sizeof s);
    s.sa_handler = on_signal;
    sigaction(SIGTERM, &s, NULL);
    sigaction(SIGINT, &s, NULL);
    sigaction(SIGHUP, &s, NULL);
    s.sa_handler = on_alarm;
    sigaction(SIGALRM, &s, NULL);
    signal(SIGPIPE, SIG_IGN);
    return run(&w, format);
}
