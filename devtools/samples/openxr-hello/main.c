/*
 * openxr-hello - headless OpenXR client for PICO Space Linux (generated from the PSL
 * "openxr-app" template).
 *
 *   1. checks that the active runtime offers XR_MND_headless (no graphics API needed);
 *   2. creates an instance, gets the head-mounted-display system and prints its name;
 *   3. creates a session without a graphics binding plus a VIEW and a LOCAL (or STAGE) space;
 *   4. waits for XR_SESSION_STATE_READY, begins the session and runs a frame loop that locates
 *      VIEW in LOCAL every frame and prints one machine-parsable line per frame:
 *        POSE frame=<n> t=<XrTime ns> flags=0x<XrSpaceLocationFlags> pos=<x>,<y>,<z> quat=<x>,<y>,<z>,<w>
 *   5. shuts down cleanly: xrRequestExitSession -> STOPPING -> xrEndSession -> destroy everything,
 *      also after SIGINT/SIGTERM, and reports the outcome on stderr.
 *
 * Other stdout lines: "RUNTIME ...", "SYSTEM ..." and, with --check, "CHECK PASS ..." or
 * "CHECK FAIL <reason> ...". Progress and errors go to stderr.
 *
 * Frame loop. XR_MND_headless says a headless application "does not need to call xrWaitFrame,
 * xrBeginFrame, or xrEndFrame". The first xrWaitFrame tells which kind of runtime this is:
 *   - it returns a predicted display time: the runtime runs a frame loop for headless sessions, so
 *     every frame is xrWaitFrame -> xrBeginFrame -> locate at the predicted display time ->
 *     xrEndFrame (0 layers);
 *   - it returns no display time (predictedDisplayTime == 0): the runtime runs no frame loop for
 *     headless sessions. The program then calls none of the three functions again, paces itself
 *     at --hz and locates at the current time (XR_KHR_convert_timespec_time).
 * Monado is the second kind (checked against v25.1.0, src/xrt/state_trackers/oxr/oxr_session.c):
 * without a compositor its xrWaitFrame only sets shouldRender = XR_FALSE and returns at once
 * without registering a frame, so there is no frame to begin (xrBeginFrame would fail with
 * XR_ERROR_CALL_ORDER_INVALID). Its xrBeginSession ignores primaryViewConfigurationType (we still
 * pass a valid one).
 *
 * Exit codes: 0 ok, 1 OpenXR error (also: no clean shutdown after SIGINT/SIGTERM), 2 bad usage,
 *             3 no usable runtime/system, 4 --check criteria not met,
 *             130 interrupted by SIGINT/SIGTERM and shut down cleanly.
 */
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define XR_USE_TIMESPEC 1
#include <openxr/openxr.h>
#include <openxr/openxr_platform.h>
#include <openxr/openxr_reflection.h>

#ifndef APP_NAME
#define APP_NAME "openxr-hello"
#endif
#ifndef APP_VERSION
#define APP_VERSION "0.1.0"
#endif

/* Ask for OpenXR 1.0: every 1.x runtime accepts it. */
#ifdef XR_API_VERSION_1_0
#define APP_XR_API_VERSION XR_API_VERSION_1_0
#else
#define APP_XR_API_VERSION XR_CURRENT_API_VERSION
#endif

enum {
	EXIT_XR_ERROR = 1,
	EXIT_USAGE = 2,
	EXIT_NO_RUNTIME = 3,
	EXIT_CHECK_FAILED = 4,
	EXIT_INTERRUPTED = 130,
};

/* --check: at least 80 % of the frames VALID+TRACKED and more than 1 cm of movement. */
#define CHECK_TRACKED_PERCENT 80u
#define CHECK_MIN_MOVEMENT_M 0.01

#define FULLY_TRACKED                                                                    \
	(XR_SPACE_LOCATION_ORIENTATION_VALID_BIT | XR_SPACE_LOCATION_POSITION_VALID_BIT |     \
	 XR_SPACE_LOCATION_ORIENTATION_TRACKED_BIT | XR_SPACE_LOCATION_POSITION_TRACKED_BIT)

/* How frames are run; decided by the first xrWaitFrame (see the comment at the top). */
enum frame_mode {
	FRAME_MODE_UNKNOWN = 0, /* before the first xrWaitFrame */
	FRAME_MODE_RUNTIME,     /* predicted display times: xrWaitFrame/xrBeginFrame/xrEndFrame every frame */
	FRAME_MODE_LOCAL,       /* headless runtime without frame timing: no frame calls, paced at --hz */
};

struct options {
	uint32_t frames;         /* 0 = until SIGINT/SIGTERM */
	bool check;
	int64_t timeout_ns;      /* per wait for a session state / for the system */
	double hz;               /* pacing when the runtime gives no frame timing */
	XrReferenceSpaceType base;
};

struct app {
	struct options opt;

