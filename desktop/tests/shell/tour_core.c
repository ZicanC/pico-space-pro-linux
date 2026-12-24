// SPDX-License-Identifier: BSL-1.0
/*
 * tour_core - the rules engine of psl-spaced (shell_core.c) on standard input and output, so that a test
 * in Python can play a recording into it without OpenXR, Monado and sway. One command per line, events and nodes
 * come back as JSON lines, "." ends the answer to every command.
 *
 *   frame T HEAD_VALID p3 q4 GAZE_VALID o3 d3, then twice (left, right): TRACKED PINCH p3 PALM_VALID p3 n3 f3 OPEN
 *   add ID KIND W H            remove ID          size ID W H         region ID NAME KIND X Y W H
 *   attach ID PARENT X Y below|above LIFT         show ID [FROM]      hide ID
 *   place ID [FROM]            min ID 0|1         raise ID            lock ID 0|1       split ID
 *   key NAME down|up T         space N            mode open|shut|setup                  nodes
 */
#include "../../src/psl-spaced/shell_core.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static struct sc core;
static bool named; // the space the user is in has its number (3.12)

static const char *
name_of(int n)
{
	return n >= 0 ? core.nodes[n].id : "";
}

static void
print_events(void)
{
	struct sc_event e;
	while (sc_event_next(&core, &e)) {
		const char *region = e.node >= 0 && e.region >= 0 ? core.nodes[e.node].regions[e.region].name : "";
		const char *with = e.type == SC_EV_JOIN ? name_of(e.other) : "";
		printf("{\"event\":\"%s\",\"t\":%.6f,\"object\":\"%s\",\"with\":\"%s\",\"region\":\"%s\",\"corner\":%d,\"x\":%.3f,\"y\":%.3f,"
		       "\"dx\":%.3f,\"dy\":%.3f,\"w\":%.3f,\"h\":%.3f,\"on\":%d,\"held\":%d,\"phase\":\"%s\",\"by\":\"%s\",\"why\":\"%s\","
		       "\"action\":\"%s\"}\n",
		       sc_event_name(e.type), e.t, name_of(e.node), with, region, e.type == SC_EV_WINDOW_RESIZE ? e.corner : -1, e.x, e.y,
		       e.dx, e.dy, e.w_dp, e.h_dp, e.flag, e.held, sc_phase_name(e.phase), sc_source_name(e.by), sc_reason_name(e.reason),
		       sc_action_name(e.action));
	}
}

static void
print_nodes(void)
{
	for (int i = 0; i < SC_MAX_NODES; i++) {
		const struct sc_node *n = &core.nodes[i];
		if (!n->used) {
			continue;
		}
		struct sc_pose p = n->pose;
		double mpdp = n->mpdp;
		if (n->placed) {
			sc_node_drawn(&core, i, &p, &mpdp);
		}
		printf("{\"id\":\"%s\",\"kind\":\"%s\",\"visible\":%s,\"p\":[%.9g,%.9g,%.9g],\"q\":[%.9g,%.9g,%.9g,%.9g],\"w_m\":%.9g,"
		       "\"h_m\":%.9g,\"w\":%g,\"h\":%g}\n",
		       n->id, sc_kind_name(n->kind), n->visible ? "true" : "false", p.p[0], p.p[1], p.p[2], p.q[0], p.q[1], p.q[2], p.q[3],
		       n->w_dp * mpdp, n->h_dp * mpdp, n->w_dp, n->h_dp);
	}
}

static double
num(void)
{
	const char *w = strtok(NULL, " ");
	return w ? strtod(w, NULL) : 0.0;
}

static void
nums(double *out, int n)
{
	for (int i = 0; i < n; i++) {
		out[i] = num();
	}
}

static void
frame(void)
{
	struct sc_input in;
	memset(&in, 0, sizeof(in));
	in.t = num();
	in.head_valid = num() != 0.0;
	nums(in.head.p, 3);
	nums(in.head.q, 4);
	in.gaze_valid = num() != 0.0;
	nums(in.gaze_o, 3);
	nums(in.gaze_d, 3);
	for (int i = 0; i < 2; i++) {
		struct sc_hand_in *h = &in.hand[i];
		h->tracked = num() != 0.0;
		h->pinch_m = num();
		nums(h->pinch_p, 3);
		h->palm_valid = num() != 0.0;
		nums(h->palm_p, 3);
		nums(h->palm_n, 3);
		nums(h->palm_f, 3);
		h->open = num();
	}
	sc_step(&core, &in);
}

