/* psl-room-app - OpenXR test application for the virtual room.
 *
 * Reads the room file of a recording, and for every frame writes what it gets from OpenXR
 * (head pose, eye gaze, hand joints, controllers) plus the interaction events it derives
 * (gaze enter / leave, grab, release) as JSON Lines streams of a replay run:
 *
 *   obs_head.jsonl  obs_views.jsonl  obs_gaze.jsonl  obs_hands.jsonl  obs_controllers.jsonl
 *   events.jsonl  run.json
 *
 * `psl-sim seal` turns the directory into a run that `psl-sim compare` / `check` read.
 * Without --render the session is headless (XR_MND_headless): nothing is drawn and there is
 * no frame loop. With --render (needs a build with -DPSL_ROOM_APP_VULKAN) the application
 * draws the room through OpenXR: a Vulkan session (XR_KHR_vulkan_enable2), one projection
 * layer in STAGE space, each eye image ray-cast on the CPU by psl_roomrender.h and copied
 * into the swapchain. The object the gaze rests on gets a white frame, an object that is
 * held is drawn in its complementary colour. --shots writes the eye images it submitted.
 *
 * Simulation time comes from the pico_swan driver's simulation clock socket
 * (PICO_SWAN_SIM_CLOCK, see simulator/docs/backend-replay.md):
 *   frame-stepped  one "step" per frame before the poses are read; the frame's simulation
 *                  time is the one the step returns.
 *   realtime       simulation time = predicted display time - epoch of the back end.
 *
 * usage: psl-room-app --room <room.json> --out <dir> [--frames N] [--socket <path>]
 *                     [--runtime <libopenxr_monado.so>] [--frame-sleep-us N]
 *                     [--render [--eye-size WxH] [--shots <dir>] [--shot-every N] [--shot-frames A,B,..]
 *                               [--hold-frames A,B,.. --hold-dir <dir>]]
 * --eye-size: size of each eye image (default: the runtime's recommended size divided by 8,
 * 4, 2 or 1, the smallest that is still 320 pixels wide; the compositor scales the layer). --shot-every N: every N-th frame, both eyes, as
 * <dir>/shot-<frame>-L.ppm and -R.ppm (default dir: <out>/shots). --shot-frames: these frames
 * as well. --hold-frames: after submitting each of these frames the application stops and
 * submits nothing more until the file <hold-dir>/release-<frame> exists (it prints
 * "psl-room-app: holding frame <n>" first). While it waits the compositor keeps showing that
 * frame, so a screenshot of the display taken then belongs to exactly this frame; the
 * simulation clock must not move meanwhile, which is checked when the hold ends.
 * --frame-sleep-us makes every frame take longer on the host (to show that a frame-stepped
 * replay does not depend on how fast the host is).
 * The OpenXR runtime is loaded with dlopen: --runtime / PSL_XR_RUNTIME names a runtime
 * library (negotiated directly), otherwise the OpenXR loader libopenxr_loader.so.1 is used.
 */
#define _GNU_SOURCE
/* Two replays must give the same bytes whatever compiler and optimisation level built this
 * program: no fused multiply-add anywhere in this file (including the headers below). */
#if defined(__clang__)
#pragma clang fp contract(off)
#elif defined(__GNUC__)
#pragma GCC optimize("fp-contract=off")
#endif
#include <dlfcn.h>
#include <errno.h>
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define XR_USE_TIMESPEC
#ifdef PSL_ROOM_APP_VULKAN
#define XR_USE_GRAPHICS_API_VULKAN
#include <vulkan/vulkan.h>
#endif
#include <openxr/openxr.h>
#include <openxr/openxr_platform.h>
#include <openxr/openxr_loader_negotiation.h>

#define PSL_JSON_IMPLEMENTATION
#include "psl_json.h"
#define PSL_INTERACT_IMPLEMENTATION
#include "psl_interact.h"
#define PSL_ROOMRENDER_IMPLEMENTATION
#include "../render/psl_roomrender.h"