	XrInstance instance;
	XrSystemId system;
	XrSession session;
	XrSpace view_space;
	XrSpace base_space;
	XrViewConfigurationType view_config;
	XrEnvironmentBlendMode blend_mode;
	PFN_xrConvertTimespecTimeToTimeKHR convert_timespec;

	XrSessionState state;
	bool session_running;    /* between xrBeginSession and xrEndSession */
	bool instance_lost;
	bool ended_by_runtime;

	/* Fallback clock: runtime time of the last session event and when we received it. */
	XrTime event_time;
	int64_t event_mono_ns;

	/* Frame loop. */
	enum frame_mode frame_mode;
	int64_t next_tick_ns;    /* FRAME_MODE_LOCAL: CLOCK_MONOTONIC time of the next frame */
	uint32_t frames_done;

	/* Statistics for --check. */
	uint32_t tracked;
	bool have_first;
	XrVector3f first_pos;
	XrVector3f last_pos;
	double max_displacement;
	double path_length;
};

static volatile sig_atomic_t g_stop;

/* ------------------------------------------------------------------ helpers */

#define ENUM_CASE(name, value) \
	case name:                 \
		return #name;

static const char *result_str(XrResult r)
{
	switch (r) {
		XR_LIST_ENUM_XrResult(ENUM_CASE)
	default:
		return "XR_UNKNOWN_RESULT";
	}
}

static const char *state_str(XrSessionState s)
{
	switch (s) {
		XR_LIST_ENUM_XrSessionState(ENUM_CASE)
	default:
		return "XR_SESSION_STATE_UNKNOWN";
	}
}

static const char *space_str(XrReferenceSpaceType t)
{
	switch (t) {
		XR_LIST_ENUM_XrReferenceSpaceType(ENUM_CASE)
	default:
		return "XR_REFERENCE_SPACE_TYPE_UNKNOWN";
	}
}

static const char *view_config_str(XrViewConfigurationType v)
{
	switch (v) {
		XR_LIST_ENUM_XrViewConfigurationType(ENUM_CASE)
	default:
		return "XR_VIEW_CONFIGURATION_TYPE_UNKNOWN";
	}
}

__attribute__((format(printf, 1, 2))) static void note(const char *fmt, ...)
{
	va_list ap;
	fprintf(stderr, "%s: ", APP_NAME);
	va_start(ap, fmt);
	vfprintf(stderr, fmt, ap);
	va_end(ap);
	fputc('\n', stderr);
}

static int xr_fail(const char *what, XrResult r)
{
	note("error: %s failed: %s (%d)", what, result_str(r), (int)r);
	return EXIT_XR_ERROR;
}

static int64_t mono_ns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

/* Sleep until CLOCK_MONOTONIC reaches t_ns; returns early when SIGINT/SIGTERM arrives. */
static void sleep_until_ns(int64_t t_ns)
{
	struct timespec ts;
	ts.tv_sec = (time_t)(t_ns / 1000000000LL);
	ts.tv_nsec = (long)(t_ns % 1000000000LL);
	while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR) {
		if (g_stop)
			break;
	}
}

static void sleep_ms(int ms)
{
	sleep_until_ns(mono_ns() + (int64_t)ms * 1000000LL);
}

/* Current time on the runtime's XrTime clock, 0 if it cannot be determined. */
static XrTime xr_now(const struct app *app)
{
	if (app->convert_timespec != NULL) {
		struct timespec ts;
		XrTime t = 0;
		clock_gettime(CLOCK_MONOTONIC, &ts);
		if (XR_SUCCEEDED(app->convert_timespec(app->instance, &ts, &t)) && t > 0)
			return t;
	}
	/* XrTime counts nanoseconds: extrapolate from the last session event. */
	if (app->event_time > 0)
		return app->event_time + (mono_ns() - app->event_mono_ns);
	return 0;
}

static double distance(XrVector3f a, XrVector3f b)
{
	const double dx = (double)a.x - (double)b.x;
	const double dy = (double)a.y - (double)b.y;
	const double dz = (double)a.z - (double)b.z;
	return sqrt(dx * dx + dy * dy + dz * dz);
}

/* Keep the POSE line parsable even if a runtime hands out NaN/Inf for an invalid pose. */
static double finite_or_zero(float v)
{
	return isfinite(v) ? (double)v : 0.0;
}

static void on_signal(int sig)
{
	(void)sig;
	g_stop = 1;
}

static void install_signal_handlers(void)
{
	struct sigaction sa;
	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_signal;
	sigemptyset(&sa.sa_mask);
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);
}

/* ------------------------------------------------------------------ options */

