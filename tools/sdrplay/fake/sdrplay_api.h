/* TEST DOUBLE. This is NOT the SDRplay API header and is not copied from it.
 *
 * It holds only the names sdrplay_iq.c uses, written from memory, so that the program can be tested without the
 * API and without a receiver. Everything in it is "from memory, check against the installed header": the order
 * of the fields, the values of the constants and the types. The real program is never built with this file:
 * "make" uses the operator's installed header, and only "make fake" uses this one.
 * Exception: the hardware numbers 2, 4 and 7 (RSP2, RSPdx, RSPdxR2) were compared by the project's coordinator with
 * tested station code built on SDRplay's API guide 3.15, section 5.
 */
#ifndef FAKE_SDRPLAY_API_H
#define FAKE_SDRPLAY_API_H

#define FAKE_SDRPLAY_API 1
#define SDRPLAY_API_VERSION (float)(3.15)
#define SDRPLAY_MAX_DEVICES 16
#define SDRPLAY_MAX_SER_NO_LEN 64
#define SDRPLAY_RSP1_ID 1
#define SDRPLAY_RSP1A_ID 255
#define SDRPLAY_RSP2_ID 2
#define SDRPLAY_RSPduo_ID 3
#define SDRPLAY_RSPdx_ID 4
#define SDRPLAY_RSP1B_ID 6
#define SDRPLAY_RSPdxR2_ID 7

typedef void *HANDLE;

typedef enum {
    sdrplay_api_Success = 0, sdrplay_api_Fail = 1, sdrplay_api_InvalidParam = 2, sdrplay_api_OutOfRange = 3,
    sdrplay_api_ServiceNotResponding = 14, sdrplay_api_StopPending = 16
} sdrplay_api_ErrT;

typedef enum { sdrplay_api_Tuner_Neither = 0, sdrplay_api_Tuner_A = 1, sdrplay_api_Tuner_B = 2 } sdrplay_api_TunerSelectT;
typedef enum { sdrplay_api_RspDuoMode_Unknown = 0, sdrplay_api_RspDuoMode_Single_Tuner = 1 } sdrplay_api_RspDuoModeT;
typedef enum { sdrplay_api_BW_0_200 = 200, sdrplay_api_BW_0_300 = 300, sdrplay_api_BW_1_536 = 1536 } sdrplay_api_Bw_MHzT;
typedef enum { sdrplay_api_IF_Zero = 0, sdrplay_api_IF_1_620 = 1620 } sdrplay_api_If_kHzT;
typedef enum { sdrplay_api_EXTENDED_MIN_GR = 0, sdrplay_api_NORMAL_MIN_GR = 20 } sdrplay_api_MinGainReductionT;
typedef enum { sdrplay_api_AGC_DISABLE = 0, sdrplay_api_AGC_100HZ = 1, sdrplay_api_AGC_50HZ = 2 } sdrplay_api_AgcControlT;
typedef enum { sdrplay_api_Rsp2_ANTENNA_A = 5, sdrplay_api_Rsp2_ANTENNA_B = 6 } sdrplay_api_Rsp2_AntennaSelectT;
typedef enum { sdrplay_api_Rsp2_AMPORT_1 = 1, sdrplay_api_Rsp2_AMPORT_2 = 0 } sdrplay_api_Rsp2_AmPortSelectT;
typedef enum {
    sdrplay_api_RspDx_ANTENNA_A = 0, sdrplay_api_RspDx_ANTENNA_B = 1, sdrplay_api_RspDx_ANTENNA_C = 2
} sdrplay_api_RspDx_AntennaSelectT;
typedef enum { sdrplay_api_Update_None = 0, sdrplay_api_Update_Ctrl_OverloadMsgAck = 0x04000000 } sdrplay_api_ReasonForUpdateT;
typedef enum { sdrplay_api_Update_Ext1_None = 0 } sdrplay_api_ReasonForUpdateExtension1T;

typedef struct {
    char SerNo[SDRPLAY_MAX_SER_NO_LEN];
    unsigned char hwVer;
    sdrplay_api_TunerSelectT tuner;
    sdrplay_api_RspDuoModeT rspDuoMode;
    unsigned char valid;
    double rspDuoSampleFreq;
    HANDLE dev;
} sdrplay_api_DeviceT;

typedef struct { double fsHz; } sdrplay_api_FsFreqT;
typedef struct {
    unsigned char hdrEnable, biasTEnable;
    sdrplay_api_RspDx_AntennaSelectT antennaSel;
} sdrplay_api_RspDxParamsT;
typedef struct { sdrplay_api_FsFreqT fsFreq; sdrplay_api_RspDxParamsT rspDxParams; } sdrplay_api_DevParamsT;