static void die(const char *fmt, ...) __attribute__((format(printf, 1, 2), noreturn));
static void die(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    fputs("psl-room-app: ", stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
    exit(1);
}

/* ---------------- OpenXR entry points (no link-time dependency) ---------------- */

#define XR_FUNCS(X) \
    X(xrEnumerateInstanceExtensionProperties) X(xrCreateInstance) X(xrDestroyInstance) X(xrGetSystem) \
    X(xrCreateSession) X(xrDestroySession) X(xrBeginSession) X(xrEndSession) X(xrRequestExitSession) \
    X(xrPollEvent) X(xrCreateReferenceSpace) X(xrCreateActionSpace) X(xrLocateSpace) X(xrLocateViews) \
    X(xrWaitFrame) \
    X(xrStringToPath) X(xrCreateActionSet) X(xrCreateAction) \
    X(xrSuggestInteractionProfileBindings) X(xrAttachSessionActionSets) X(xrSyncActions) \
    X(xrGetActionStateBoolean) X(xrGetActionStateFloat) X(xrGetActionStateVector2f) X(xrGetActionStatePose) \
    X(xrApplyHapticFeedback) X(xrResultToString)
#define X(name) static PFN_##name name##_;
XR_FUNCS(X)
#undef X
/* Only a rendering session needs these. */
#define XR_GFX_FUNCS(X) \
    X(xrEnumerateViewConfigurationViews) X(xrEnumerateSwapchainFormats) X(xrCreateSwapchain) \
    X(xrDestroySwapchain) X(xrEnumerateSwapchainImages) X(xrAcquireSwapchainImage) X(xrWaitSwapchainImage) \
    X(xrReleaseSwapchainImage) X(xrBeginFrame) X(xrEndFrame)
#define X(name) static PFN_##name name##_;
XR_GFX_FUNCS(X)
#undef X
static PFN_xrCreateHandTrackerEXT xrCreateHandTrackerEXT_;
static PFN_xrLocateHandJointsEXT xrLocateHandJointsEXT_;
static PFN_xrConvertTimeToTimespecTimeKHR xrConvertTimeToTimespecTimeKHR_;
static PFN_xrConvertTimespecTimeToTimeKHR xrConvertTimespecTimeToTimeKHR_;

static PFN_xrGetInstanceProcAddr g_gipa;

static void load_runtime(const char *runtime_lib)
{
    if (runtime_lib && *runtime_lib) {
        void *lib = dlopen(runtime_lib, RTLD_NOW | RTLD_GLOBAL);
        if (!lib)
            die("cannot load runtime %s: %s", runtime_lib, dlerror());
        PFN_xrNegotiateLoaderRuntimeInterface negotiate =
            (PFN_xrNegotiateLoaderRuntimeInterface)dlsym(lib, "xrNegotiateLoaderRuntimeInterface");
        if (!negotiate)
            die("%s is not an OpenXR runtime", runtime_lib);
        XrNegotiateLoaderInfo li = { XR_LOADER_INTERFACE_STRUCT_LOADER_INFO, XR_LOADER_INFO_STRUCT_VERSION,
                                     sizeof li, 1, XR_CURRENT_LOADER_RUNTIME_VERSION,
                                     XR_MAKE_VERSION(1, 0, 0), XR_CURRENT_API_VERSION };
        XrNegotiateRuntimeRequest rr = { XR_LOADER_INTERFACE_STRUCT_RUNTIME_REQUEST, XR_RUNTIME_INFO_STRUCT_VERSION,
                                         sizeof rr, 0, 0, NULL };
        if (XR_FAILED(negotiate(&li, &rr)) || !rr.getInstanceProcAddr)
            die("runtime negotiation failed");
        g_gipa = rr.getInstanceProcAddr;
    } else {
        void *lib = dlopen("libopenxr_loader.so.1", RTLD_NOW | RTLD_GLOBAL);
        if (!lib)
            die("no OpenXR loader (%s); pass --runtime <libopenxr_monado.so>", dlerror());
        g_gipa = (PFN_xrGetInstanceProcAddr)dlsym(lib, "xrGetInstanceProcAddr");
        if (!g_gipa)
            die("the OpenXR loader has no xrGetInstanceProcAddr");
    }
}

static void resolve(XrInstance inst, const char *name, PFN_xrVoidFunction *out, int required)
{
    if (XR_FAILED(g_gipa(inst, name, out)) || !*out) {
        *out = NULL;
        if (required)
            die("runtime has no %s", name);
    }
}

static const char *xr_str(XrInstance inst, XrResult r)
{
    static char buf[XR_MAX_RESULT_STRING_SIZE];
    if (!xrResultToString_ || XR_FAILED(xrResultToString_(inst, r, buf)))
        snprintf(buf, sizeof buf, "XrResult %d", (int)r);
    return buf;
}

static XrInstance g_inst;
#define CHECK_XR(call) do { XrResult r_ = (call); if (XR_FAILED(r_)) die("%s: %s", #call, xr_str(g_inst, r_)); } while (0)

/* ---------------- simulation clock client ---------------- */

struct simclock {
    int fd;
    int frame_mode;
    uint64_t interval_ns, frames, duration_ns;
    int64_t epoch_ns;
    char inputs[65];
};

static void sc_request(struct simclock *sc, const char *req, char *out, size_t cap)
{
    char line[64];
    int n = snprintf(line, sizeof line, "%s\n", req);
    if (send(sc->fd, line, (size_t)n, MSG_NOSIGNAL) != n)
        die("simulation clock: send failed: %s", strerror(errno));
    size_t len = 0;
    while (len < cap - 1) {
        ssize_t r = recv(sc->fd, out + len, 1, 0);
        if (r <= 0)
            die("simulation clock: connection closed");
        if (out[len] == '\n')
            break;
        len++;
    }
    out[len] = 0;
    if (!strncmp(out, "error", 5))
        die("simulation clock: %s", out);
}

static void sc_info(struct simclock *sc)
{
    char rsp[512], advance[16] = "";
    unsigned status = 99;
    unsigned long long interval = 0, frames = 0, duration = 0, frame = 0;
    long long sim_t = 0, epoch = 0;
    sc_request(sc, "info", rsp, sizeof rsp);
    if (sscanf(rsp, "info status=%u advance=%15s interval_ns=%llu frames=%llu duration_ns=%llu frame=%llu "
                    "sim_time_ns=%lld epoch_ns=%lld inputs=%64s",
               &status, advance, &interval, &frames, &duration, &frame, &sim_t, &epoch, sc->inputs) != 9 ||
        status != 0)
        die("simulation clock: unexpected answer: %s", rsp);
    sc->frame_mode = !strcmp(advance, "frame");
    sc->interval_ns = interval;
    sc->frames = frames;
    sc->duration_ns = duration;
    sc->epoch_ns = epoch;
}

static void sc_open(struct simclock *sc, const char *path)
{
    char dflt[256];
    if (!path || !*path) {
        const char *dir = getenv("XDG_RUNTIME_DIR");
        snprintf(dflt, sizeof dflt, "%s/pico_swan_simclock", dir && *dir ? dir : "/tmp");
        path = dflt;
    }
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    if (strlen(path) >= sizeof a.sun_path)
        die("socket path too long");
    strcpy(a.sun_path, path);
    sc->fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (sc->fd < 0 || connect(sc->fd, (struct sockaddr *)&a, sizeof a) != 0)
        die("cannot connect to the simulation clock at %s: %s (is PICO_SWAN_SIM_CLOCK set for the runtime?)", path,
            strerror(errno));
    sc_info(sc);
}

/* 0: frame is current; 1: the recording has ended. Realtime: the first step starts the clock. */
static int sc_step(struct simclock *sc, uint64_t *frame, int64_t *sim_t)
{
    char rsp[256];
    unsigned status = 99;
    unsigned long long f = 0;
    long long t = 0;
    sc_request(sc, "step", rsp, sizeof rsp);
    if (sscanf(rsp, "step status=%u frame=%llu sim_time_ns=%lld", &status, &f, &t) != 3 || status > 1)
        die("simulation clock: unexpected answer: %s%s", rsp,
            status == 3 ? " (a realtime replay can be played once per back end start)" : "");
    *frame = f;
    *sim_t = t;
    return (int)status;
}

/* ---------------- room ---------------- */

/* The scene the application draws: boxes are the furniture, then the objects in the order
 * of the interaction state (object i is box g_scene_first_object + i). */
static struct psl_rr_scene g_scene;
static int g_scene_first_object;

static void json_color(const struct psl_json *item, uint8_t out[3])
{
    double c[3];
    out[0] = out[1] = out[2] = 128;
    if (!psl_json_numbers(psl_json_get(item, "color"), c, 3))
        for (int i = 0; i < 3; i++)
            out[i] = (uint8_t)c[i];
}

static void load_room(const char *path, struct psl_interaction *it)
{
    struct psl_json *room = psl_json_load(path);
    const struct psl_json *fmt = psl_json_get(room, "format"), *ver = psl_json_get(room, "version");
    if (!room || !fmt || fmt->type != PSL_JSON_STRING || strcmp(fmt->string, "psl-room") || !ver || ver->number != 1)
        die("%s is not a psl-room version 1 file", path);
    psl_interaction_init(it);
    const struct psl_json *objects = psl_json_get(room, "objects"), *furniture = psl_json_get(room, "furniture");
    for (const struct psl_json *o = objects ? objects->child : NULL; o; o = o->next) {
        if (it->n_objects == PSL_MAX_OBJECTS)
            die("too many objects in the room");
        struct psl_object *x = &it->objects[it->n_objects++];
        const struct psl_json *id = psl_json_get(o, "id"), *pose = psl_json_get(o, "pose"), *g = psl_json_get(o, "grabbable");
        double size[3];
        if (!id || id->type != PSL_JSON_STRING || strlen(id->string) >= sizeof x->id || !g ||
            psl_json_numbers(psl_json_get(pose, "p"), x->pose.p, 3) || psl_json_numbers(psl_json_get(pose, "q"), x->pose.q, 4) ||
            psl_json_numbers(psl_json_get(o, "size"), size, 3))
            die("bad object in %s", path);
        strcpy(x->id, id->string);
        for (int i = 0; i < 3; i++)
            x->half[i] = size[i] / 2.0;
        x->grabbable = g->number != 0;
        x->held_by = -1;
    }
    for (const struct psl_json *f = furniture ? furniture->child : NULL; f; f = f->next) {
        if (it->n_furniture == PSL_MAX_FURNITURE)
            die("too much furniture in the room");
        struct psl_box *b = &it->furniture[it->n_furniture++];
        const struct psl_json *yaw = psl_json_get(f, "yaw");
        double size[3];
        if (!yaw || yaw->type != PSL_JSON_NUMBER || psl_json_numbers(psl_json_get(f, "center"), b->center, 3) ||
            psl_json_numbers(psl_json_get(f, "size"), size, 3))
            die("bad furniture in %s", path);
        for (int i = 0; i < 3; i++)
            b->half[i] = size[i] / 2.0;
        b->q[0] = 0.0; b->q[1] = sin(yaw->number / 2.0); b->q[2] = 0.0; b->q[3] = cos(yaw->number / 2.0);
        uint8_t color[3];
        json_color(f, color);
        psl_rr_add_box(&g_scene, b->center, size, b->q, color, 0);
    }
    g_scene_first_object = g_scene.n_boxes;
    for (int i = 0; i < it->n_objects; i++) {
        const struct psl_json *o = psl_json_at(objects, (size_t)i);
        const double size[3] = { it->objects[i].half[0] * 2.0, it->objects[i].half[1] * 2.0,
                                 it->objects[i].half[2] * 2.0 };
        uint8_t color[3];
        json_color(o, color);
        if (psl_rr_add_box(&g_scene, it->objects[i].pose.p, size, it->objects[i].pose.q, color, 1) < 0)
            die("too many boxes in the room");
    }
    const struct psl_json *planes = psl_json_get(room, "planes");
    for (const struct psl_json *pl = planes ? planes->child : NULL; pl; pl = pl->next) {
        const struct psl_json *kind = psl_json_get(pl, "kind");
        double center[3], normal[3], u[3], extent[2];
        uint8_t color[3];
        if (!kind || kind->type != PSL_JSON_STRING || psl_json_numbers(psl_json_get(pl, "center"), center, 3) ||
            psl_json_numbers(psl_json_get(pl, "normal"), normal, 3) || psl_json_numbers(psl_json_get(pl, "u"), u, 3) ||
            psl_json_numbers(psl_json_get(pl, "extent"), extent, 2))
            die("bad plane in %s", path);
        json_color(pl, color);
        psl_rr_add_plane(&g_scene, center, normal, u, extent, color,
                         !strcmp(kind->string, "floor") ? PSL_RR_CHECKER : !strcmp(kind->string, "wall") ? PSL_RR_STRIPES
                                                                                                    : PSL_RR_FLAT);
    }
    if (it->n_objects == 0)
        die("%s has no objects", path);
    psl_json_free(room);
}

/* ---------------- output ---------------- */

static FILE *open_out(const char *dir, const char *name)
{
    char path[1024];
    snprintf(path, sizeof path, "%s/%s", dir, name);
    FILE *f = fopen(path, "w");
    if (!f)
        die("cannot write %s: %s", path, strerror(errno));
    return f;
}

/* Values that came through OpenXR are floats: 9 significant digits print them exactly. */
static void put_vec(FILE *f, const char *key, const double *v, int n, int digits)
{
    fprintf(f, "\"%s\":[", key);
    for (int i = 0; i < n; i++)
        fprintf(f, "%s%.*g", i ? "," : "", digits, v[i]);
    fputc(']', f);
}

static void pose_from_xr(const XrPosef *x, struct psl_pose *p)
{
    p->p[0] = x->position.x; p->p[1] = x->position.y; p->p[2] = x->position.z;
    p->q[0] = x->orientation.x; p->q[1] = x->orientation.y; p->q[2] = x->orientation.z; p->q[3] = x->orientation.w;
}

static int pose_valid(XrSpaceLocationFlags flags)
{
    return (flags & XR_SPACE_LOCATION_POSITION_VALID_BIT) && (flags & XR_SPACE_LOCATION_ORIENTATION_VALID_BIT);
}

/* The runtime keeps a head pose "valid" when position tracking is lost (it falls back to a
 * position that is valid but not tracked). For the head, lost tracking is what counts. */
static int pose_tracked(XrSpaceLocationFlags flags)
{
    return pose_valid(flags) && (flags & XR_SPACE_LOCATION_POSITION_TRACKED_BIT) &&
           (flags & XR_SPACE_LOCATION_ORIENTATION_TRACKED_BIT);
}

/* ---------------- actions ---------------- */

enum { B_PRIMARY, B_SECONDARY, B_MENU, B_SYSTEM, B_THUMBSTICK, B_PRIMARY_TOUCH, B_SECONDARY_TOUCH, B_TRIGGER_TOUCH,
       B_THUMBSTICK_TOUCH, B_COUNT };
static const char *const button_names[B_COUNT] = { "primary", "secondary", "menu", "system", "thumbstick",
                                                   "primary_touch", "secondary_touch", "trigger_touch",
                                                   "thumbstick_touch" };
/* Binding of each button on the PICO 4 controller profile, left and right ("" = not on that hand). */
static const char *const button_paths[B_COUNT][2] = {
    { "input/x/click", "input/a/click" },         { "input/y/click", "input/b/click" },
    { "input/menu/click", "" },                   { "", "" },   /* system: left to the runtime */
    { "input/thumbstick/click", "input/thumbstick/click" }, { "input/x/touch", "input/a/touch" },
    { "input/y/touch", "input/b/touch" },         { "input/trigger/touch", "input/trigger/touch" },
    { "input/thumbstick/touch", "input/thumbstick/touch" },
};

struct app {
    XrSession session;
    XrSpace stage, view;
    XrActionSet set;
    XrPath hand_path[2];
    XrAction grip, aim, trigger, squeeze, stick, haptic, button[B_COUNT], gaze;
    XrSpace grip_space[2], aim_space[2], gaze_space;
    XrHandTrackerEXT hand_tracker[2];
    int have_hands, have_gaze, have_ctrl, have_timespec;
};

static XrPath path_of(const char *s)
{
    XrPath p;
    CHECK_XR(xrStringToPath_(g_inst, s, &p));
    return p;
}

static XrAction make_action(struct app *a, const char *name, XrActionType type, int per_hand)
{
    XrActionCreateInfo ci = { .type = XR_TYPE_ACTION_CREATE_INFO, .actionType = type };
    snprintf(ci.actionName, sizeof ci.actionName, "%s", name);
    snprintf(ci.localizedActionName, sizeof ci.localizedActionName, "%s", name);
    if (per_hand) {
        ci.countSubactionPaths = 2;
        ci.subactionPaths = a->hand_path;
    }
    XrAction act;
    CHECK_XR(xrCreateAction_(a->set, &ci, &act));
    return act;
}

static void setup_actions(struct app *a)
{
    XrActionSetCreateInfo si = { .type = XR_TYPE_ACTION_SET_CREATE_INFO };
    snprintf(si.actionSetName, sizeof si.actionSetName, "room");
    snprintf(si.localizedActionSetName, sizeof si.localizedActionSetName, "Room");
    CHECK_XR(xrCreateActionSet_(g_inst, &si, &a->set));
    a->hand_path[0] = path_of("/user/hand/left");
    a->hand_path[1] = path_of("/user/hand/right");
    static const char *const hands[2] = { "/user/hand/left", "/user/hand/right" };

    if (a->have_ctrl) {
        a->grip = make_action(a, "grip_pose", XR_ACTION_TYPE_POSE_INPUT, 1);
        a->aim = make_action(a, "aim_pose", XR_ACTION_TYPE_POSE_INPUT, 1);
        a->trigger = make_action(a, "trigger", XR_ACTION_TYPE_FLOAT_INPUT, 1);
        a->squeeze = make_action(a, "squeeze", XR_ACTION_TYPE_FLOAT_INPUT, 1);
        a->stick = make_action(a, "thumbstick", XR_ACTION_TYPE_VECTOR2F_INPUT, 1);
        a->haptic = make_action(a, "haptic", XR_ACTION_TYPE_VIBRATION_OUTPUT, 1);
        XrActionSuggestedBinding b[64];
        uint32_t n = 0;
        char buf[128];
#define BIND(action, hand, sub) do { snprintf(buf, sizeof buf, "%s/%s", hands[hand], sub); \
                                     b[n++] = (XrActionSuggestedBinding){ action, path_of(buf) }; } while (0)
        for (int h = 0; h < 2; h++) {
            BIND(a->grip, h, "input/grip/pose");
            BIND(a->aim, h, "input/aim/pose");
            BIND(a->trigger, h, "input/trigger/value");
            BIND(a->squeeze, h, "input/squeeze/value");
            BIND(a->stick, h, "input/thumbstick");
            BIND(a->haptic, h, "output/haptic");
        }
        for (int i = 0; i < B_COUNT; i++) {
            char name[40];
            snprintf(name, sizeof name, "button_%s", button_names[i]);
            a->button[i] = make_action(a, name, XR_ACTION_TYPE_BOOLEAN_INPUT, 1);
            for (int h = 0; h < 2; h++)
                if (button_paths[i][h][0])
                    BIND(a->button[i], h, button_paths[i][h]);
        }
#undef BIND
        XrInteractionProfileSuggestedBinding sb = { .type = XR_TYPE_INTERACTION_PROFILE_SUGGESTED_BINDING,
            .interactionProfile = path_of("/interaction_profiles/bytedance/pico4_controller"),
            .countSuggestedBindings = n, .suggestedBindings = b };
        CHECK_XR(xrSuggestInteractionProfileBindings_(g_inst, &sb));
    }
    if (a->have_gaze) {
        a->gaze = make_action(a, "gaze", XR_ACTION_TYPE_POSE_INPUT, 0);
        XrActionSuggestedBinding b = { a->gaze, path_of("/user/eyes_ext/input/gaze_ext/pose") };
        XrInteractionProfileSuggestedBinding sb = { .type = XR_TYPE_INTERACTION_PROFILE_SUGGESTED_BINDING,
            .interactionProfile = path_of("/interaction_profiles/ext/eye_gaze_interaction"),
            .countSuggestedBindings = 1, .suggestedBindings = &b };
        CHECK_XR(xrSuggestInteractionProfileBindings_(g_inst, &sb));
    }
    XrSessionActionSetsAttachInfo ai = { .type = XR_TYPE_SESSION_ACTION_SETS_ATTACH_INFO, .countActionSets = 1,
                                         .actionSets = &a->set };
    CHECK_XR(xrAttachSessionActionSets_(a->session, &ai));

    const XrPosef ident = { { 0, 0, 0, 1 }, { 0, 0, 0 } };
    for (int h = 0; a->have_ctrl && h < 2; h++) {
        XrActionSpaceCreateInfo ci = { .type = XR_TYPE_ACTION_SPACE_CREATE_INFO, .action = a->grip,
                                       .subactionPath = a->hand_path[h], .poseInActionSpace = ident };
        CHECK_XR(xrCreateActionSpace_(a->session, &ci, &a->grip_space[h]));
        ci.action = a->aim;
        CHECK_XR(xrCreateActionSpace_(a->session, &ci, &a->aim_space[h]));
    }
    if (a->have_gaze) {
        XrActionSpaceCreateInfo ci = { .type = XR_TYPE_ACTION_SPACE_CREATE_INFO, .action = a->gaze,
                                       .poseInActionSpace = ident };
        CHECK_XR(xrCreateActionSpace_(a->session, &ci, &a->gaze_space));
    }
    for (int h = 0; a->have_hands && h < 2; h++) {
        XrHandTrackerCreateInfoEXT ci = { .type = XR_TYPE_HAND_TRACKER_CREATE_INFO_EXT,
                                          .hand = h ? XR_HAND_RIGHT_EXT : XR_HAND_LEFT_EXT,
                                          .handJointSet = XR_HAND_JOINT_SET_DEFAULT_EXT };
        CHECK_XR(xrCreateHandTrackerEXT_(a->session, &ci, &a->hand_tracker[h]));
    }
}