static void usage(FILE *f)
{
	fprintf(f,
	        "usage: %s [--frames N] [--check] [--timeout-ms MS] [--hz HZ] [--space local|stage]\n"
	        "\n"
	        "Headless OpenXR client (XR_MND_headless): prints the head pose (VIEW in LOCAL) once per frame.\n"
	        "  --frames N        frames to run (default 100; 0 = until SIGINT/SIGTERM)\n"
	        "  --check           exit non-zero unless >= %u%% of the frames are VALID+TRACKED and the\n"
	        "                    position moved more than %.0f cm; prints CHECK PASS / CHECK FAIL\n"
	        "  --timeout-ms MS   how long to wait for the system and for each session state (default 10000)\n"
	        "  --hz HZ           frame rate when the runtime gives no frame timing (default 72)\n"
	        "  --space SPACE     base space: local (default) or stage (floor level)\n"
	        "  --version, --help\n",
	        APP_NAME, CHECK_TRACKED_PERCENT, CHECK_MIN_MOVEMENT_M * 100.0);
}

/* Value of "--name V" or "--name=V"; advances *i. NULL if argv[*i] is not that option. */
static const char *option_value(int argc, char **argv, int *i, const char *name, bool *missing)
{
	const size_t n = strlen(name);
	const char *a = argv[*i];
	if (strncmp(a, name, n) != 0)
		return NULL;
	if (a[n] == '=')
		return a + n + 1;
	if (a[n] != '\0')
		return NULL;
	if (*i + 1 >= argc) {
		*missing = true;
		return NULL;
	}
	*i += 1;
	return argv[*i];
}

static bool parse_u32(const char *s, uint32_t *out)
{
	char *end = NULL;
	errno = 0;
	unsigned long long v = strtoull(s, &end, 10);
	if (errno != 0 || end == s || *end != '\0' || s[0] == '-' || v > UINT32_MAX)
		return false;
	*out = (uint32_t)v;
	return true;
}

/* Returns -1 to continue, or an exit code. */
static int parse_args(int argc, char **argv, struct options *o)
{
	o->frames = 100;
	o->check = false;
	o->timeout_ns = 10000LL * 1000000LL;
	o->hz = 72.0;
	o->base = XR_REFERENCE_SPACE_TYPE_LOCAL;

	for (int i = 1; i < argc; i++) {
		bool missing = false;
		const char *v;
		uint32_t u;
		if (!strcmp(argv[i], "--help") || !strcmp(argv[i], "-h")) {
			usage(stdout);
			return 0;
		}
		if (!strcmp(argv[i], "--version")) {
			printf("%s %s\n", APP_NAME, APP_VERSION);
			return 0;
		}
		if (!strcmp(argv[i], "--check")) {
			o->check = true;
		} else if ((v = option_value(argc, argv, &i, "--frames", &missing)) != NULL) {
			if (!parse_u32(v, &o->frames)) {
				note("error: --frames needs a number, got '%s'", v);
				return EXIT_USAGE;
			}
		} else if ((v = option_value(argc, argv, &i, "--timeout-ms", &missing)) != NULL) {
			if (!parse_u32(v, &u) || u == 0) {
				note("error: --timeout-ms needs a positive number, got '%s'", v);
				return EXIT_USAGE;
			}
			o->timeout_ns = (int64_t)u * 1000000LL;
		} else if ((v = option_value(argc, argv, &i, "--hz", &missing)) != NULL) {
			char *end = NULL;
			o->hz = strtod(v, &end);
			if (end == v || *end != '\0' || !(o->hz >= 1.0 && o->hz <= 1000.0)) {
				note("error: --hz needs a number between 1 and 1000, got '%s'", v);
				return EXIT_USAGE;
			}
		} else if ((v = option_value(argc, argv, &i, "--space", &missing)) != NULL) {
			if (!strcmp(v, "local")) {
				o->base = XR_REFERENCE_SPACE_TYPE_LOCAL;
			} else if (!strcmp(v, "stage")) {
				o->base = XR_REFERENCE_SPACE_TYPE_STAGE;
			} else {
				note("error: --space must be 'local' or 'stage', got '%s'", v);
				return EXIT_USAGE;
			}
		} else {
			if (missing)
				note("error: %s needs a value", argv[i]);
			else
				note("error: unknown argument '%s'", argv[i]);
			usage(stderr);
			return EXIT_USAGE;
		}
	}
	if (o->check && o->frames == 0) {
		note("error: --check needs a finite --frames");
		return EXIT_USAGE;
	}
	return -1;
}

/* ------------------------------------------------------------------ events */