static int
node(const char *id)
{
	int n = id ? sc_node_find(&core, id) : -1;
	if (id && n < 0) {
		fprintf(stderr, "tour_core: no node %s\n", id);
	}
	return n;
}

static void
command(char *line)
{
	const char *verb = strtok(line, " ");
	if (!verb) {
		return;
	}
	if (!strcmp(verb, "frame")) {
		frame();
		return;
	}
	if (!strcmp(verb, "nodes")) {
		print_nodes();
		return;
	}
	const char *id = strtok(NULL, " ");
	if (!strcmp(verb, "key")) {
		const char *how = strtok(NULL, " ");
		double t = num();
		sc_key(&core, (enum sc_key)sc_key_from_name(id), how && !strcmp(how, "down"), t);
		return;
	}
	if (!strcmp(verb, "space")) { // as psl-spaced takes the message of psl-shell: at first it only gives the space a number
		(named ? sc_space : sc_space_name)(&core, id ? atoi(id) : 0);
		named = true;
		return;
	}
	if (!strcmp(verb, "mode")) {
		sc_set_mode(&core, (enum sc_mode)sc_mode_from_name(id));
		return;
	}
	if (!strcmp(verb, "add")) {
		int n = sc_node_add(&core, id, (enum sc_kind)sc_kind_from_name(strtok(NULL, " ")));
		double w = num(), h = num();
		sc_node_size(&core, n, w, h);
		return;
	}
	int n = node(id);
	if (n < 0) {
		return;
	}
	if (!strcmp(verb, "remove")) {
		sc_node_remove(&core, n);
	} else if (!strcmp(verb, "size")) {
		double w = num(), h = num();
		sc_node_size(&core, n, w, h);
	} else if (!strcmp(verb, "region")) { // adds one
		struct sc_region r[SC_MAX_REGIONS];
		int count = core.nodes[n].nregions;
		memcpy(r, core.nodes[n].regions, sizeof(r));
		if (count < SC_MAX_REGIONS) {
			snprintf(r[count].name, sizeof(r[count].name), "%s", strtok(NULL, " "));
			r[count].kind = (enum sc_region_kind)sc_region_kind_from_name(strtok(NULL, " "));
			double box[4];
			nums(box, 4);
			r[count].x = box[0], r[count].y = box[1], r[count].w = box[2], r[count].h = box[3];
			sc_node_regions(&core, n, r, count + 1);
		}
	} else if (!strcmp(verb, "attach")) {
		int parent = node(strtok(NULL, " "));
		double x = num(), y = num();
		const char *align = strtok(NULL, " ");
		sc_node_attach(&core, n, parent, x, y, align && !strcmp(align, "above") ? SC_ABOVE : SC_BELOW, num());
	} else if (!strcmp(verb, "show")) {
		sc_show(&core, n, node(strtok(NULL, " ")));
	} else if (!strcmp(verb, "hide")) {
		sc_hide(&core, n);
	} else if (!strcmp(verb, "place")) {
		sc_window_place(&core, n, node(strtok(NULL, " ")));
	} else if (!strcmp(verb, "min")) {
		sc_window_min(&core, n, num() != 0.0);
	} else if (!strcmp(verb, "raise")) {
		sc_window_raise(&core, n, -1);
	} else if (!strcmp(verb, "lock")) {
		sc_window_lock(&core, n, num() != 0.0);
	} else if (!strcmp(verb, "split")) {
		sc_window_split(&core, n);
	} else {
		fprintf(stderr, "tour_core: unknown command %s\n", verb);
	}
}

int
main(void)
{
	static char line[8192];
	sc_init(&core);
	while (fgets(line, sizeof(line), stdin)) {
		line[strcspn(line, "\n")] = 0;
		command(line);
		print_events();
		printf(".\n");
		fflush(stdout);
	}
	return 0;
}