/* ---------------- session ---------------- */

static XrSessionState g_state = XR_SESSION_STATE_UNKNOWN;
static int g_running, g_exit;

static void poll_events(struct app *a)
{
    XrEventDataBuffer ev = { .type = XR_TYPE_EVENT_DATA_BUFFER };
    while (xrPollEvent_(g_inst, &ev) == XR_SUCCESS) {
        if (ev.type == XR_TYPE_EVENT_DATA_SESSION_STATE_CHANGED) {
            g_state = ((XrEventDataSessionStateChanged *)&ev)->state;
            if (g_state == XR_SESSION_STATE_READY) {
                XrSessionBeginInfo bi = { .type = XR_TYPE_SESSION_BEGIN_INFO,
                                          .primaryViewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO };
                CHECK_XR(xrBeginSession_(a->session, &bi));
                g_running = 1;
            } else if (g_state == XR_SESSION_STATE_STOPPING) {
                CHECK_XR(xrEndSession_(a->session));
                g_running = 0;
            } else if (g_state == XR_SESSION_STATE_EXITING || g_state == XR_SESSION_STATE_LOSS_PENDING) {
                g_exit = 1;
            }
        } else if (ev.type == XR_TYPE_EVENT_DATA_INSTANCE_LOSS_PENDING) {
            g_exit = 1;
        }
        ev = (XrEventDataBuffer){ .type = XR_TYPE_EVENT_DATA_BUFFER };
    }
}

