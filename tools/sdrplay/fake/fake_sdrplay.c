/* TEST DOUBLE for the SDRplay API. No SDRplay code. Behaviour from memory; see sdrplay_api.h beside it.
 *
 * Sends noise in packets of changing length from its own thread. The noise is a function of the sample number
 * and repeats every second. Environment:
 *   FAKE_HWVER   model number, default 4 (RSPdx)       FAKE_SERIALS  comma-separated, default FAKE0000001234
 *   FAKE_SPEED   times real time, default 1            FAKE_FIRST    number of the first sample, default 0
 *   FAKE_SCRIPT  events, in order of the sample at which they happen: "lose@1000:77,reset@5000:0,back@9000:10,
 *                overload@N:1,overload@N:0,remove@N:0,stall@N:0,unplug@N:0". lose: that many samples; reset: the
 *                sample numbers go on from that value; unplug: silence without an event
 *   FAKE_LOG     file for the settings, the calls and the longest callback
 *   FAKE_HANG    Uninit never returns
 */
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "sdrplay_api.h"

static sdrplay_api_DevParamsT dev_params;
static sdrplay_api_RxChannelParamsT channel;
static sdrplay_api_DeviceParamsT all_params = {&dev_params, &channel, NULL};
static sdrplay_api_CallbackFnsT callbacks;
static sdrplay_api_DeviceT chosen;
static void *context;
static pthread_t thread;
static atomic_int stopping, acks;
static int opened, locked, selected, running;

static void die(const char *text)
{
    fprintf(stderr, "FAKE API: wrong use: %s\n", text);
    abort();
}

static void note(const char *key, double value)
{
    const char *name = getenv("FAKE_LOG");
    FILE *f = name ? fopen(name, "a") : NULL;
    if (f) {
        fprintf(f, "%s %.9g\n", key, value);
        fclose(f);
    }
}

static double number(const char *name, double otherwise)
{
    const char *s = getenv(name);
    return s ? atof(s) : otherwise;
}

static double now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}

/* test_sdrplay.py makes the same signal */
static short noise(uint32_t n)
{
    uint32_t v = n * 2654435761u;
    v = (v ^ v >> 15) * 2246822519u;
    return (short)((int32_t)(v ^ v >> 13) >> 18);
}

static void *stream(void *unused)
{
    (void)unused;
    static const unsigned sizes[] = {1344, 1008, 252, 1, 1343, 4097, 7};
    uint32_t rate = (uint32_t)dev_params.fsFreq.fsHz;
    short *xi = malloc((rate + 5000) * sizeof(short)), *xq = malloc((rate + 5000) * sizeof(short));
    for (uint32_t n = 0; n < rate + 5000; n++) {
        xi[n] = noise(2 * (n % rate));
        xq[n] = noise(2 * (n % rate) + 1);
    }
    const char *script = getenv("FAKE_SCRIPT");
    uint64_t at = 0;                             /* true sample position */
    uint32_t count = (uint32_t)strtoul(getenv("FAKE_FIRST") ? getenv("FAKE_FIRST") : "0", NULL, 10);
    unsigned reset = 1;                          /* the first callback has it */
    double speed = number("FAKE_SPEED", 1), start = now(), longest = 0;
    for (unsigned turn = 0; !atomic_load(&stopping); turn++) {
        char what[16] = "";
        unsigned long long when = UINT64_MAX, value = 0;
        if (script && *script && sscanf(script, "%15[a-z]@%llu:%llu", what, &when, &value) != 3)
            die("FAKE_SCRIPT");
        while (at == when) {
            sdrplay_api_EventParamsT e;
            memset(&e, 0, sizeof e);
            if (!strcmp(what, "lose")) {
                at += value;
                count += (uint32_t)value;
            } else if (!strcmp(what, "back")) {
                count -= (uint32_t)value;
            } else if (!strcmp(what, "reset")) {
                count = (uint32_t)value;
                reset = 1;
            } else if (!strcmp(what, "overload")) {
                e.powerOverloadParams.powerOverloadChangeType = value ? sdrplay_api_Overload_Detected : sdrplay_api_Overload_Corrected;
                callbacks.EventCbFn(sdrplay_api_PowerOverloadChange, sdrplay_api_Tuner_A, &e, context);
            } else {
                if (!strcmp(what, "remove"))
                    callbacks.EventCbFn(sdrplay_api_DeviceRemoved, sdrplay_api_Tuner_A, &e, context);
                goto end;
            }
            script = strchr(script, ',');
            script = script ? script + 1 : NULL;
            when = UINT64_MAX;
            if (script && sscanf(script, "%15[a-z]@%llu:%llu", what, &when, &value) != 3)
                die("FAKE_SCRIPT");
        }
        unsigned n = sizes[turn % (sizeof sizes / sizeof *sizes)];
        if (at < when && when - at < n)
            n = (unsigned)(when - at);
        double wait = start + (double)(at + n) / rate / speed - now();
        if (wait > 0.002)
            usleep((useconds_t)(wait * 1e6));
        sdrplay_api_StreamCbParamsT p = {.firstSampleNum = count, .numSamples = n};
        double before = now();
        callbacks.StreamACbFn(xi + at % rate, xq + at % rate, &p, n, reset, context);
        if (now() - before > longest)
            longest = now() - before;
        reset = 0;
        at += n;
        count += n;
    }
end:
    note("longest_callback_s", longest);
    note("samples", (double)at);
    free(xi);
    free(xq);
    return NULL;
}