static XrResult poll_events(struct app *app)
{
	for (;;) {
		XrEventDataBuffer ev;
		memset(&ev, 0, sizeof(ev));
		ev.type = XR_TYPE_EVENT_DATA_BUFFER;
		XrResult r = xrPollEvent(app->instance, &ev);
		if (r == XR_EVENT_UNAVAILABLE)
			return XR_SUCCESS;
		if (XR_FAILED(r))
			return r;

		switch (ev.type) {
		case XR_TYPE_EVENT_DATA_SESSION_STATE_CHANGED: {
			XrEventDataSessionStateChanged e;
			memcpy(&e, &ev, sizeof(e));
			note("session state %s -> %s", state_str(app->state), state_str(e.state));
			app->state = e.state;
			if (e.time > 0) {
				app->event_time = e.time;
				app->event_mono_ns = mono_ns();
			}
			break;
		}
		case XR_TYPE_EVENT_DATA_INSTANCE_LOSS_PENDING:
			note("warning: the runtime is going away (instance loss pending)");
			app->instance_lost = true;
			break;
		case XR_TYPE_EVENT_DATA_EVENTS_LOST: {
			XrEventDataEventsLost e;
			memcpy(&e, &ev, sizeof(e));
			note("warning: the runtime dropped %" PRIu32 " events", e.lostEventCount);
			break;
		}
		case XR_TYPE_EVENT_DATA_REFERENCE_SPACE_CHANGE_PENDING:
			note("reference space change pending (recentering?)");
			break;
		default:
			break;
		}
	}
}

static bool is_terminal_state(const struct app *app)
{
	return app->instance_lost || app->state == XR_SESSION_STATE_EXITING ||
	       app->state == XR_SESSION_STATE_LOSS_PENDING;
}

/* Poll events until the session reaches `want`; false on timeout, error, terminal state or
 * (if interruptible) SIGINT/SIGTERM. */
static bool wait_for_state(struct app *app, XrSessionState want, int64_t timeout_ns, bool interruptible)
{
	const int64_t deadline = mono_ns() + timeout_ns;
	for (;;) {
		XrResult r = poll_events(app);
		if (XR_FAILED(r)) {
			xr_fail("xrPollEvent", r);
			return false;
		}
		if (app->state == want)
			return true;
		if (is_terminal_state(app) || (interruptible && g_stop) || mono_ns() >= deadline)
			return false;
		sleep_ms(10);
	}
}

/* ------------------------------------------------------------------ setup */

static int create_instance(struct app *app)
{
	uint32_t count = 0;
	XrResult r = xrEnumerateInstanceExtensionProperties(NULL, 0, &count, NULL);
	XrExtensionProperties *props = NULL;
	if (XR_SUCCEEDED(r)) {
		props = calloc(count ? count : 1, sizeof(*props));
		if (props == NULL) {
			note("error: out of memory");
			return EXIT_XR_ERROR;
		}
		for (uint32_t i = 0; i < count; i++)
			props[i].type = XR_TYPE_EXTENSION_PROPERTIES;
		r = xrEnumerateInstanceExtensionProperties(NULL, count, &count, props);
	}
	if (XR_FAILED(r)) {
		free(props);
		note("error: no usable OpenXR runtime: xrEnumerateInstanceExtensionProperties returned %s (%d)",
		     result_str(r), (int)r);
		note("hint: the OpenXR loader finds the runtime through $XR_RUNTIME_JSON or active_runtime.json in "
		     "/etc/xdg/openxr/1/ (or ~/.config/openxr/1/). On a PSL target the runtime comes from the emulator "
		     "backend's packages (`psl devkit install`) or a separate runtime package; the public 'none' backend "
		     "has none, and the SDK container has none either, so run this program on a target with a runtime.");
		return EXIT_NO_RUNTIME;
	}

	bool headless = false, timespec = false;
	for (uint32_t i = 0; i < count; i++) {
		if (!strcmp(props[i].extensionName, XR_MND_HEADLESS_EXTENSION_NAME))
			headless = true;
		if (!strcmp(props[i].extensionName, XR_KHR_CONVERT_TIMESPEC_TIME_EXTENSION_NAME))
			timespec = true;
	}
	free(props);
	if (!headless) {
		note("error: the active OpenXR runtime does not offer %s (it lists %" PRIu32 " extensions); this "
		     "headless client needs it (Monado has it unless built with -DXRT_FEATURE_OPENXR_HEADLESS=OFF)",
		     XR_MND_HEADLESS_EXTENSION_NAME, count);
		return EXIT_NO_RUNTIME;
	}

	const char *exts[2];
	uint32_t n = 0;
	exts[n++] = XR_MND_HEADLESS_EXTENSION_NAME;
	if (timespec)
		exts[n++] = XR_KHR_CONVERT_TIMESPEC_TIME_EXTENSION_NAME;

	XrInstanceCreateInfo ci;
	memset(&ci, 0, sizeof(ci));
	ci.type = XR_TYPE_INSTANCE_CREATE_INFO;
	snprintf(ci.applicationInfo.applicationName, sizeof(ci.applicationInfo.applicationName), "%s", APP_NAME);
	ci.applicationInfo.applicationVersion = 1;
	snprintf(ci.applicationInfo.engineName, sizeof(ci.applicationInfo.engineName), "%s", "psl-openxr-app");
	ci.applicationInfo.engineVersion = 1;
	ci.applicationInfo.apiVersion = APP_XR_API_VERSION;
	ci.enabledExtensionCount = n;
	ci.enabledExtensionNames = exts;

	r = xrCreateInstance(&ci, &app->instance);
	if (XR_FAILED(r)) {
		app->instance = XR_NULL_HANDLE;
		note("error: xrCreateInstance failed: %s (%d). Is the runtime's service running? "
		     "(Monado: monado.socket / monado-service; see `psl logs --user-unit monado.service`)",
		     result_str(r), (int)r);
		return EXIT_NO_RUNTIME;
	}

	XrInstanceProperties ip;
	memset(&ip, 0, sizeof(ip));
	ip.type = XR_TYPE_INSTANCE_PROPERTIES;
	if (XR_SUCCEEDED(xrGetInstanceProperties(app->instance, &ip))) {
		printf("RUNTIME version=%u.%u.%u name=%s\n", (unsigned)XR_VERSION_MAJOR(ip.runtimeVersion),
		       (unsigned)XR_VERSION_MINOR(ip.runtimeVersion), (unsigned)XR_VERSION_PATCH(ip.runtimeVersion),
		       ip.runtimeName);
	}

	if (timespec) {
		PFN_xrVoidFunction fn = NULL;
		if (XR_SUCCEEDED(xrGetInstanceProcAddr(app->instance, "xrConvertTimespecTimeToTimeKHR", &fn)))
			app->convert_timespec = (PFN_xrConvertTimespecTimeToTimeKHR)fn;
	}
	return 0;
}