#ifdef PSL_ROOM_APP_VULKAN
#include "psl_xr_vk.h"
static struct gfx g_gfx;
#endif
static int g_render;                    /* --render: a Vulkan session with a real frame loop */
static int g_should_render;

/* A headless session has no compositor and therefore no frame loop: Monado's xrWaitFrame
 * returns at once without a display time and xrBeginFrame is refused. The "frame" is then
 * just one pass of the loop, and poses are asked for the current time. (In frame-stepped
 * mode the driver ignores the time anyway.) A rendering session runs the usual
 * xrWaitFrame / xrBeginFrame / xrEndFrame loop and uses the predicted display time. */
static XrTime frame_begin(struct app *a)
{
    XrFrameState fs = { .type = XR_TYPE_FRAME_STATE };
    CHECK_XR(xrWaitFrame_(a->session, NULL, &fs));
    if (g_render) {
        CHECK_XR(xrBeginFrame_(a->session, NULL));
        g_should_render = fs.shouldRender != 0;
        return fs.predictedDisplayTime;
    }
    struct timespec ts;
    XrTime now;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    CHECK_XR(xrConvertTimespecTimeToTimeKHR_(g_inst, &ts, &now));
    return now;
}

/* layer: the projection layer of this frame, or NULL to submit none. */
static void frame_end(struct app *a, XrTime t, const XrCompositionLayerProjection *layer)
{
    if (!g_render)
        return;
    const XrCompositionLayerBaseHeader *layers[1] = { (const XrCompositionLayerBaseHeader *)layer };
    XrFrameEndInfo ei = { .type = XR_TYPE_FRAME_END_INFO, .displayTime = t,
                          .environmentBlendMode = XR_ENVIRONMENT_BLEND_MODE_OPAQUE,
                          .layerCount = layer ? 1u : 0u, .layers = layers };
    CHECK_XR(xrEndFrame_(a->session, &ei));
}

static int in_list(const char *list, unsigned long long n)
{
    while (list && *list) {
        char *end;
        const unsigned long long v = strtoull(list, &end, 10);
        if (end == list)
            break;
        if (v == n)
            return 1;
        list = *end == ',' ? end + 1 : end;
    }
    return 0;
}

static void write_ppm(const char *dir, unsigned long long frame, int eye, const uint8_t *rgb, uint32_t w, uint32_t h)
{
    char path[1100];
    snprintf(path, sizeof path, "%s/shot-%06llu-%c.ppm", dir, frame, eye ? 'R' : 'L');
    FILE *f = fopen(path, "wb");
    if (!f || fprintf(f, "P6\n%u %u\n255\n", w, h) < 0 || fwrite(rgb, 3, (size_t)w * h, f) != (size_t)w * h ||
        fclose(f) != 0)
        die("cannot write %s: %s", path, strerror(errno));
}

int main(int argc, char **argv)
{
    const char *room_path = NULL, *out_dir = NULL, *socket_path = NULL, *runtime = getenv("PSL_XR_RUNTIME");
    long max_frames = 0;
    long frame_sleep_us = 0, shot_every = 0;
    unsigned eye_w = 0, eye_h = 0;
    const char *shots_dir = NULL, *shot_frames = NULL, *hold_frames = NULL, *hold_dir = NULL;
    char shots_default[1040];
    double held_s = 0.0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--room") && i + 1 < argc) room_path = argv[++i];
        else if (!strcmp(argv[i], "--out") && i + 1 < argc) out_dir = argv[++i];
        else if (!strcmp(argv[i], "--socket") && i + 1 < argc) socket_path = argv[++i];
        else if (!strcmp(argv[i], "--runtime") && i + 1 < argc) runtime = argv[++i];
        else if (!strcmp(argv[i], "--frames") && i + 1 < argc) max_frames = atol(argv[++i]);
        else if (!strcmp(argv[i], "--frame-sleep-us") && i + 1 < argc) frame_sleep_us = atol(argv[++i]);
        else if (!strcmp(argv[i], "--render")) g_render = 1;
        else if (!strcmp(argv[i], "--eye-size") && i + 1 < argc && sscanf(argv[i + 1], "%ux%u", &eye_w, &eye_h) == 2) i++;
        else if (!strcmp(argv[i], "--shots") && i + 1 < argc) shots_dir = argv[++i];
        else if (!strcmp(argv[i], "--shot-every") && i + 1 < argc) shot_every = atol(argv[++i]);
        else if (!strcmp(argv[i], "--shot-frames") && i + 1 < argc) shot_frames = argv[++i];
        else if (!strcmp(argv[i], "--hold-frames") && i + 1 < argc) hold_frames = argv[++i];
        else if (!strcmp(argv[i], "--hold-dir") && i + 1 < argc) hold_dir = argv[++i];
        else die("usage: psl-room-app --room <room.json> --out <dir> [--frames N] [--socket <path>] "
                 "[--runtime <lib>] [--frame-sleep-us N] [--render [--eye-size WxH] [--shots <dir>] "
                 "[--shot-every N] [--shot-frames A,B,..] [--hold-frames A,B,.. --hold-dir <dir>]]");
    }
    if (!room_path || !out_dir)
        die("--room and --out are required");