sdrplay_api_ErrT sdrplay_api_Open(void)
{
    fputs("FAKE API: a test double, no receiver\n", stderr);
    opened = 1;
    return getenv("FAKE_NO_SERVICE") ? sdrplay_api_ServiceNotResponding : sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_Close(void)
{
    if (!opened || selected || locked)
        die("Close");
    opened = 0;
    note("closed", 1);
    return sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_ApiVersion(float *v)
{
    *v = (float)number("FAKE_VERSION", 3.15);
    return sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_LockDeviceApi(void)
{
    if (!opened || locked++)
        die("Lock");
    return sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_UnlockDeviceApi(void)
{
    if (!locked--)
        die("Unlock");
    return sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_GetDevices(sdrplay_api_DeviceT *d, unsigned int *n, unsigned int most)
{
    if (!locked)
        die("GetDevices without the lock");
    char all[500];
    snprintf(all, sizeof all, "%s", getenv("FAKE_SERIALS") ? getenv("FAKE_SERIALS") : "FAKE0000001234");
    *n = 0;
    for (char *s = strtok(all, ","); s && *n < most; s = strtok(NULL, ",")) {
        memset(&d[*n], 0, sizeof *d);
        snprintf(d[*n].SerNo, sizeof d->SerNo, "%s", s);
        d[*n].hwVer = (unsigned char)number("FAKE_HWVER", SDRPLAY_RSPdx_ID);
        d[*n].tuner = sdrplay_api_Tuner_A;
        d[(*n)++].valid = 1;
    }
    return sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_SelectDevice(sdrplay_api_DeviceT *d)
{
    if (!locked)
        die("SelectDevice without the lock");
    if (d->hwVer == SDRPLAY_RSPduo_ID && d->rspDuoMode != sdrplay_api_RspDuoMode_Single_Tuner)
        return sdrplay_api_InvalidParam;
    selected = 1;
    d->dev = &chosen;
    chosen = *d;
    dev_params.fsFreq.fsHz = 2e6;                /* defaults the program must change */
    dev_params.rspDxParams.biasTEnable = 1;
    channel.rsp2TunerParams.biasTEnable = 1;
    channel.ctrlParams.agc.enable = sdrplay_api_AGC_50HZ;
    channel.ctrlParams.decimation.enable = 1;
    channel.tunerParams.ifType = sdrplay_api_IF_1_620;
    return sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_ReleaseDevice(sdrplay_api_DeviceT *d)
{
    if (!selected || running || d->dev != &chosen)
        die("ReleaseDevice");
    selected = 0;
    note("released", 1);
    return sdrplay_api_Success;
}

const char *sdrplay_api_GetErrorString(sdrplay_api_ErrT e)
{
    return e == sdrplay_api_Success ? "success" : e == sdrplay_api_OutOfRange ? "out of range" : "fake error";
}

sdrplay_api_ErrT sdrplay_api_GetDeviceParams(HANDLE dev, sdrplay_api_DeviceParamsT **p)
{
    if (dev != &chosen || !selected)
        die("GetDeviceParams");
    *p = &all_params;
    return sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_Init(HANDLE dev, sdrplay_api_CallbackFnsT *f, void *c)
{
    if (dev != &chosen || locked)
        die("Init");
    note("fs", dev_params.fsFreq.fsHz);
    note("rf", channel.tunerParams.rfFreq.rfHz);
    note("bw", channel.tunerParams.bwType);
    note("if", channel.tunerParams.ifType);
    note("lna", channel.tunerParams.gain.LNAstate);
    note("gr", channel.tunerParams.gain.gRdB);
    note("agc", channel.ctrlParams.agc.enable);
    note("api_decimation", channel.ctrlParams.decimation.enable);
    note("rsp2_antenna", channel.rsp2TunerParams.antennaSel);
    note("rsp2_port", channel.rsp2TunerParams.amPortSel);
    note("rsp2_bias", channel.rsp2TunerParams.biasTEnable);
    note("dx_antenna", dev_params.rspDxParams.antennaSel);
    note("dx_bias", dev_params.rspDxParams.biasTEnable);
    if (channel.tunerParams.gain.LNAstate > 27)
        return sdrplay_api_OutOfRange;
    callbacks = *f;
    context = c;
    running = 1;
    return pthread_create(&thread, NULL, stream, NULL) ? sdrplay_api_Fail : sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_Uninit(HANDLE dev)
{
    static int asked;
    if (dev != &chosen || !running)
        die("Uninit");
    while (getenv("FAKE_HANG"))
        sleep(1);
    if (!asked++)
        return sdrplay_api_StopPending;          /* must be asked again */
    atomic_store(&stopping, 1);
    pthread_join(thread, NULL);
    running = 0;
    note("acks", atomic_load(&acks));
    return sdrplay_api_Success;
}

sdrplay_api_ErrT sdrplay_api_Update(HANDLE dev, sdrplay_api_TunerSelectT t, sdrplay_api_ReasonForUpdateT why,
                                    sdrplay_api_ReasonForUpdateExtension1T ext)
{
    if (dev != &chosen || !running || t != sdrplay_api_Tuner_A || ext || why != sdrplay_api_Update_Ctrl_OverloadMsgAck)
        die("Update");
    atomic_fetch_add(&acks, 1);
    return sdrplay_api_Success;
}