static void choose_view_config(struct app *app)
{
	XrViewConfigurationType types[16];
	uint32_t n = 0;
	app->view_config = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO;
	XrResult r = xrEnumerateViewConfigurations(app->instance, app->system, 0, &n, NULL);
	if (XR_SUCCEEDED(r) && n > 0 && n <= 16)
		r = xrEnumerateViewConfigurations(app->instance, app->system, n, &n, types);
	if (XR_SUCCEEDED(r) && n > 0 && n <= 16) {
		app->view_config = types[0];
		for (uint32_t i = 0; i < n; i++) {
			if (types[i] == XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO)
				app->view_config = types[i];
		}
	}

	XrEnvironmentBlendMode modes[8];
	app->blend_mode = XR_ENVIRONMENT_BLEND_MODE_OPAQUE;
	n = 0;
	r = xrEnumerateEnvironmentBlendModes(app->instance, app->system, app->view_config, 0, &n, NULL);
	if (XR_SUCCEEDED(r) && n > 0 && n <= 8)
		r = xrEnumerateEnvironmentBlendModes(app->instance, app->system, app->view_config, n, &n, modes);
	if (XR_SUCCEEDED(r) && n > 0 && n <= 8)
		app->blend_mode = modes[0];
	note("view configuration %s, blend mode %d", view_config_str(app->view_config), (int)app->blend_mode);
}

static int get_system(struct app *app)
{
	XrSystemGetInfo gi;
	memset(&gi, 0, sizeof(gi));
	gi.type = XR_TYPE_SYSTEM_GET_INFO;
	gi.formFactor = XR_FORM_FACTOR_HEAD_MOUNTED_DISPLAY;

	/* XR_ERROR_FORM_FACTOR_UNAVAILABLE = the HMD is not ready yet; the spec says to retry. */
	const int64_t deadline = mono_ns() + app->opt.timeout_ns;
	XrResult r;
	for (;;) {
		r = xrGetSystem(app->instance, &gi, &app->system);
		if (r != XR_ERROR_FORM_FACTOR_UNAVAILABLE || g_stop || mono_ns() >= deadline)
			break;
		sleep_ms(100);
	}
	if (XR_FAILED(r)) {
		note("error: xrGetSystem(HEAD_MOUNTED_DISPLAY) failed: %s (%d)%s", result_str(r), (int)r,
		     r == XR_ERROR_FORM_FACTOR_UNAVAILABLE ? ": no HMD available (is the tracking backend running?)" : "");
		return g_stop ? EXIT_INTERRUPTED : EXIT_NO_RUNTIME;
	}

	XrSystemProperties sp;
	memset(&sp, 0, sizeof(sp));
	sp.type = XR_TYPE_SYSTEM_PROPERTIES;
	r = xrGetSystemProperties(app->instance, app->system, &sp);
	if (XR_FAILED(r))
		return xr_fail("xrGetSystemProperties", r);
	printf("SYSTEM id=%" PRIu64 " vendor=0x%" PRIx32 " orientation_tracking=%u position_tracking=%u name=%s\n",
	       (uint64_t)app->system, sp.vendorId, (unsigned)sp.trackingProperties.orientationTracking,
	       (unsigned)sp.trackingProperties.positionTracking, sp.systemName);

	choose_view_config(app);
	return 0;
}