#ifndef PSL_ROOM_APP_VULKAN
    if (g_render)
        die("this build has no rendering path (build with -DPSL_ROOM_APP_VULKAN and link libvulkan)");
#endif
    if (!g_render && (shot_every || shots_dir || eye_w || shot_frames || hold_frames))
        die("--eye-size, --shots, --shot-every, --shot-frames and --hold-frames need --render");
    if ((hold_frames != NULL) != (hold_dir != NULL))
        die("--hold-frames and --hold-dir go together");
    setvbuf(stdout, NULL, _IOLBF, 0);

    static struct psl_interaction it;
    load_room(room_path, &it);
    mkdir(out_dir, 0777);

    /* Instance with the extensions the runtime has. */
    load_runtime(runtime);
    PFN_xrVoidFunction fn;
#define X(name) resolve(XR_NULL_HANDLE, #name, &fn, 0); name##_ = (PFN_##name)fn;
    X(xrEnumerateInstanceExtensionProperties) X(xrCreateInstance)
#undef X
    if (!xrEnumerateInstanceExtensionProperties_ || !xrCreateInstance_)
        die("runtime has no xrCreateInstance");
    uint32_t n_ext = 0;
    CHECK_XR(xrEnumerateInstanceExtensionProperties_(NULL, 0, &n_ext, NULL));
    XrExtensionProperties *props = calloc(n_ext ? n_ext : 1, sizeof *props);
    for (uint32_t i = 0; i < n_ext; i++)
        props[i].type = XR_TYPE_EXTENSION_PROPERTIES;
    CHECK_XR(xrEnumerateInstanceExtensionProperties_(NULL, n_ext, &n_ext, props));
    static const char *wanted[] = { XR_MND_HEADLESS_EXTENSION_NAME, XR_EXT_HAND_TRACKING_EXTENSION_NAME,
                                          XR_EXT_EYE_GAZE_INTERACTION_EXTENSION_NAME,
                                          XR_BD_CONTROLLER_INTERACTION_EXTENSION_NAME,
                                          XR_KHR_CONVERT_TIMESPEC_TIME_EXTENSION_NAME };
    if (g_render)
        wanted[0] = "XR_KHR_vulkan_enable2";
    const char *enabled[5];
    int have[5] = { 0 };
    uint32_t n_enabled = 0;
    for (int w = 0; w < 5; w++)
        for (uint32_t i = 0; i < n_ext; i++)
            if (!strcmp(props[i].extensionName, wanted[w])) {
                have[w] = 1;
                enabled[n_enabled++] = wanted[w];
                break;
            }
    free(props);
    if (!have[0])
        die("the runtime has no %s", wanted[0]);
    XrInstanceCreateInfo ici = { .type = XR_TYPE_INSTANCE_CREATE_INFO, .enabledExtensionCount = n_enabled,
                                 .enabledExtensionNames = enabled };
    snprintf(ici.applicationInfo.applicationName, sizeof ici.applicationInfo.applicationName, "psl-room-app");
    ici.applicationInfo.applicationVersion = 1;
    ici.applicationInfo.apiVersion = XR_MAKE_VERSION(1, 0, 0);
    CHECK_XR(xrCreateInstance_(&ici, &g_inst));
#define X(name) resolve(g_inst, #name, &fn, 1); name##_ = (PFN_##name)fn;
    XR_FUNCS(X)
#undef X
    static struct app a;
    a.have_hands = have[1];
    a.have_gaze = have[2];
    a.have_ctrl = have[3];
    a.have_timespec = have[4];
    if (a.have_hands) {
        resolve(g_inst, "xrCreateHandTrackerEXT", &fn, 1); xrCreateHandTrackerEXT_ = (PFN_xrCreateHandTrackerEXT)fn;
        resolve(g_inst, "xrLocateHandJointsEXT", &fn, 1); xrLocateHandJointsEXT_ = (PFN_xrLocateHandJointsEXT)fn;
    }
    if (a.have_timespec) {
        resolve(g_inst, "xrConvertTimeToTimespecTimeKHR", &fn, 1);
        xrConvertTimeToTimespecTimeKHR_ = (PFN_xrConvertTimeToTimespecTimeKHR)fn;
        resolve(g_inst, "xrConvertTimespecTimeToTimeKHR", &fn, 1);
        xrConvertTimespecTimeToTimeKHR_ = (PFN_xrConvertTimespecTimeToTimeKHR)fn;
    } else {
        die("the runtime has no XR_KHR_convert_timespec_time (needed without a frame loop)");
    }

    XrSystemGetInfo sgi = { .type = XR_TYPE_SYSTEM_GET_INFO, .formFactor = XR_FORM_FACTOR_HEAD_MOUNTED_DISPLAY };
    XrSystemId system;
    CHECK_XR(xrGetSystem_(g_inst, &sgi, &system));
    XrSessionCreateInfo sci = { .type = XR_TYPE_SESSION_CREATE_INFO, .systemId = system };
#ifdef PSL_ROOM_APP_VULKAN
    XrGraphicsBindingVulkan2KHR binding;
    if (g_render) {
#define X(name) resolve(g_inst, #name, &fn, 1); name##_ = (PFN_##name)fn;
        XR_GFX_FUNCS(X)
#undef X
        gfx_init(&g_gfx, g_inst, system, &binding);
        sci.next = &binding;
    }
#endif
    CHECK_XR(xrCreateSession_(g_inst, &sci, &a.session));
#ifdef PSL_ROOM_APP_VULKAN
    if (g_render) {
        XrViewConfigurationView vcv[2] = { { .type = XR_TYPE_VIEW_CONFIGURATION_VIEW },
                                           { .type = XR_TYPE_VIEW_CONFIGURATION_VIEW } };
        uint32_t nv = 0;
        CHECK_XR(xrEnumerateViewConfigurationViews_(g_inst, system, XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO, 2, &nv,
                                                    vcv));
        if (nv != 2)
            die("expected 2 views, got %u", nv);
        if (!eye_w) {
            /* The recommended size divided by 8, 4, 2 or 1: the smallest that is still 320 wide. */
            uint32_t div = 8;
            while (div > 1 && vcv[0].recommendedImageRectWidth / div < 320)
                div /= 2;
            eye_w = vcv[0].recommendedImageRectWidth / div;
            eye_h = vcv[0].recommendedImageRectHeight / div;
        }
        if (eye_w < 16 || eye_h < 16 || eye_w > vcv[0].maxImageRectWidth || eye_h > vcv[0].maxImageRectHeight)
            die("eye image size %ux%u is not usable (recommended %ux%u)", eye_w, eye_h,
                vcv[0].recommendedImageRectWidth, vcv[0].recommendedImageRectHeight);
        gfx_swapchains(&g_gfx, a.session, eye_w, eye_h);
        if (shot_every > 0 || shot_frames || hold_frames) {
            if (!shots_dir) {
                snprintf(shots_default, sizeof shots_default, "%s/shots", out_dir);
                shots_dir = shots_default;
            }
            mkdir(shots_dir, 0777);
        }
        printf("psl-room-app: rendering %ux%u per eye (recommended %ux%u), format %lld, Vulkan device \"%s\"\n", eye_w,
               eye_h, vcv[0].recommendedImageRectWidth, vcv[0].recommendedImageRectHeight, (long long)g_gfx.format,
               g_gfx.device_name);
    }
