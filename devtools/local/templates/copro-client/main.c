/*
 * @PSL_NAME@ - minimal pico-copro client (PSL local template "copro-client").
 *
 * LOCAL ONLY: pico-copro implements the Vivian coprocessor protocols from reverse engineering
 * (static analysis, unverified on hardware). Keep projects built on it local; do not publish them.
 *
 * What it does:
 *   1. unless --no-start: connects to the tracking service (brpc_tracking_svr) and starts head
 *      tracking with the vendor sequence (pc_tracking_start_head: setProperty, createDataChannel x4,
 *      START);
 *   2. opens the LiteQueue "SlamDataQueue" through pico-copro's SLAM reader and prints the newest
 *      head pose every --interval-ms, one machine-parsable line per pose:
 *        POSE n=<i> ts=<Vivian ns> pos=<x>,<y>,<z> quat=<x>,<y>,<z>,<w> status=<s> conf=<c>
 *      (pico-copro already converts to the app/OpenXR basis: right-handed, +Y up, -Z forward);
 *   3. sends STOP and disconnects (also on SIGINT/SIGTERM).
 *
 * PSL emulator: /dev/literpc* and /dev/lq come from copro-sim through an LD_PRELOAD shim. When
 * /etc/psl/emulator says "copro-sim" and the shim is not set up yet, the program re-executes itself
 * through psl-copro-env (package psl-copro-sim), as `psl copro` does for copro-cli. Real hardware
 * needs the stock kernel modules, a running Vivian and root (device node permissions).
 *
 * Exit codes: 0 ok, 1 error while reading, 2 bad usage, 3 coprocessor/queue not reachable,
 *             4 no pose within --timeout-ms, 130 interrupted.
 */
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <inttypes.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <pico_copro.h>

#ifndef APP_NAME
#define APP_NAME "@PSL_NAME@"
#endif
#ifndef APP_VERSION
#define APP_VERSION "0.1.0"
#endif

#define EMULATOR_MARKER "/etc/psl/emulator"
#define COPRO_ENV_WRAPPER "psl-copro-env"
#define NO_REEXEC_ENV "PSL_COPRO_CLIENT_NO_REEXEC"

struct options {
	uint32_t count;
	bool start;
	int interval_ms;
	int timeout_ms;
};

static volatile sig_atomic_t g_stop;

static void on_signal(int sig)
{
	(void)sig;
	g_stop = 1;
}