static int create_session(struct app *app)
{
	/* XR_MND_headless: a session without any graphics binding in the next chain. */
	XrSessionCreateInfo sci;
	memset(&sci, 0, sizeof(sci));
	sci.type = XR_TYPE_SESSION_CREATE_INFO;
	sci.next = NULL;
	sci.systemId = app->system;
	XrResult r = xrCreateSession(app->instance, &sci, &app->session);
	if (XR_FAILED(r)) {
		app->session = XR_NULL_HANDLE;
		return xr_fail("xrCreateSession (headless, no graphics binding)", r);
	}

	XrReferenceSpaceType spaces[16];
	uint32_t n = 0;
	r = xrEnumerateReferenceSpaces(app->session, 0, &n, NULL);
	if (XR_SUCCEEDED(r) && n > 16)
		n = 0;
	if (XR_SUCCEEDED(r) && n > 0)
		r = xrEnumerateReferenceSpaces(app->session, n, &n, spaces);
	if (XR_FAILED(r))
		return xr_fail("xrEnumerateReferenceSpaces", r);
	bool have_view = false, have_base = false;
	for (uint32_t i = 0; i < n; i++) {
		have_view = have_view || spaces[i] == XR_REFERENCE_SPACE_TYPE_VIEW;
		have_base = have_base || spaces[i] == app->opt.base;
	}
	if (!have_view || !have_base) {
		note("error: the runtime does not offer the %s reference space",
		     space_str(have_view ? app->opt.base : XR_REFERENCE_SPACE_TYPE_VIEW));
		return EXIT_XR_ERROR;
	}

	XrReferenceSpaceCreateInfo rci;
	memset(&rci, 0, sizeof(rci));
	rci.type = XR_TYPE_REFERENCE_SPACE_CREATE_INFO;
	rci.poseInReferenceSpace.orientation.w = 1.0f;
	rci.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_VIEW;
	r = xrCreateReferenceSpace(app->session, &rci, &app->view_space);
	if (XR_FAILED(r)) {
		app->view_space = XR_NULL_HANDLE;
		return xr_fail("xrCreateReferenceSpace(VIEW)", r);
	}
	rci.referenceSpaceType = app->opt.base;
	r = xrCreateReferenceSpace(app->session, &rci, &app->base_space);
	if (XR_FAILED(r)) {
		app->base_space = XR_NULL_HANDLE;
		return xr_fail("xrCreateReferenceSpace(base)", r);
	}
	note("spaces: VIEW located in %s", space_str(app->opt.base));
	return 0;
}

static int begin_session(struct app *app)
{
	if (!wait_for_state(app, XR_SESSION_STATE_READY, app->opt.timeout_ns, true)) {
		if (g_stop)
			return EXIT_INTERRUPTED;
		note("error: the session did not become READY within %" PRId64 " ms (state %s)",
		     app->opt.timeout_ns / 1000000, state_str(app->state));
		return EXIT_XR_ERROR;
	}
	XrSessionBeginInfo bi;
	memset(&bi, 0, sizeof(bi));
	bi.type = XR_TYPE_SESSION_BEGIN_INFO;
	bi.primaryViewConfigurationType = app->view_config;
	XrResult r = xrBeginSession(app->session, &bi);
	if (XR_FAILED(r))
		return xr_fail("xrBeginSession", r);
	app->session_running = true;
	return 0;
}

/* ------------------------------------------------------------------ frame loop */

static void update_stats(struct app *app, const XrSpaceLocation *loc)
{
	if ((loc->locationFlags & FULLY_TRACKED) != FULLY_TRACKED)
		return;
	const XrVector3f p = loc->pose.position;
	app->tracked++;
	if (!app->have_first) {
		app->first_pos = p;
		app->last_pos = p;
		app->have_first = true;
		return;
	}
	const double d = distance(p, app->first_pos);
	if (d > app->max_displacement)
		app->max_displacement = d;
	app->path_length += distance(p, app->last_pos);
	app->last_pos = p;
}

/* Locate VIEW in the base space at display time t and print one POSE line.
 * A separate function that is never inlined (also not at -O2 in `psl build --release`), so that
 * `psl gdb --break locate_and_print` always stops in a real frame with run_frame_loop as caller. */
__attribute__((noinline, used)) static XrResult locate_and_print(struct app *app, uint32_t frame, XrTime t)
{
	XrSpaceLocation loc;
	memset(&loc, 0, sizeof(loc));
	loc.type = XR_TYPE_SPACE_LOCATION;
	XrResult r = xrLocateSpace(app->view_space, app->base_space, t, &loc);
	if (XR_FAILED(r))
		return r;

	const XrPosef *p = &loc.pose;
	printf("POSE frame=%" PRIu32 " t=%" PRId64 " flags=0x%" PRIx64 " pos=%.6f,%.6f,%.6f quat=%.6f,%.6f,%.6f,%.6f\n",
	       frame, (int64_t)t, (uint64_t)loc.locationFlags, finite_or_zero(p->position.x),
	       finite_or_zero(p->position.y), finite_or_zero(p->position.z), finite_or_zero(p->orientation.x),
	       finite_or_zero(p->orientation.y), finite_or_zero(p->orientation.z), finite_or_zero(p->orientation.w));
	update_stats(app, &loc);
	return XR_SUCCESS;
}

