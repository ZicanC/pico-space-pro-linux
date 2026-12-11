/* xr-probe: minimal headless OpenXR client for the container-level runtime check of the PSL packages.
 *
 * instance (XR_MND_headless + XR_KHR_convert_timespec_time) -> HMD system -> headless session ->
 * wait for READY -> xrBeginSession -> every 20 ms xrLocateSpace(VIEW in LOCAL) at "now"
 * (CLOCK_MONOTONIC converted with xrConvertTimespecTimeToTimeKHR) -> print -> end session.
 *
 * usage: xr-probe [frames, default 30] [local|stage, default local]
 * exit 0 when at least half of the frames are ORIENTATION|POSITION VALID+TRACKED and the pose moves.
 * (Original code, no vendor or reverse-engineered content; built and run inside an ephemeral SDK container.)
 */
#define XR_USE_TIMESPEC 1
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <openxr/openxr.h>
#include <openxr/openxr_platform.h>

static XrInstance g_inst = XR_NULL_HANDLE;

static int check(XrResult r, const char *what)
{
    if (XR_SUCCEEDED(r))
        return 0;
    char buf[XR_MAX_RESULT_STRING_SIZE] = "?";
    if (g_inst != XR_NULL_HANDLE)
        xrResultToString(g_inst, r, buf);
    fprintf(stderr, "xr-probe: %s failed: %s (%d)\n", what, buf, (int)r);
    return 1;
}
#define CHK(call) do { if (check((call), #call)) return 1; } while (0)

static void sleep_ms(long ms)
{
    struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };
    nanosleep(&ts, NULL);
}

/* Poll events until the session reaches `want` (or timeout). */
static int wait_state(XrSession s, XrSessionState want, int timeout_ms)
{
    for (int waited = 0; waited <= timeout_ms; waited += 10) {
        XrEventDataBuffer ev = { XR_TYPE_EVENT_DATA_BUFFER };
        while (xrPollEvent(g_inst, &ev) == XR_SUCCESS) {
            if (ev.type == XR_TYPE_EVENT_DATA_SESSION_STATE_CHANGED) {
                const XrEventDataSessionStateChanged *sc = (const XrEventDataSessionStateChanged *)&ev;
                printf("session state -> %d\n", (int)sc->state);
                if (sc->session == s && sc->state == want)
                    return 0;
            }
            ev = (XrEventDataBuffer){ XR_TYPE_EVENT_DATA_BUFFER };
        }
        sleep_ms(10);
    }
    fprintf(stderr, "xr-probe: timed out waiting for session state %d\n", (int)want);
    return 1;
}

