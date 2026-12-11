/*
 * @PSL_NAME@ - tiny heartbeat daemon for PICO Space Linux (generated from the PSL
 * "systemd-service" template).
 *
 * Writes one line to stdout every --interval seconds. Under systemd stdout goes to the journal
 * (journalctl -u @PSL_NAME@.service); when stdout is that journal stream ($JOURNAL_STREAM matches),
 * lines carry a "<N>" syslog priority prefix that journald turns into the message priority.
 * SIGTERM/SIGINT end the loop cleanly (exit 0), SIGHUP is logged (nothing to reload).
 *
 *   @PSL_NAME@ [--interval SECONDS] [--count N] [--message TEXT]
 */
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#ifndef APP_NAME
#define APP_NAME "@PSL_NAME@"
#endif
#ifndef APP_VERSION
#define APP_VERSION "0.1.0"
#endif

/* syslog priorities understood by journald on stdout (SyslogLevelPrefix=yes is the default) */
enum { PRIO_ERR = 3, PRIO_WARNING = 4, PRIO_NOTICE = 5, PRIO_INFO = 6 };

static volatile sig_atomic_t g_stop;
static volatile sig_atomic_t g_hup;
static bool g_journal; /* stdout is connected to the journal */

static void on_signal(int sig)
{
	if (sig == SIGHUP)
		g_hup = 1;
	else
		g_stop = 1;
}

/* systemd sets JOURNAL_STREAM=<device>:<inode> of the stream it connected to stdout/stderr. */
static bool stdout_is_journal(void)
{
	const char *js = getenv("JOURNAL_STREAM");
	struct stat st;
	unsigned long long dev = 0, ino = 0;
	if (js == NULL || sscanf(js, "%llu:%llu", &dev, &ino) != 2 || fstat(STDOUT_FILENO, &st) != 0)
		return false;
	return (unsigned long long)st.st_dev == dev && (unsigned long long)st.st_ino == ino;
}

__attribute__((format(printf, 2, 3))) static void logline(int prio, const char *fmt, ...)
{
	va_list ap;
	if (g_journal)
		printf("<%d>", prio);
	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
	putchar('\n');
	fflush(stdout);
}

static int64_t mono_ns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static void usage(FILE *f)
{
	fprintf(f,
	        "usage: %s [--interval SECONDS] [--count N] [--message TEXT]\n"
	        "  --interval SECONDS  time between heartbeats (default 5, fractions allowed)\n"
	        "  --count N           stop after N heartbeats (default 0 = run until SIGTERM)\n"
	        "  --message TEXT      text of each heartbeat line (default \"heartbeat\")\n",
	        APP_NAME);
}

int main(int argc, char **argv)
{
	double interval = 5.0;
	unsigned long long count = 0;
	const char *message = "heartbeat";

	for (int i = 1; i < argc; i++) {
		const char *a = argv[i];
		const bool has_value = i + 1 < argc;
		char *end = NULL;
		if (!strcmp(a, "--help") || !strcmp(a, "-h")) {
			usage(stdout);
			return 0;
		} else if (!strcmp(a, "--version")) {
			printf("%s %s\n", APP_NAME, APP_VERSION);
			return 0;
		} else if (!strcmp(a, "--interval") && has_value) {
			interval = strtod(argv[++i], &end);
			if (end == argv[i] || *end != '\0' || !(interval >= 0.01 && interval <= 86400.0)) {
				fprintf(stderr, "%s: --interval needs a number of seconds (0.01 .. 86400)\n", APP_NAME);
				return 2;
			}
		} else if (!strcmp(a, "--count") && has_value) {
			errno = 0;
			count = strtoull(argv[++i], &end, 10);
			if (errno != 0 || end == argv[i] || *end != '\0' || argv[i][0] == '-') {
				fprintf(stderr, "%s: --count needs a non-negative number\n", APP_NAME);
				return 2;
			}
		} else if (!strcmp(a, "--message") && has_value) {
			message = argv[++i];
		} else {
			fprintf(stderr, "%s: unknown or incomplete argument '%s'\n", APP_NAME, a);
			usage(stderr);
			return 2;
		}
	}

	struct sigaction sa;
	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_signal;
	sigemptyset(&sa.sa_mask);
	sigaction(SIGTERM, &sa, NULL);
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGHUP, &sa, NULL);

	g_journal = stdout_is_journal();
	logline(PRIO_NOTICE, "%s %s started (pid %ld, interval %.2f s%s)", APP_NAME, APP_VERSION, (long)getpid(),
	        interval, g_journal ? ", logging to the journal" : "");

	const int64_t period = (int64_t)(interval * 1e9);
	const int64_t start = mono_ns();
	int64_t next = start;
	unsigned long long n = 0;
	while (!g_stop && (count == 0 || n < count)) {
		n++;
		logline(PRIO_INFO, "%s n=%llu uptime=%.1fs", message, n, (double)(mono_ns() - start) / 1e9);
		if (count != 0 && n >= count)
			break;
		next += period;
		struct timespec ts;
		ts.tv_sec = (time_t)(next / 1000000000LL);
		ts.tv_nsec = (long)(next % 1000000000LL);
		/* Absolute deadline: no drift; a signal interrupts the sleep. */
		while (!g_stop && clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR) {
			if (g_hup) {
				g_hup = 0;
				logline(PRIO_NOTICE, "SIGHUP received (nothing to reload)");
			}
		}
	}
	logline(g_stop ? PRIO_NOTICE : PRIO_INFO, "%s stopping after %llu heartbeats%s", APP_NAME, n,
	        g_stop ? " (signal)" : "");
	return 0;
}