static const char *frame_mode_str(enum frame_mode m)
{
	switch (m) {
	case FRAME_MODE_RUNTIME:
		return "runtime frame timing (xrWaitFrame/xrBeginFrame/xrEndFrame)";
	case FRAME_MODE_LOCAL:
		return "no runtime frame timing, paced locally (no xrWaitFrame/xrBeginFrame/xrEndFrame)";
	default:
		return "not started";
	}
}

/* FRAME_MODE_LOCAL: wait for the next --hz tick on CLOCK_MONOTONIC; false when interrupted. */
static bool pace_locally(struct app *app, int64_t period_ns)
{
	app->next_tick_ns += period_ns;
	const int64_t now = mono_ns();
	if (app->next_tick_ns < now - period_ns)
		app->next_tick_ns = now; /* fell far behind: do not burst */
	sleep_until_ns(app->next_tick_ns);
	return !g_stop;
}

/* First xrWaitFrame: decide how the frames are run (see the comment at the top of the file). */
static void choose_frame_mode(struct app *app, const XrFrameState *fs)
{
	if (fs->predictedDisplayTime > 0) {
		app->frame_mode = FRAME_MODE_RUNTIME;
		note("frame timing from the runtime (period %.2f ms): xrWaitFrame/xrBeginFrame/xrEndFrame every frame",
		     (double)fs->predictedDisplayPeriod / 1e6);
	} else {
		/* No display time: the runtime runs no frame loop for this headless session (Monado returned
		 * at once without registering a frame, so there is no frame to begin or end). XR_MND_headless
		 * lets us leave out xrWaitFrame/xrBeginFrame/xrEndFrame from here on. */
		app->frame_mode = FRAME_MODE_LOCAL;
		note("the runtime gives no frame timing (headless session): not calling xrWaitFrame/xrBeginFrame/"
		     "xrEndFrame any more; pacing at %.1f Hz and locating at the current time",
		     app->opt.hz);
	}
}

static int run_frame_loop(struct app *app)
{
	const int64_t period_ns = (int64_t)(1e9 / app->opt.hz);
	app->frame_mode = FRAME_MODE_UNKNOWN;
	app->next_tick_ns = mono_ns();

	for (uint32_t frame = 0; app->opt.frames == 0 || frame < app->opt.frames; frame++) {
		if (g_stop)
			return EXIT_INTERRUPTED;
		XrResult r = poll_events(app);
		if (XR_FAILED(r))
			return xr_fail("xrPollEvent", r);
		if (is_terminal_state(app) || app->state == XR_SESSION_STATE_STOPPING) {
			note("the runtime is ending the session (state %s) after %" PRIu32 " frames", state_str(app->state),
			     app->frames_done);
			app->ended_by_runtime = true;
			return EXIT_XR_ERROR;
		}

		XrTime t = 0;
		bool begun = false;
		if (app->frame_mode != FRAME_MODE_LOCAL) {
			XrFrameWaitInfo wi;
			memset(&wi, 0, sizeof(wi));
			wi.type = XR_TYPE_FRAME_WAIT_INFO;
			XrFrameState fs;
			memset(&fs, 0, sizeof(fs));
			fs.type = XR_TYPE_FRAME_STATE;
			r = xrWaitFrame(app->session, &wi, &fs);
			if (XR_FAILED(r))
				return xr_fail("xrWaitFrame", r);
			if (app->frame_mode == FRAME_MODE_UNKNOWN)
				choose_frame_mode(app, &fs);
			if (app->frame_mode == FRAME_MODE_RUNTIME) {
				t = fs.predictedDisplayTime > 0 ? fs.predictedDisplayTime : xr_now(app);
				XrFrameBeginInfo bi;
				memset(&bi, 0, sizeof(bi));
				bi.type = XR_TYPE_FRAME_BEGIN_INFO;
				r = xrBeginFrame(app->session, &bi);
				if (XR_FAILED(r))
					return xr_fail("xrBeginFrame", r);
				/* Any success code (XR_SUCCESS, XR_FRAME_DISCARDED, XR_SESSION_LOSS_PENDING) begins a frame. */
				begun = true;
			}
		}
		if (app->frame_mode == FRAME_MODE_LOCAL) {
			if (!pace_locally(app, period_ns))
				return EXIT_INTERRUPTED;
			t = xr_now(app);
		}
		if (t <= 0) {
			note("error: no valid XrTime (the runtime has no XR_KHR_convert_timespec_time and sent no "
			     "session event time)");
			return EXIT_XR_ERROR;
		}

		r = locate_and_print(app, frame, t);
		if (XR_FAILED(r))
			return xr_fail("xrLocateSpace", r);

		if (begun) {
			XrFrameEndInfo ei;
			memset(&ei, 0, sizeof(ei));
			ei.type = XR_TYPE_FRAME_END_INFO;
			ei.displayTime = t;
			ei.environmentBlendMode = app->blend_mode;
			ei.layerCount = 0; /* headless: nothing to show */
			ei.layers = NULL;
			r = xrEndFrame(app->session, &ei);
			if (XR_FAILED(r))
				return xr_fail("xrEndFrame", r);
		}
		app->frames_done++;
	}
	return 0;
}