#endif
    XrReferenceSpaceCreateInfo rci = { .type = XR_TYPE_REFERENCE_SPACE_CREATE_INFO,
                                       .referenceSpaceType = XR_REFERENCE_SPACE_TYPE_STAGE,
                                       .poseInReferenceSpace = { { 0, 0, 0, 1 }, { 0, 0, 0 } } };
    CHECK_XR(xrCreateReferenceSpace_(a.session, &rci, &a.stage));
    rci.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_VIEW;
    CHECK_XR(xrCreateReferenceSpace_(a.session, &rci, &a.view));
    setup_actions(&a);

    /* The clock is asked after the session exists: the runtime service creates the driver
     * (and with it the socket) when the first client connects. */
    struct simclock sc = { .fd = -1 };
    sc_open(&sc, socket_path);

    /* Frames without a step until the session is focused: they do not move simulation time. */
    for (int i = 0; i < 2000 && g_state != XR_SESSION_STATE_FOCUSED && !g_exit; i++) {
        poll_events(&a);
        if (g_running)
            frame_end(&a, frame_begin(&a), NULL);
        else
            usleep(5000);
    }
    if (g_state != XR_SESSION_STATE_FOCUSED)
        die("session did not reach the focused state");

    FILE *f_head = open_out(out_dir, "obs_head.jsonl"), *f_gaze = open_out(out_dir, "obs_gaze.jsonl");
    FILE *f_views = open_out(out_dir, "obs_views.jsonl");
    FILE *f_hands = open_out(out_dir, "obs_hands.jsonl"), *f_ctrl = open_out(out_dir, "obs_controllers.jsonl");
    FILE *f_events = open_out(out_dir, "events.jsonl");
    uint64_t frames = 0, n_events = 0;
    int64_t last_t = 0;
    if (!sc.frame_mode) {
        /* Realtime: say "go" now that everything is set up, then learn where time 0 is. */
        uint64_t f0;
        int64_t t0_sim;
        sc_step(&sc, &f0, &t0_sim);
        sc_info(&sc);
        if (!sc.epoch_ns)
            die("the realtime back end did not start its clock");
    }
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);

    while (!g_exit && (max_frames <= 0 || (long)frames < max_frames)) {
        uint64_t frame = frames + 1;
        int64_t sim_t = 0;
        if (sc.frame_mode && sc_step(&sc, &frame, &sim_t) != 0)
            break;                          /* the recording has ended */
        poll_events(&a);
        if (!g_running)
            break;
        if (frame_sleep_us > 0)
            usleep((useconds_t)frame_sleep_us);
        const XrTime xt = frame_begin(&a);
        if (!sc.frame_mode) {
            struct timespec ts;
            CHECK_XR(xrConvertTimeToTimespecTimeKHR_(g_inst, xt, &ts));
            sim_t = (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec - sc.epoch_ns;
            if (sim_t < 0)
                sim_t = 0;
            if (sim_t > (int64_t)sc.duration_ns) {
                frame_end(&a, xt, NULL);
                break;
            }
        }
        XrActiveActionSet as = { a.set, XR_NULL_PATH };
        XrActionsSyncInfo syi = { .type = XR_TYPE_ACTIONS_SYNC_INFO, .countActiveActionSets = 1, .activeActionSets = &as };
        CHECK_XR(xrSyncActions_(a.session, &syi));

        /* head */
        XrSpaceLocation loc = { .type = XR_TYPE_SPACE_LOCATION };
        CHECK_XR(xrLocateSpace_(a.view, a.stage, xt, &loc));
        struct psl_pose head = { { 0, 0, 0 }, { 0, 0, 0, 1 } };
        const int head_ok = pose_tracked(loc.locationFlags);
        if (head_ok)
            pose_from_xr(&loc.pose, &head);
        fprintf(f_head, "{\"t\":%lld,\"frame\":%llu,\"valid\":%s,", (long long)sim_t, (unsigned long long)frame,
                head_ok ? "true" : "false");
        put_vec(f_head, "p", head.p, 3, 9);
        fputc(',', f_head);
        put_vec(f_head, "q", head.q, 4, 9);
        fputs("}\n", f_head);

        /* views: the two eyes relative to the headset; their distance is the IPD in use */
        XrView views[2] = { { .type = XR_TYPE_VIEW }, { .type = XR_TYPE_VIEW } };
        XrViewState vs = { .type = XR_TYPE_VIEW_STATE };
        XrViewLocateInfo vli = { .type = XR_TYPE_VIEW_LOCATE_INFO,
                                 .viewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO,
                                 .displayTime = xt, .space = a.view };
        uint32_t n_views = 0;
        CHECK_XR(xrLocateViews_(a.session, &vli, &vs, 2, &n_views, views));
        const int views_ok = n_views == 2 && (vs.viewStateFlags & XR_VIEW_STATE_POSITION_VALID_BIT) &&
                             (vs.viewStateFlags & XR_VIEW_STATE_ORIENTATION_VALID_BIT);
        double ipd = -1.0, ipd_raw = 0.0;
        if (views_ok) {
            const double dx = (double)views[1].pose.position.x - (double)views[0].pose.position.x;
            const double dy = (double)views[1].pose.position.y - (double)views[0].pose.position.y;
            const double dz = (double)views[1].pose.position.z - (double)views[0].pose.position.z;
            ipd_raw = sqrt(dx * dx + dy * dy + dz * dz);
            ipd = floor(ipd_raw * 10000.0 + 0.5) / 10000.0;     /* rounded to 0.1 mm for the event */
        }
        /* The same two views in the room (STAGE): what the picture is drawn from. */
        XrView stage_views[2] = { { .type = XR_TYPE_VIEW }, { .type = XR_TYPE_VIEW } };
        XrViewState svs = { .type = XR_TYPE_VIEW_STATE };
        vli.space = a.stage;
        CHECK_XR(xrLocateViews_(a.session, &vli, &svs, 2, &n_views, stage_views));
        fprintf(f_views, "{\"t\":%lld,\"frame\":%llu,\"valid\":%s,\"ipd\":%.9g", (long long)sim_t,
                (unsigned long long)frame, views_ok ? "true" : "false", ipd_raw);
        for (int v = 0; views_ok && v < 2; v++) {
            struct psl_pose p, sp;
            pose_from_xr(&views[v].pose, &p);
            pose_from_xr(&stage_views[v].pose, &sp);
            fprintf(f_views, ",\"%s\":{", v ? "right" : "left");
            put_vec(f_views, "p", p.p, 3, 9);
            fputc(',', f_views);
            put_vec(f_views, "q", p.q, 4, 9);
            fputc(',', f_views);
            put_vec(f_views, "sp", sp.p, 3, 9);
            fputc(',', f_views);
            put_vec(f_views, "sq", sp.q, 4, 9);
            fprintf(f_views, ",\"fov\":[%.9g,%.9g,%.9g,%.9g]}", (double)views[v].fov.angleLeft,
                    (double)views[v].fov.angleRight, (double)views[v].fov.angleUp, (double)views[v].fov.angleDown);
        }
        fputs("}\n", f_views);

        /* gaze: direction in the headset frame for the record, ray in the room frame for hits */
        int gaze_ok = 0;
        double gaze_origin[3] = { 0, 0, 0 }, gaze_dir[3] = { 0, 0, -1 }, gaze_head[3] = { 0, 0, -1 };
        if (a.have_gaze) {
            static const double fwd[3] = { 0, 0, -1 };
            struct psl_pose g;
            XrSpaceLocation gl = { .type = XR_TYPE_SPACE_LOCATION };
            CHECK_XR(xrLocateSpace_(a.gaze_space, a.stage, xt, &gl));
            if (pose_valid(gl.locationFlags) && head_ok) {
                pose_from_xr(&gl.pose, &g);
                memcpy(gaze_origin, g.p, sizeof gaze_origin);
                psl_qrot(g.q, fwd, gaze_dir);
                gl = (XrSpaceLocation){ .type = XR_TYPE_SPACE_LOCATION };
                CHECK_XR(xrLocateSpace_(a.gaze_space, a.view, xt, &gl));
                if (pose_valid(gl.locationFlags)) {
                    pose_from_xr(&gl.pose, &g);
                    psl_qrot(g.q, fwd, gaze_head);
                    gaze_ok = 1;
                }
            }
        }
        fprintf(f_gaze, "{\"t\":%lld,\"frame\":%llu,\"valid\":%s,", (long long)sim_t, (unsigned long long)frame,
                gaze_ok ? "true" : "false");
        put_vec(f_gaze, "dir", gaze_head, 3, 9);
        fputc(',', f_gaze);
        put_vec(f_gaze, "origin", gaze_origin, 3, 9);
        fputs("}\n", f_gaze);

        struct psl_effector eff[PSL_EFF_COUNT];
        memset(eff, 0, sizeof eff);

        /* hands */
        fprintf(f_hands, "{\"t\":%lld,\"frame\":%llu", (long long)sim_t, (unsigned long long)frame);
        for (int h = 0; h < 2; h++) {
            XrHandJointLocationEXT joints[XR_HAND_JOINT_COUNT_EXT];
            XrHandJointLocationsEXT jl = { .type = XR_TYPE_HAND_JOINT_LOCATIONS_EXT, .jointCount = XR_HAND_JOINT_COUNT_EXT,
                                           .jointLocations = joints };
            int tracked = 0;
            if (a.have_hands) {
                XrHandJointsLocateInfoEXT li = { .type = XR_TYPE_HAND_JOINTS_LOCATE_INFO_EXT, .baseSpace = a.stage,
                                                 .time = xt };
                CHECK_XR(xrLocateHandJointsEXT_(a.hand_tracker[h], &li, &jl));
                tracked = jl.isActive && pose_valid(joints[XR_HAND_JOINT_WRIST_EXT].locationFlags);
            }
            fprintf(f_hands, ",\"%s\":{\"tracked\":%s", h ? "right" : "left", tracked ? "true" : "false");
            if (tracked) {
                struct psl_pose tt, ti, wr;
                fputs(",\"joints\":[", f_hands);
                for (int j = 0; j < XR_HAND_JOINT_COUNT_EXT; j++) {
                    struct psl_pose p;
                    pose_from_xr(&joints[j].pose, &p);
                    fprintf(f_hands, "%s[%.9g,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g]", j ? "," : "", p.p[0], p.p[1], p.p[2],
                            p.q[0], p.q[1], p.q[2], p.q[3]);
                }
                fputc(']', f_hands);
                pose_from_xr(&joints[XR_HAND_JOINT_THUMB_TIP_EXT].pose, &tt);
                pose_from_xr(&joints[XR_HAND_JOINT_INDEX_TIP_EXT].pose, &ti);
                pose_from_xr(&joints[XR_HAND_JOINT_WRIST_EXT].pose, &wr);
                struct psl_effector *e = &eff[PSL_EFF_HAND_LEFT + h];
                e->tracked = 1;
                for (int i = 0; i < 3; i++)
                    e->pose.p[i] = (tt.p[i] + ti.p[i]) * 0.5;
                memcpy(e->pose.q, wr.q, sizeof e->pose.q);
                e->grip = sqrt((tt.p[0] - ti.p[0]) * (tt.p[0] - ti.p[0]) + (tt.p[1] - ti.p[1]) * (tt.p[1] - ti.p[1]) +
                               (tt.p[2] - ti.p[2]) * (tt.p[2] - ti.p[2]));
            }
            fputc('}', f_hands);
        }
        fputs("}\n", f_hands);

        /* controllers */
        fprintf(f_ctrl, "{\"t\":%lld,\"frame\":%llu", (long long)sim_t, (unsigned long long)frame);
        for (int h = 0; h < 2; h++) {
            struct psl_pose grip = { { 0, 0, 0 }, { 0, 0, 0, 1 } }, aim = grip;
            int tracked = 0, aim_ok = 0, pressed[B_COUNT] = { 0 };
            double trigger = 0, squeeze = 0, stick[2] = { 0, 0 };
            if (a.have_ctrl) {
                XrSpaceLocation l = { .type = XR_TYPE_SPACE_LOCATION };
                CHECK_XR(xrLocateSpace_(a.grip_space[h], a.stage, xt, &l));
                tracked = pose_valid(l.locationFlags);
                if (tracked)
                    pose_from_xr(&l.pose, &grip);
                l = (XrSpaceLocation){ .type = XR_TYPE_SPACE_LOCATION };
                CHECK_XR(xrLocateSpace_(a.aim_space[h], a.stage, xt, &l));
                aim_ok = pose_valid(l.locationFlags);
                if (aim_ok)
                    pose_from_xr(&l.pose, &aim);
                XrActionStateGetInfo gi = { .type = XR_TYPE_ACTION_STATE_GET_INFO, .subactionPath = a.hand_path[h] };
                XrActionStateFloat sf = { .type = XR_TYPE_ACTION_STATE_FLOAT };
                gi.action = a.trigger;
                CHECK_XR(xrGetActionStateFloat_(a.session, &gi, &sf));
                trigger = sf.isActive ? sf.currentState : 0;
                gi.action = a.squeeze;
                sf = (XrActionStateFloat){ .type = XR_TYPE_ACTION_STATE_FLOAT };
                CHECK_XR(xrGetActionStateFloat_(a.session, &gi, &sf));
                squeeze = sf.isActive ? sf.currentState : 0;
                XrActionStateVector2f sv = { .type = XR_TYPE_ACTION_STATE_VECTOR2F };
                gi.action = a.stick;
                CHECK_XR(xrGetActionStateVector2f_(a.session, &gi, &sv));
                if (sv.isActive) {
                    stick[0] = sv.currentState.x;
                    stick[1] = sv.currentState.y;
                }
                for (int b = 0; b < B_COUNT; b++) {
                    XrActionStateBoolean sb = { .type = XR_TYPE_ACTION_STATE_BOOLEAN };
                    gi.action = a.button[b];
                    CHECK_XR(xrGetActionStateBoolean_(a.session, &gi, &sb));
                    pressed[b] = sb.isActive && sb.currentState;
                }
            }
            fprintf(f_ctrl, ",\"%s\":{\"tracked\":%s,", h ? "right" : "left", tracked ? "true" : "false");
            if (tracked) {
                put_vec(f_ctrl, "p", grip.p, 3, 9);
                fputc(',', f_ctrl);
                put_vec(f_ctrl, "q", grip.q, 4, 9);
                fputc(',', f_ctrl);
                if (aim_ok) {
                    put_vec(f_ctrl, "aim_p", aim.p, 3, 9);
                    fputc(',', f_ctrl);
                    put_vec(f_ctrl, "aim_q", aim.q, 4, 9);
                    fputc(',', f_ctrl);
                }
                struct psl_effector *e = &eff[PSL_EFF_CTRL_LEFT + h];
                e->tracked = 1;
                e->pose = grip;
                e->grip = squeeze;
            }
            fputs("\"buttons\":[", f_ctrl);
            for (int b = 0, first = 1; b < B_COUNT; b++)
                if (pressed[b]) {
                    fprintf(f_ctrl, "%s\"%s\"", first ? "" : ",", button_names[b]);
                    first = 0;
                }
            fprintf(f_ctrl, "],\"trigger\":%.9g,\"squeeze\":%.9g,\"stick\":[%.9g,%.9g]}", trigger, squeeze, stick[0],
                    stick[1]);
        }
        fputs("}\n", f_ctrl);

        /* interaction */
        struct psl_event evs[24];
        const int n = psl_interaction_step(&it, head_ok, gaze_ok ? gaze_origin : NULL, gaze_ok ? gaze_dir : NULL, eff,
                                           ipd, evs, 24);
        for (int i = 0; i < n; i++) {
            static const char *const type_names[] = { "grab", "release", "gaze_enter", "gaze_leave", "tracking_lost",
                                                      "tracking_found", "haptic", "ipd_change" };
            fprintf(f_events, "{\"t\":%lld,\"frame\":%llu,\"type\":\"%s\"", (long long)sim_t,
                    (unsigned long long)frame, type_names[evs[i].type]);
            if (evs[i].type == PSL_EV_TRACKING_LOST || evs[i].type == PSL_EV_TRACKING_FOUND)
                fprintf(f_events, ",\"object\":\"%s\"", psl_device_names[evs[i].object]);
            else if (evs[i].object >= 0)
                fprintf(f_events, ",\"object\":\"%s\"", it.objects[evs[i].object].id);
            if (evs[i].by >= 0)
                fprintf(f_events, ",\"by\":\"%s\"", psl_effector_names[evs[i].by]);
            if (evs[i].type == PSL_EV_IPD_CHANGE)
                fprintf(f_events, ",\"value\":%.17g", evs[i].value);
            if (evs[i].type == PSL_EV_RELEASE) {
                fputc(',', f_events);
                put_vec(f_events, "p", evs[i].pose.p, 3, 17);
                fputc(',', f_events);
                put_vec(f_events, "q", evs[i].pose.q, 4, 17);
            }
            fputs("}\n", f_events);
            n_events++;
            if (evs[i].type == PSL_EV_HAPTIC && a.have_ctrl) {
                XrHapticVibration vib = { .type = XR_TYPE_HAPTIC_VIBRATION, .duration = 20000000, .frequency = 160.0f,
                                          .amplitude = 0.5f };
                XrHapticActionInfo hi = { .type = XR_TYPE_HAPTIC_ACTION_INFO, .action = a.haptic,
                                          .subactionPath = a.hand_path[evs[i].by - PSL_EFF_CTRL_LEFT] };
                CHECK_XR(xrApplyHapticFeedback_(a.session, &hi, (const XrHapticBaseHeader *)&vib));
            }
        }
        const XrCompositionLayerProjection *submit = NULL;
#ifdef PSL_ROOM_APP_VULKAN
        XrCompositionLayerProjectionView pv[2];
        XrCompositionLayerProjection layer = { .type = XR_TYPE_COMPOSITION_LAYER_PROJECTION, .space = a.stage,
                                               .viewCount = 2, .views = pv };
        if (g_render && g_should_render) {
            /* The scene as it is after this frame's interaction: objects where they are now,
             * the gazed one framed, held ones in the complementary colour. */
            for (int i = 0; i < it.n_objects; i++) {
                struct psl_rr_box *b = &g_scene.boxes[g_scene_first_object + i];
                memcpy(b->center, it.objects[i].pose.p, sizeof b->center);
                memcpy(b->q, it.objects[i].pose.q, sizeof b->q);
                b->state = it.objects[i].held_by >= 0 ? PSL_RR_HELD : it.gaze_object == i ? PSL_RR_GAZED : PSL_RR_NORMAL;
            }
            for (int v = 0; v < 2; v++) {
                struct gfx_eye *e = &g_gfx.eye[v];
                struct psl_pose sp;
                struct psl_rr_view view = { .w = (int)e->w, .h = (int)e->h,
                                            .tan_left = tan((double)stage_views[v].fov.angleLeft),
                                            .tan_right = tan((double)stage_views[v].fov.angleRight),
                                            .tan_up = tan((double)stage_views[v].fov.angleUp),
                                            .tan_down = tan((double)stage_views[v].fov.angleDown) };
                pose_from_xr(&stage_views[v].pose, &sp);
                memcpy(view.p, sp.p, sizeof view.p);
                memcpy(view.q, sp.q, sizeof view.q);
                psl_rr_render(&g_scene, &view, e->rgb);
                gfx_present_eye(&g_gfx, e);
                if ((shot_every > 0 && (frame % (uint64_t)shot_every) == 0) || in_list(shot_frames, frame) ||
                    in_list(hold_frames, frame))
                    write_ppm(shots_dir, (unsigned long long)frame, v, e->rgb, e->w, e->h);
                pv[v] = (XrCompositionLayerProjectionView){
                    .type = XR_TYPE_COMPOSITION_LAYER_PROJECTION_VIEW, .pose = stage_views[v].pose,
                    .fov = stage_views[v].fov,
                    .subImage = { .swapchain = e->swapchain, .imageRect = { { 0, 0 }, { (int32_t)e->w, (int32_t)e->h } } } };
            }
            submit = &layer;
        }
#endif
        frame_end(&a, xt, submit);
        frames++;
        last_t = sim_t;
        if (in_list(hold_frames, frame)) {
            /* Stand still: nothing is submitted and the clock is not stepped until released. */
            char path[1100];
            struct timespec h0, h1;
            snprintf(path, sizeof path, "%s/release-%llu", hold_dir, (unsigned long long)frame);
            clock_gettime(CLOCK_MONOTONIC, &h0);
            printf("psl-room-app: holding frame %llu\n", (unsigned long long)frame);
            while (access(path, F_OK) != 0)
                usleep(200000);
            clock_gettime(CLOCK_MONOTONIC, &h1);
            const double dt = (double)(h1.tv_sec - h0.tv_sec) + (double)(h1.tv_nsec - h0.tv_nsec) * 1e-9;
            held_s += dt;
            /* The back end must still be at this frame: only this application steps it. */
            char rsp[512];
            unsigned long long now_frame = 0;
            sc_request(&sc, "info", rsp, sizeof rsp);
            const char *fp = strstr(rsp, " frame=");
            if (fp)
                now_frame = strtoull(fp + 7, NULL, 10);
            printf("psl-room-app: released frame %llu after %.1f s, clock frame %llu\n", (unsigned long long)frame, dt,
                   now_frame);
            if (sc.frame_mode && now_frame != frame)
                die("the simulation clock moved while frame %llu was held (now %llu)", (unsigned long long)frame,
                    now_frame);
        }
    }
    clock_gettime(CLOCK_MONOTONIC, &t1);
    fclose(f_head); fclose(f_views); fclose(f_gaze); fclose(f_hands); fclose(f_ctrl); fclose(f_events);

    FILE *f_run = open_out(out_dir, "run.json");
    fprintf(f_run, "{\"application\":\"psl-room-app\",\"advance\":\"%s\",\"frame_interval_ns\":%llu,\"frames\":%llu,"
                   "\"duration_ns\":%lld,\"inputs_sha256\":\"%s\",\"events\":%llu,\"rendered\":%s,\"eye_size\":[%u,%u]}\n",
            sc.frame_mode ? "frame" : "realtime", (unsigned long long)sc.interval_ns, (unsigned long long)frames,
            (long long)last_t, sc.inputs, (unsigned long long)n_events, g_render ? "true" : "false", eye_w, eye_h);
    fclose(f_run);
    /* Host cost is reported apart from simulation time (it never goes into a stream). */
    const double wall = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9 - held_s;
    printf("psl-room-app: %llu frames, %llu events, %.2f s wall (%.1f frames/s), %s clock, inputs %.12s\n",
           (unsigned long long)frames, (unsigned long long)n_events, wall, wall > 0 ? (double)frames / wall : 0.0,
           sc.frame_mode ? "frame-stepped" : "realtime", sc.inputs);

#ifdef PSL_ROOM_APP_VULKAN
    if (g_render)
        gfx_fini(&g_gfx);
#endif
    xrDestroySession_(a.session);
#ifdef PSL_ROOM_APP_VULKAN
    if (g_render)
        gfx_destroy_device(&g_gfx);
#endif
    xrDestroyInstance_(g_inst);
    return frames > 0 ? 0 : 1;
}