static int64_t mono_ms(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void sleep_ms(int ms)
{
	struct timespec ts = { ms / 1000, (long)(ms % 1000) * 1000000L };
	nanosleep(&ts, NULL); /* EINTR on a signal: fine, the loop checks g_stop */
}

/* In the PSL emulator with the copro-sim backend, run again under psl-copro-env (LD_PRELOAD shim). */
static void maybe_reexec_via_copro_env(int argc, char **argv)
{
	char marker[64] = "";
	if (getenv(NO_REEXEC_ENV) != NULL || getenv("COPRO_SIM_DIR") != NULL)
		return;
	FILE *f = fopen(EMULATOR_MARKER, "r");
	if (f == NULL)
		return;
	if (fgets(marker, sizeof(marker), f) == NULL)
		marker[0] = '\0';
	fclose(f);
	if (strncmp(marker, "copro-sim", 9) != 0)
		return;
	char **nargv = calloc((size_t)argc + 2, sizeof(*nargv));
	if (nargv == NULL)
		return;
	nargv[0] = (char *)COPRO_ENV_WRAPPER;
	for (int i = 0; i < argc; i++)
		nargv[i + 1] = argv[i];
	setenv(NO_REEXEC_ENV, "1", 1);
	fprintf(stderr, "%s: PSL emulator (copro-sim): re-running under %s\n", APP_NAME, COPRO_ENV_WRAPPER);
	execvp(COPRO_ENV_WRAPPER, nargv);
	fprintf(stderr, "%s: warning: cannot run %s (%s); is psl-copro-sim installed? continuing without it\n",
	        APP_NAME, COPRO_ENV_WRAPPER, strerror(errno));
	free(nargv);
}

static void usage(FILE *f)
{
	fprintf(f,
	        "usage: %s [--count N] [--no-start] [--interval-ms MS] [--timeout-ms MS]\n"
	        "  --count N         poses to print (default 20; 0 = until SIGINT/SIGTERM)\n"
	        "  --no-start        do not send START/STOP; only read the queue (when another client,\n"
	        "                    e.g. Monado's pico_swan driver, already runs tracking)\n"
	        "  --interval-ms MS  time between printed poses (default 20)\n"
	        "  --timeout-ms MS   give up when no new pose arrives for this long (default 5000)\n",
	        APP_NAME);
}

static bool parse_int(const char *s, long lo, long hi, long *out)
{
	char *end = NULL;
	errno = 0;
	long v = strtol(s, &end, 10);
	if (errno != 0 || end == s || *end != '\0' || v < lo || v > hi)
		return false;
	*out = v;
	return true;
}

static int parse_args(int argc, char **argv, struct options *o)
{
	o->count = 20;
	o->start = true;
	o->interval_ms = 20;
	o->timeout_ms = 5000;
	for (int i = 1; i < argc; i++) {
		const char *a = argv[i];
		const bool has_value = i + 1 < argc;
		long v = 0;
		if (!strcmp(a, "--help") || !strcmp(a, "-h")) {
			usage(stdout);
			return 0;
		} else if (!strcmp(a, "--version")) {
			printf("%s %s\n", APP_NAME, APP_VERSION);
			return 0;
		} else if (!strcmp(a, "--no-start")) {
			o->start = false;
		} else if (!strcmp(a, "--count") && has_value && parse_int(argv[i + 1], 0, 100000000L, &v)) {
			o->count = (uint32_t)v;
			i++;
		} else if (!strcmp(a, "--interval-ms") && has_value && parse_int(argv[i + 1], 0, 60000L, &v)) {
			o->interval_ms = (int)v;
			i++;
		} else if (!strcmp(a, "--timeout-ms") && has_value && parse_int(argv[i + 1], 1, 3600000L, &v)) {
			o->timeout_ms = (int)v;
			i++;
		} else {
			fprintf(stderr, "%s: bad or incomplete argument '%s'\n", APP_NAME, a);
			usage(stderr);
			return 2;
		}
	}
	return -1;
}

static void print_pose(uint32_t n, const struct pc_pose *p)
{
	printf("POSE n=%" PRIu32 " ts=%" PRId64 " pos=%.6f,%.6f,%.6f quat=%.6f,%.6f,%.6f,%.6f status=%u conf=%u\n", n,
	       p->timestamp_vivian, p->position[0], p->position[1], p->position[2], p->orientation[0],
	       p->orientation[1], p->orientation[2], p->orientation[3], (unsigned)p->status, (unsigned)p->confidence);
}

/* Read poses from SlamDataQueue until --count poses were printed. */
static int read_poses(const struct options *o)
{
	struct pc_slam_reader rd;
	int e = pc_slam_reader_open(&rd);
	if (e < 0) {
		fprintf(stderr, "%s: error: cannot open the LiteQueue SlamDataQueue: %s%s\n", APP_NAME, strerror(-e),
		        o->start ? "" : " (with --no-start the queue must already exist: is tracking running?)");
		return 3;
	}
	int rc = 0;
	uint32_t got = 0;
	int64_t last_pose = mono_ms();
	while (!g_stop && (o->count == 0 || got < o->count)) {
		struct pc_pose p;
		const int n = pc_slam_reader_latest(&rd, &p);
		if (n < 0) {
			fprintf(stderr, "%s: error: reading SlamDataQueue: %s\n", APP_NAME, strerror(-n));
			rc = 1;
			break;
		}
		if (n == 0) {
			if (mono_ms() - last_pose > o->timeout_ms) {
				fprintf(stderr, "%s: error: no new pose for %d ms (%" PRIu32 " printed)\n", APP_NAME,
				        o->timeout_ms, got);
				rc = 4;
				break;
			}
			sleep_ms(2);
			continue;
		}
		print_pose(got, &p);
		got++;
		last_pose = mono_ms();
		if (o->interval_ms > 0)
			sleep_ms(o->interval_ms);
	}
	pc_slam_reader_close(&rd);
	fprintf(stderr, "%s: %" PRIu32 " poses\n", APP_NAME, got);
	return rc;
}

int main(int argc, char **argv)
{
	struct options o;
	int rc = parse_args(argc, argv, &o);
	if (rc >= 0)
		return rc;
	maybe_reexec_via_copro_env(argc, argv);

	setvbuf(stdout, NULL, _IOLBF, 0);
	struct sigaction sa;
	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_signal;
	sigemptyset(&sa.sa_mask);
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);

	struct pc_tracking trk;
	bool connected = false, started = false;
	if (o.start) {
		int e = pc_tracking_open(&trk, PC_ALGO_HEAD_TRACKING, o.timeout_ms);
		if (e < 0) {
			fprintf(stderr, "%s: error: cannot reach %s on the coprocessor: %s\n", APP_NAME, PC_TRACKING_SERVER,
			        strerror(-e));
			return 3;
		}
		connected = true;
		e = pc_tracking_start_head(&trk);
		if (e < 0) {
			fprintf(stderr, "%s: error: starting head tracking failed: %s (ret=%d op_res=%d)\n", APP_NAME,
			        strerror(-e), trk.last_ret, trk.last_op_res);
			pc_tracking_close(&trk);
			return 3;
		}
		started = true;
		fprintf(stderr, "%s: head tracking started\n", APP_NAME);
	}

	rc = read_poses(&o);

	if (started) {
		int e = pc_tracking_stop(&trk);
		if (e < 0)
			fprintf(stderr, "%s: warning: STOP failed: %s\n", APP_NAME, strerror(-e));
		else
			fprintf(stderr, "%s: head tracking stopped\n", APP_NAME);
	}
	if (connected)
		pc_tracking_close(&trk);
	if (rc == 0 && g_stop)
		rc = 130;
	return rc;
}