/* ------------------------------------------------------------------ shutdown / check */

static int shutdown_app(struct app *app)
{
	int rc = 0;
	if (app->session != XR_NULL_HANDLE && app->session_running && !is_terminal_state(app)) {
		if (app->state != XR_SESSION_STATE_STOPPING) {
			XrResult r = xrRequestExitSession(app->session);
			if (XR_FAILED(r))
				rc = xr_fail("xrRequestExitSession", r);
		}
		if (rc == 0 && wait_for_state(app, XR_SESSION_STATE_STOPPING, app->opt.timeout_ns, false)) {
			XrResult r = xrEndSession(app->session);
			if (XR_FAILED(r)) {
				rc = xr_fail("xrEndSession", r);
			} else {
				app->session_running = false;
				/* EXITING follows because we asked to exit; not required before destroying. */
				wait_for_state(app, XR_SESSION_STATE_EXITING, 1000LL * 1000000LL, false);
			}
		} else if (rc == 0) {
			note("warning: the session did not reach STOPPING (state %s); destroying it anyway",
			     state_str(app->state));
			rc = EXIT_XR_ERROR;
		}
	}
	if (app->base_space != XR_NULL_HANDLE)
		xrDestroySpace(app->base_space);
	if (app->view_space != XR_NULL_HANDLE)
		xrDestroySpace(app->view_space);
	if (app->session != XR_NULL_HANDLE)
		xrDestroySession(app->session);
	if (app->instance != XR_NULL_HANDLE)
		xrDestroyInstance(app->instance);
	app->base_space = app->view_space = XR_NULL_HANDLE;
	app->session = XR_NULL_HANDLE;
	app->instance = XR_NULL_HANDLE;
	return rc;
}

static int report_check(const struct app *app, int rc)
{
	const uint32_t want = app->opt.frames, done = app->frames_done;
	const unsigned pct = done ? (unsigned)((100ull * app->tracked) / done) : 0u;
	char stats[192];
	snprintf(stats, sizeof(stats), "frames=%" PRIu32 "/%" PRIu32 " tracked=%" PRIu32 " (%u%%) moved=%.4f m path=%.4f m",
	         done, want, app->tracked, pct, app->max_displacement, app->path_length);

	const char *reason = NULL;
	if (rc != 0 && done == 0)
		reason = "no frames (setup failed)";
	else if (rc != 0 || done < want)
		reason = "run aborted before all frames";
	else if ((uint64_t)app->tracked * 100u < (uint64_t)done * CHECK_TRACKED_PERCENT)
		reason = "too few VALID+TRACKED frames";
	else if (!(app->max_displacement > CHECK_MIN_MOVEMENT_M))
		reason = "position did not move more than 1 cm";

	if (reason != NULL) {
		printf("CHECK FAIL %s: %s\n", reason, stats);
		return rc != 0 ? rc : EXIT_CHECK_FAILED;
	}
	printf("CHECK PASS %s\n", stats);
	return 0;
}

int main(int argc, char **argv)
{
	struct app app;
	memset(&app, 0, sizeof(app));
	int rc = parse_args(argc, argv, &app.opt);
	if (rc >= 0)
		return rc;

	setvbuf(stdout, NULL, _IOLBF, 0); /* one POSE line at a time, also through pipes/ssh */
	install_signal_handlers();

	rc = create_instance(&app);
	if (rc == 0)
		rc = get_system(&app);
	if (rc == 0)
		rc = create_session(&app);
	if (rc == 0)
		rc = begin_session(&app);
	if (rc == 0) {
		rc = run_frame_loop(&app);
		note("%" PRIu32 " frames, %" PRIu32 " VALID+TRACKED; frame loop: %s", app.frames_done, app.tracked,
		     frame_mode_str(app.frame_mode));
	}

	/* Shut down (also after SIGINT/SIGTERM) and say how it went. */
	const bool had_session = app.session != XR_NULL_HANDLE;
	const int shutdown_rc = shutdown_app(&app);
	if (had_session) {
		if (shutdown_rc == 0)
			note("clean shutdown%s", g_stop ? " after SIGINT/SIGTERM" : "");
		else
			note("error: the session was not shut down cleanly (see above)");
	}
	if (rc == EXIT_INTERRUPTED || (rc == 0 && g_stop))
		rc = shutdown_rc == 0 ? EXIT_INTERRUPTED : EXIT_XR_ERROR; /* 130 only after a clean shutdown */
	else if (rc == 0)
		rc = shutdown_rc;
	if (app.opt.check)
		rc = report_check(&app, rc);
	return rc;
}