typedef struct { int gRdB; unsigned char LNAstate; sdrplay_api_MinGainReductionT minGr; } sdrplay_api_GainT;
typedef struct { double rfHz; } sdrplay_api_RfFreqT;
typedef struct {
    sdrplay_api_Bw_MHzT bwType;
    sdrplay_api_If_kHzT ifType;
    sdrplay_api_GainT gain;
    sdrplay_api_RfFreqT rfFreq;
} sdrplay_api_TunerParamsT;
typedef struct { unsigned char DCenable, IQenable; } sdrplay_api_DcOffsetT;
typedef struct { unsigned char enable, decimationFactor, wideBandSignal; } sdrplay_api_DecimationT;
typedef struct { sdrplay_api_AgcControlT enable; } sdrplay_api_AgcT;
typedef struct {
    sdrplay_api_DcOffsetT dcOffset;
    sdrplay_api_DecimationT decimation;
    sdrplay_api_AgcT agc;
} sdrplay_api_ControlParamsT;
typedef struct {
    unsigned char biasTEnable;
    sdrplay_api_Rsp2_AmPortSelectT amPortSel;
    sdrplay_api_Rsp2_AntennaSelectT antennaSel;
} sdrplay_api_Rsp2TunerParamsT;
typedef struct {
    sdrplay_api_TunerParamsT tunerParams;
    sdrplay_api_ControlParamsT ctrlParams;
    sdrplay_api_Rsp2TunerParamsT rsp2TunerParams;
} sdrplay_api_RxChannelParamsT;
typedef struct {
    sdrplay_api_DevParamsT *devParams;
    sdrplay_api_RxChannelParamsT *rxChannelA, *rxChannelB;
} sdrplay_api_DeviceParamsT;

typedef struct {
    unsigned int firstSampleNum;
    int grChanged, rfChanged, fsChanged;
    unsigned int numSamples;
} sdrplay_api_StreamCbParamsT;
typedef enum {
    sdrplay_api_GainChange = 0, sdrplay_api_PowerOverloadChange = 1, sdrplay_api_DeviceRemoved = 2,
    sdrplay_api_RspDuoModeChange = 3
} sdrplay_api_EventT;
typedef enum { sdrplay_api_Overload_Detected = 0, sdrplay_api_Overload_Corrected = 1 } sdrplay_api_PowerOverloadCbEventIdT;
typedef struct { sdrplay_api_PowerOverloadCbEventIdT powerOverloadChangeType; } sdrplay_api_PowerOverloadCbParamT;
typedef union { sdrplay_api_PowerOverloadCbParamT powerOverloadParams; } sdrplay_api_EventParamsT;

typedef void (*sdrplay_api_StreamCallback_t)(short *xi, short *xq, sdrplay_api_StreamCbParamsT *params,
                                             unsigned int numSamples, unsigned int reset, void *cbContext);
typedef void (*sdrplay_api_EventCallback_t)(sdrplay_api_EventT eventId, sdrplay_api_TunerSelectT tuner,
                                            sdrplay_api_EventParamsT *params, void *cbContext);
typedef struct {
    sdrplay_api_StreamCallback_t StreamACbFn, StreamBCbFn;
    sdrplay_api_EventCallback_t EventCbFn;
} sdrplay_api_CallbackFnsT;

sdrplay_api_ErrT sdrplay_api_Open(void);
sdrplay_api_ErrT sdrplay_api_Close(void);
sdrplay_api_ErrT sdrplay_api_ApiVersion(float *apiVer);
sdrplay_api_ErrT sdrplay_api_LockDeviceApi(void);
sdrplay_api_ErrT sdrplay_api_UnlockDeviceApi(void);
sdrplay_api_ErrT sdrplay_api_GetDevices(sdrplay_api_DeviceT *devices, unsigned int *numDevs, unsigned int maxDevs);
sdrplay_api_ErrT sdrplay_api_SelectDevice(sdrplay_api_DeviceT *device);
sdrplay_api_ErrT sdrplay_api_ReleaseDevice(sdrplay_api_DeviceT *device);
const char *sdrplay_api_GetErrorString(sdrplay_api_ErrT err);
sdrplay_api_ErrT sdrplay_api_GetDeviceParams(HANDLE dev, sdrplay_api_DeviceParamsT **deviceParams);
sdrplay_api_ErrT sdrplay_api_Init(HANDLE dev, sdrplay_api_CallbackFnsT *callbackFns, void *cbContext);
sdrplay_api_ErrT sdrplay_api_Uninit(HANDLE dev);
sdrplay_api_ErrT sdrplay_api_Update(HANDLE dev, sdrplay_api_TunerSelectT tuner, sdrplay_api_ReasonForUpdateT reasonForUpdate,
                                    sdrplay_api_ReasonForUpdateExtension1T reasonForUpdateExt1);

#endif