int main(int argc, char **argv)
{
    int frames = argc > 1 ? atoi(argv[1]) : 30;
    if (frames < 2)
        frames = 2;
    const int use_stage = argc > 2 && strcmp(argv[2], "stage") == 0;

    const char *exts[] = { XR_MND_HEADLESS_EXTENSION_NAME, XR_KHR_CONVERT_TIMESPEC_TIME_EXTENSION_NAME };
    XrInstanceCreateInfo ici = { XR_TYPE_INSTANCE_CREATE_INFO };
    snprintf(ici.applicationInfo.applicationName, sizeof ici.applicationInfo.applicationName, "xr-probe");
    ici.applicationInfo.applicationVersion = 1;
    ici.applicationInfo.apiVersion = XR_API_VERSION_1_0;
    ici.enabledExtensionCount = 2;
    ici.enabledExtensionNames = exts;
    CHK(xrCreateInstance(&ici, &g_inst));

    XrInstanceProperties ip = { XR_TYPE_INSTANCE_PROPERTIES };
    CHK(xrGetInstanceProperties(g_inst, &ip));
    printf("runtime: %s %u.%u.%u\n", ip.runtimeName, XR_VERSION_MAJOR(ip.runtimeVersion),
           XR_VERSION_MINOR(ip.runtimeVersion), XR_VERSION_PATCH(ip.runtimeVersion));

    PFN_xrConvertTimespecTimeToTimeKHR to_xr = NULL;
    CHK(xrGetInstanceProcAddr(g_inst, "xrConvertTimespecTimeToTimeKHR", (PFN_xrVoidFunction *)&to_xr));

    XrSystemGetInfo sgi = { XR_TYPE_SYSTEM_GET_INFO };
    sgi.formFactor = XR_FORM_FACTOR_HEAD_MOUNTED_DISPLAY;
    XrSystemId sys = XR_NULL_SYSTEM_ID;
    CHK(xrGetSystem(g_inst, &sgi, &sys));
    XrSystemProperties sp = { XR_TYPE_SYSTEM_PROPERTIES };
    CHK(xrGetSystemProperties(g_inst, sys, &sp));
    printf("system: %s (vendor 0x%x)\n", sp.systemName, sp.vendorId);

    XrSessionCreateInfo sci = { XR_TYPE_SESSION_CREATE_INFO };
    sci.systemId = sys;
    XrSession s = XR_NULL_HANDLE;
    CHK(xrCreateSession(g_inst, &sci, &s));

    XrReferenceSpaceCreateInfo rs = { XR_TYPE_REFERENCE_SPACE_CREATE_INFO };
    rs.poseInReferenceSpace.orientation.w = 1.0f;
    rs.referenceSpaceType = use_stage ? XR_REFERENCE_SPACE_TYPE_STAGE : XR_REFERENCE_SPACE_TYPE_LOCAL;
    printf("base space: %s\n", use_stage ? "STAGE" : "LOCAL");
    XrSpace local = XR_NULL_HANDLE, view = XR_NULL_HANDLE;
    CHK(xrCreateReferenceSpace(s, &rs, &local));
    rs.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_VIEW;
    CHK(xrCreateReferenceSpace(s, &rs, &view));

    if (wait_state(s, XR_SESSION_STATE_READY, 5000))
        return 1;
    XrSessionBeginInfo bi = { XR_TYPE_SESSION_BEGIN_INFO };
    bi.primaryViewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO;
    CHK(xrBeginSession(s, &bi));

    int tracked = 0;
    double first[7] = { 0 }, last[7] = { 0 }, ysum = 0;
    for (int i = 0; i < frames; i++) {
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        XrTime t = 0;
        CHK(to_xr(g_inst, &now, &t));
        XrSpaceLocation loc = { XR_TYPE_SPACE_LOCATION };
        CHK(xrLocateSpace(view, local, t, &loc));
        const XrPosef *p = &loc.pose;
        printf("pose %2d flags=0x%llx pos=(% .4f % .4f % .4f) q(xyzw)=(% .4f % .4f % .4f % .4f)\n", i,
               (unsigned long long)loc.locationFlags, p->position.x, p->position.y, p->position.z,
               p->orientation.x, p->orientation.y, p->orientation.z, p->orientation.w);
        if ((loc.locationFlags & 0xf) == 0xf) {
            double v[7] = { p->position.x, p->position.y, p->position.z, p->orientation.x,
                            p->orientation.y, p->orientation.z, p->orientation.w };
            if (tracked == 0)
                memcpy(first, v, sizeof v);
            memcpy(last, v, sizeof v);
            ysum += v[1];
            tracked++;
        }
        sleep_ms(20);
    }

    double moved = 0;
    for (int k = 0; k < 7; k++)
        moved = fmax(moved, fabs(last[k] - first[k]));
    printf("tracked %d/%d frames, mean height %.3f m, max component change %.5f\n", tracked, frames,
           tracked ? ysum / tracked : 0.0, moved);

    CHK(xrRequestExitSession(s));
    if (wait_state(s, XR_SESSION_STATE_STOPPING, 5000) == 0)
        CHK(xrEndSession(s));
    xrDestroySpace(view);
    xrDestroySpace(local);
    xrDestroySession(s);
    xrDestroyInstance(g_inst);

    int ok = tracked * 2 >= frames && moved > 1e-4;
    printf("xr-probe: %s\n", ok ? "OK" : "FAIL");
    return ok ? 0 : 1;
}
