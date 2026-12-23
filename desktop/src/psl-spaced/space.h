// SPDX-License-Identifier: BSL-1.0
/*
 * psl-spaced, second part: what happens in space besides showing the windows.
 *
 *   - the frame-stepped simulation clock of the pico_swan driver (a recording is replayed,
 *     one step per frame of this application), see simulator/docs/backend-replay.md
 *   - gaze, hand and controller input and the rules for grabbing and dragging windows with
 *     them, see desktop/docs/03-interaction.md
 *   - the events stream (docs/simulator/conventions.md)
 *   - windows anchored to a plane of the room file
 *   - the on-screen keyboard panel
 *
 * Everything here is off unless it is asked for:
 *   PSL_SPACED_SIM_CLOCK=1|PATH   step the driver's frame clock (PATH: the clock socket)
 *   PSL_SPACED_INPUT=LIST         comma separated: gaze, hands, controllers (with the shell: all of them)
 *   PSL_SPACED_ROOM=FILE          room file (psl-room), for anchor=plane:ID
 *   PSL_SPACED_EVENTS=FILE        events stream (JSON Lines), default $XDG_RUNTIME_DIR/psl-desktop/events.jsonl; with the
 *                                 shell: none unless this is set
 *
 * This file is included by psl-spaced.c and uses its globals and helpers. The clock, the input and the
 * events file also serve the shell (shell.h), which has rules of its own.
 */

#define SP_MAX_PLANES 96
#define SP_RAY_MAX_M 10.0
// Hands: thumb tip to index tip distance (metres). Controllers: trigger value. Both with hysteresis.
#define SP_PINCH_CLOSE 0.025
#define SP_PINCH_OPEN 0.045
#define SP_TRIGGER_CLOSE 0.7
#define SP_TRIGGER_OPEN 0.3
// A held window moved if a component of its pose changed by more than this (metres, or a
// quaternion component). Hand joints arrive as single precision numbers relative to the head:
// a hand that stands still jitters by about 1e-7 m.
#define SP_MOVE_EPS 1e-6
#define SP_SUMMON_DROP_M 0.10 // a summoned window's centre is this far below the head
#define SP_KBD_ID "keyboard"
#define SP_KBD_W 640
#define SP_KBD_H 240
#define SP_KBD_COLS 10
#define SP_KBD_ROWS 4

struct sp_plane
{
	char id[48];
	double c[3], q[4]; // frame of the plane in the room: origin in its centre, +X along u, +Z along the normal
};

struct sp_pose
{
	double p[3], q[4];
};

enum
{
	SP_HAND_LEFT,
	SP_HAND_RIGHT,
	SP_CTRL_LEFT,
	SP_CTRL_RIGHT,
	SP_EFFECTORS,
};

static const char *const sp_effector_names[SP_EFFECTORS] = {"hand_left", "hand_right", "ctrl_left", "ctrl_right"};

struct sp_effector
{
	bool tracked;
	bool closed;
	struct sp_pose pose; // hands: grab point (orientation unused); controllers: aim pose
	double grip;         // hands: pinch distance; controllers: trigger value
	struct window *held;
	double grab_point[3];   // hands: grab point when the window was grabbed
	double grab_pos[3];     // hands: window position (room frame) when it was grabbed
	struct sp_pose grab_rel; // controllers: window pose relative to the aim pose when it was grabbed
};

static struct
{
	// configuration
	char clock_path[256], room_path[256], events_path[256];
	bool want_clock, want_gaze, want_hands, want_ctrl, want_layers;

	// simulation clock
	int clock_fd;
	bool clock_on, clock_started, clock_first, clock_ended;
	// Frames of the recording to stop at ("simclock hold"): the frame is processed and submitted,
	// then the clock is not stepped and no input is read until "simclock release". What is on the
	// display meanwhile is that frame: the head pose of the driver stays where the clock is.
	unsigned long long hold_at[16], clock_held;
	int nhold;
	unsigned long holds_done;
	bool live; // this frame reads the inputs (and, in a replay, is a frame of the recording)
	unsigned long long clock_frame, clock_total;
	long long clock_time;

	// OpenXR input
	bool have_gaze, have_hands, have_ctrl, focused;
	bool have_fade;   // layers can have a colour scale
	bool have_around; // a layer can be all around the user
	XrActionSet action_set;
	XrPath hand_path[2];
	XrAction aim, trigger, stick, gaze;
	XrSpace aim_space[2], gaze_space;
	XrHandTrackerEXT tracker[2];
	PFN_xrCreateHandTrackerEXT create_hand_tracker;
	PFN_xrLocateHandJointsEXT locate_hand_joints;

	// this frame
	bool gaze_valid;
	double gaze_origin[3], gaze_dir[3];
	struct sp_effector eff[SP_EFFECTORS];
	XrHandJointLocationEXT joints[2][XR_HAND_JOINT_COUNT_EXT]; // of the hands
	double stick_y[2];                                         // thumbsticks (shell only)
	struct window *hover;

	// room
	struct sp_plane planes[SP_MAX_PLANES];
	int nplanes;

	FILE *events;
	unsigned long nevents;

	// Keys waiting to be typed on this program's virtual keyboard, one at a time: down, a
	// short hold, up, a short gap.
	char keys[128];
	int nkeys;
	struct zwp_virtual_keyboard_v1 *vkbd;
	int key_state; // 0 idle, 1 a key is down, 2 the gap after a key
	uint32_t key_code;
	int64_t key_since_ns, key_last_ns;
	unsigned long keys_typed, keys_failed;
} sp = {.clock_fd = -1};

/*
 * Poses.
 */

static void
sp_pose_mul(const struct sp_pose *a, const struct sp_pose *b, struct sp_pose *out) // out = a ∘ b
{
	struct sp_pose r;
	quat_rotate(a->q, b->p, r.p);
	for (int i = 0; i < 3; i++) {
		r.p[i] += a->p[i];
	}
	quat_mul(a->q, b->q, r.q);
	quat_normalize(r.q);
	*out = r;
}

static void
sp_pose_inv(const struct sp_pose *a, struct sp_pose *out)
{
	struct sp_pose r;
	r.q[0] = -a->q[0];
	r.q[1] = -a->q[1];
	r.q[2] = -a->q[2];
	r.q[3] = a->q[3];
	double n[3] = {-a->p[0], -a->p[1], -a->p[2]};
	quat_rotate(r.q, n, r.p);
	*out = r;
}

static void
sp_from_xr(const XrPosef *x, struct sp_pose *p)
{
	p->p[0] = x->position.x;
	p->p[1] = x->position.y;
	p->p[2] = x->position.z;
	p->q[0] = x->orientation.x;
	p->q[1] = x->orientation.y;
	p->q[2] = x->orientation.z;
	p->q[3] = x->orientation.w;
}

static const struct sp_plane *
sp_plane_find(const char *id)
{
	for (int i = 0; i < sp.nplanes; i++) {
		if (!strcmp(sp.planes[i].id, id)) {
			return &sp.planes[i];
		}
	}
	return NULL;
}

// The frame a window pose is relative to, in the room frame. false: not known now (a plane that
// is not in the room file, or head anchored while the head pose is unknown).
static bool
sp_anchor_frame(const struct window *w, struct sp_pose *out)
{
	if (w->anchor == ANCHOR_ROOM) {
		*out = (struct sp_pose){{0, 0, 0}, {0, 0, 0, 1}};
		return true;
	}
	if (w->anchor == ANCHOR_HEAD) {
		if (!g.head_valid) {
			return false;
		}
		sp_from_xr(&g.head, out);
		return true;
	}
	const struct sp_plane *pl = sp_plane_find(w->plane);
	if (!pl) {
		return false;
	}
	memcpy(out->p, pl->c, sizeof(out->p));
	memcpy(out->q, pl->q, sizeof(out->q));
	return true;
}

static bool
sp_window_room_pose(const struct window *w, struct sp_pose *out)
{
	struct sp_pose frame, local;
	if (!sp_anchor_frame(w, &frame)) {
		return false;
	}
	memcpy(local.p, w->pos, sizeof(local.p));
	memcpy(local.q, w->ori, sizeof(local.q));
	sp_pose_mul(&frame, &local, out);
	return true;
}

static bool
sp_window_set_room_pose(struct window *w, const struct sp_pose *room)
{
	struct sp_pose frame, inv, local;
	if (!sp_anchor_frame(w, &frame)) {
		return false;
	}
	sp_pose_inv(&frame, &inv);
	sp_pose_mul(&inv, room, &local);
	memcpy(w->pos, local.p, sizeof(local.p));
	memcpy(w->ori, local.q, sizeof(local.q));
	return true;
}

static void
sp_window_size(const struct window *w, double *wm, double *hm)
{
	uint32_t pw = w->sc_w ? w->sc_w : (uint32_t)w->want_w, ph = w->sc_h ? w->sc_h : (uint32_t)w->want_h;
	*wm = w->width_m;
	*hm = w->width_m * (double)ph / (double)pw;
}

static bool
sp_window_shown(const struct window *w)
{
	return w->used && !w->hidden && w->has_image && (w->builtin || w->output_name[0]);
}

// Where a ray meets the front of a window. Returns the distance along the ray, or -1.
static double
sp_ray_window(const double o[3], const double d[3], const struct window *w, double *u, double *v)
{
	struct sp_pose room;
	if (!sp_window_shown(w) || window_is_note(w) || !sp_window_room_pose(w, &room)) {
		return -1; // not shown; or the notification panel, which is only looked at
	}
	const double z[3] = {0, 0, 1};
	double n[3];
	quat_rotate(room.q, z, n);
	double den = d[0] * n[0] + d[1] * n[1] + d[2] * n[2];
	if (den > -1e-6) {
		return -1; // parallel, or looking at the back
	}
	double rel[3] = {room.p[0] - o[0], room.p[1] - o[1], room.p[2] - o[2]};
	double t = (rel[0] * n[0] + rel[1] * n[1] + rel[2] * n[2]) / den;
	if (t <= 0 || t > SP_RAY_MAX_M) {
		return -1;
	}
	double hit[3] = {o[0] + d[0] * t - room.p[0], o[1] + d[1] * t - room.p[1], o[2] + d[2] * t - room.p[2]};
	double qc[4] = {-room.q[0], -room.q[1], -room.q[2], room.q[3]}, local[3];
	quat_rotate(qc, hit, local);
	double wm, hm;
	sp_window_size(w, &wm, &hm);
	double uu = local[0] / wm + 0.5, vv = 0.5 - local[1] / hm;
	if (uu < 0 || uu > 1 || vv < 0 || vv > 1) {
		return -1;
	}
	*u = uu;
	*v = vv;
	return t;
}

// The nearest window a ray hits (windows later in the table win ties: they are drawn on top).
static struct window *
sp_ray_pick(const double o[3], const double d[3], double *u, double *v)
{
	struct window *best = NULL;
	double best_t = 0;
	for (int i = 0; i < MAX_WINDOWS; i++) {
		double uu, vv, t = sp_ray_window(o, d, &g.windows[i], &uu, &vv);
		if (t > 0 && (!best || t <= best_t)) {
			best = &g.windows[i];
			best_t = t;
			*u = uu;
			*v = vv;
		}
	}
	return best;
}

/*
 * Events stream.
 */

static void
sp_event_begin(const char *type, const char *object)
{
	if (!sp.events) {
		return;
	}
	long long t = sp.clock_on ? sp.clock_time : (long long)ts_ns(now_mono());
	unsigned long long frame = sp.clock_on ? sp.clock_frame : g.frames + 1;
	fprintf(sp.events, "{\"t\":%lld,\"frame\":%llu,\"type\":\"%s\",\"object\":\"%s\"", t, frame, type, object);
	sp.nevents++;
}

static void
sp_event_str(const char *key, const char *value)
{
	if (sp.events) {
		fprintf(sp.events, ",\"%s\":\"%s\"", key, value);
	}
}

static void
sp_event_pose(const struct window *w)
{
	if (sp.events) {
		fprintf(sp.events, ",\"anchor\":\"%s%s\",\"p\":[%.9g,%.9g,%.9g],\"q\":[%.9g,%.9g,%.9g,%.9g],\"width\":%.9g",
		        w->anchor == ANCHOR_HEAD ? "head" : w->anchor == ANCHOR_PLANE ? "plane:" : "room",
		        w->anchor == ANCHOR_PLANE ? w->plane : "", w->pos[0], w->pos[1], w->pos[2], w->ori[0], w->ori[1],
		        w->ori[2], w->ori[3], w->width_m);
	}
}

static void
sp_event_end(void)
{
	if (sp.events) {
		fputs("}\n", sp.events);
		fflush(sp.events);
	}
}

// A window changed because of a command (not during a drag).
static void
sp_event_window_changed(const struct window *w)
{
	sp_event_begin("window_move", w->id);
	sp_event_str("by", "command");
	sp_event_pose(w);
	sp_event_end();
}

/*
 * Room file: only the planes are read. A plane is any JSON object with "id", "center", "normal"
 * and "u" (simulator/docs/room-format.md); the scanner below walks the whole file and does not
 * care where such objects are.
 */

struct sp_json
{
	const char *p, *end;
	bool bad;
};

static void
sp_json_ws(struct sp_json *j)
{
	while (j->p < j->end && (*j->p == ' ' || *j->p == '\t' || *j->p == '\n' || *j->p == '\r')) {
		j->p++;
	}
}

static bool
sp_json_string(struct sp_json *j, char *out, size_t cap)
{
	size_t n = 0;
	if (j->p >= j->end || *j->p != '"') {
		j->bad = true;
		return false;
	}
	j->p++;
	while (j->p < j->end && *j->p != '"') {
		char c = *j->p++;
		if (c == '\\' && j->p < j->end) {
			c = *j->p++;
		}
		if (out && n + 1 < cap) {
			out[n++] = c;
		}
	}
	if (j->p >= j->end) {
		j->bad = true;
		return false;
	}
	j->p++;
	if (out) {
		out[n] = 0;
	}
	return true;
}

static void sp_json_value(struct sp_json *j, double *vec, int *nvec, char *str, size_t cap);

static void
sp_json_object(struct sp_json *j)
{
	char id[48] = "";
	double c[3] = {0, 0, 0}, nrm[3] = {0, 0, 1}, u[3] = {1, 0, 0};
	int have = 0;
	j->p++; // {
	sp_json_ws(j);
	while (!j->bad && j->p < j->end && *j->p != '}') {
		char key[32] = "";
		if (!sp_json_string(j, key, sizeof(key))) {
			return;
		}
		sp_json_ws(j);
		if (j->p >= j->end || *j->p != ':') {
			j->bad = true;
			return;
		}
		j->p++;
		double vec[3];
		int nvec = -1;
		char str[48] = "";
		sp_json_value(j, vec, &nvec, str, sizeof(str));
		if (!strcmp(key, "id") && str[0]) {
			snprintf(id, sizeof(id), "%s", str);
			have |= 1;
		} else if (!strcmp(key, "center") && nvec == 3) {
			memcpy(c, vec, sizeof(c));
			have |= 2;
		} else if (!strcmp(key, "normal") && nvec == 3) {
			memcpy(nrm, vec, sizeof(nrm));
			have |= 4;
		} else if (!strcmp(key, "u") && nvec == 3) {
			memcpy(u, vec, sizeof(u));
			have |= 8;
		}
		sp_json_ws(j);
		if (j->p < j->end && *j->p == ',') {
			j->p++;
			sp_json_ws(j);
		}
	}
	if (j->p < j->end) {
		j->p++; // }
	}
	if (have == 15 && sp.nplanes < SP_MAX_PLANES && !sp_plane_find(id)) {
		struct sp_plane *pl = &sp.planes[sp.nplanes++];
		snprintf(pl->id, sizeof(pl->id), "%s", id);
		memcpy(pl->c, c, sizeof(c));
		// Rotation with columns x = u, y = normal x u, z = normal, as a quaternion.
		double y[3] = {nrm[1] * u[2] - nrm[2] * u[1], nrm[2] * u[0] - nrm[0] * u[2], nrm[0] * u[1] - nrm[1] * u[0]};
		double m00 = u[0], m10 = u[1], m20 = u[2], m01 = y[0], m11 = y[1], m21 = y[2], m02 = nrm[0], m12 = nrm[1], m22 = nrm[2];
		double tr = m00 + m11 + m22, q[4];
		if (tr > 0) {
			double s = sqrt(tr + 1.0) * 2;
			q[3] = 0.25 * s;
			q[0] = (m21 - m12) / s;
			q[1] = (m02 - m20) / s;
			q[2] = (m10 - m01) / s;
		} else if (m00 > m11 && m00 > m22) {
			double s = sqrt(1.0 + m00 - m11 - m22) * 2;
			q[3] = (m21 - m12) / s;
			q[0] = 0.25 * s;
			q[1] = (m01 + m10) / s;
			q[2] = (m02 + m20) / s;
		} else if (m11 > m22) {
			double s = sqrt(1.0 + m11 - m00 - m22) * 2;
			q[3] = (m02 - m20) / s;
			q[0] = (m01 + m10) / s;
			q[1] = 0.25 * s;
			q[2] = (m12 + m21) / s;
		} else {
			double s = sqrt(1.0 + m22 - m00 - m11) * 2;
			q[3] = (m10 - m01) / s;
			q[0] = (m02 + m20) / s;
			q[1] = (m12 + m21) / s;
			q[2] = 0.25 * s;
		}
		quat_normalize(q);
		memcpy(pl->q, q, sizeof(q));
	}
}

// Parse one JSON value. Arrays of up to three numbers are returned in vec (nvec = their count,
// -1 otherwise), strings in str.
static void
sp_json_value(struct sp_json *j, double *vec, int *nvec, char *str, size_t cap)
{
	sp_json_ws(j);
	if (j->bad || j->p >= j->end) {
		j->bad = true;
		return;
	}
	char c = *j->p;
	if (c == '{') {
		sp_json_object(j);
	} else if (c == '[') {
		int n = 0;
		bool numbers = true;
		j->p++;
		sp_json_ws(j);
		while (!j->bad && j->p < j->end && *j->p != ']') {
			if ((*j->p == '-' || (*j->p >= '0' && *j->p <= '9')) && numbers) {
				char *end = NULL;
				double d = strtod(j->p, &end);
				if (end == j->p) {
					j->bad = true;
					return;
				}
				j->p = end;
				if (n < 3) {
					vec[n] = d;
				}
				n++;
			} else {
				double v2[3];
				int n2;
				numbers = false;
				sp_json_value(j, v2, &n2, NULL, 0);
			}
			sp_json_ws(j);
			if (j->p < j->end && *j->p == ',') {
				j->p++;
				sp_json_ws(j);
			}
		}
		if (j->p < j->end) {
			j->p++;
		}
		*nvec = numbers ? n : -1;
	} else if (c == '"') {
		sp_json_string(j, str, cap);
	} else { // number, true, false, null
		while (j->p < j->end && *j->p != ',' && *j->p != '}' && *j->p != ']' && *j->p != ' ' && *j->p != '\n' &&
		       *j->p != '\r' && *j->p != '\t') {
			j->p++;
		}
	}
}

static void
sp_room_load(void)
{
	if (!sp.room_path[0]) {
		return;
	}
	FILE *f = fopen(sp.room_path, "rb");
	if (!f) {
		logmsg("room: cannot open %s: %s", sp.room_path, strerror(errno));
		return;
	}
	static char buf[1 << 20];
	size_t n = fread(buf, 1, sizeof(buf) - 1, f);
	fclose(f);
	struct sp_json j = {buf, buf + n, false};
	double vec[3];
	int nvec;
	sp_json_value(&j, vec, &nvec, NULL, 0);
	logmsg("room: %d planes from %s%s", sp.nplanes, sp.room_path, j.bad ? " (the file is not well formed JSON)" : "");
}

/*
 * Simulation clock (frame stepped): one text request per line on a unix socket of the driver.
 */

static bool
sp_clock_request(const char *req, char *out, size_t cap)
{
	char line[64];
	int n = snprintf(line, sizeof(line), "%s\n", req);
	if (send(sp.clock_fd, line, (size_t)n, MSG_NOSIGNAL) != n) {
		return false;
	}
	size_t len = 0;
	while (len < cap - 1) {
		ssize_t r = recv(sp.clock_fd, out + len, 1, 0);
		if (r <= 0) {
			return false;
		}
		if (out[len] == '\n') {
			break;
		}
		len++;
	}
	out[len] = 0;
	return strncmp(out, "error", 5) != 0;
}

static bool
sp_clock_step(void)
{
	char rsp[256];
	unsigned status = 99;
	unsigned long long f = 0;
	long long t = 0;
	if (!sp_clock_request("step", rsp, sizeof(rsp)) || sscanf(rsp, "step status=%u frame=%llu sim_time_ns=%lld", &status, &f, &t) != 3 ||
	    status > 1) {
		DIE("simulation clock: unexpected answer to step: %s", rsp);
	}
	if (status == 1) {
		if (!sp.clock_ended) {
			logmsg("simulation clock: the recording has ended at frame %llu", sp.clock_frame);
		}
		sp.clock_ended = true;
		return false;
	}
	sp.clock_frame = f;
	sp.clock_time = t;
	return true;
}

// Connect to the driver's clock. It exists once the runtime runs with PICO_SWAN_SIM_CLOCK=frame.
static void
sp_clock_open(void)
{
	if (!sp.want_clock) {
		return;
	}
	struct sockaddr_un a = {.sun_family = AF_UNIX};
	if (strlen(sp.clock_path) >= sizeof(a.sun_path)) {
		DIE("simulation clock: socket path too long");
	}
	strcpy(a.sun_path, sp.clock_path);
	sp.clock_fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
	if (sp.clock_fd < 0 || connect(sp.clock_fd, (struct sockaddr *)&a, sizeof(a)) != 0) {
		DIE("simulation clock: cannot connect to %s: %s (is PICO_SWAN_SIM_CLOCK=frame set for the runtime?)", sp.clock_path,
		    strerror(errno));
	}
	char rsp[512], advance[16] = "", inputs[65] = "";
	unsigned status = 99;
	unsigned long long interval = 0, frames = 0, duration = 0, frame = 0;
	long long sim_t = 0, epoch = 0;
	if (!sp_clock_request("info", rsp, sizeof(rsp)) ||
	    sscanf(rsp, "info status=%u advance=%15s interval_ns=%llu frames=%llu duration_ns=%llu frame=%llu sim_time_ns=%lld epoch_ns=%lld inputs=%64s",
	           &status, advance, &interval, &frames, &duration, &frame, &sim_t, &epoch, inputs) != 9 ||
	    status != 0 || strcmp(advance, "frame")) {
		DIE("simulation clock: need a recording that advances by frame, got: %s", rsp);
	}
	sp.clock_on = true;
	sp.clock_total = frames;
	sp.clock_frame = frame;
	sp.clock_time = sim_t;
	logmsg("simulation clock: recording %s, %llu frames, interval %llu ns; at frame %llu", inputs, frames, interval, frame);
	// The first frame of the recording right away: the head pose is defined from the start. The
	// rest of the recording waits for "simclock start".
	if (frame == 0) {
		sp_clock_step();
	}
}

/*
 * OpenXR input.
 */

static bool
sp_have_ext(const XrExtensionProperties *props, uint32_t n, const char *name)
{
	for (uint32_t i = 0; i < n; i++) {
		if (!strcmp(props[i].extensionName, name)) {
			return true;
		}
	}
	return false;
}

// Extensions to enable when the instance is created. Returns how many were added to names.
static uint32_t
sp_extensions(const char **names, uint32_t cap)
{
	static XrExtensionProperties props[256];
	uint32_t n = 0, count = 0;
	if (!sp.want_gaze && !sp.want_hands && !sp.want_ctrl && !sp.want_layers) {
		return 0;
	}
	for (int i = 0; i < 256; i++) {
		props[i] = (XrExtensionProperties){.type = XR_TYPE_EXTENSION_PROPERTIES};
	}
	if (XR_FAILED(xrEnumerateInstanceExtensionProperties(NULL, 256, &n, props))) {
		return 0;
	}
	sp.have_gaze = sp.want_gaze && sp_have_ext(props, n, XR_EXT_EYE_GAZE_INTERACTION_EXTENSION_NAME);
	sp.have_hands = sp.want_hands && sp_have_ext(props, n, XR_EXT_HAND_TRACKING_EXTENSION_NAME);
	sp.have_ctrl = sp.want_ctrl && sp_have_ext(props, n, XR_BD_CONTROLLER_INTERACTION_EXTENSION_NAME);
	if (sp.have_gaze && count < cap) {
		names[count++] = XR_EXT_EYE_GAZE_INTERACTION_EXTENSION_NAME;
	}
	if (sp.have_hands && count < cap) {
		names[count++] = XR_EXT_HAND_TRACKING_EXTENSION_NAME;
	}
	if (sp.have_ctrl && count < cap) {
		names[count++] = XR_BD_CONTROLLER_INTERACTION_EXTENSION_NAME;
	}
	sp.have_fade = sp.want_layers && count < cap && sp_have_ext(props, n, XR_KHR_COMPOSITION_LAYER_COLOR_SCALE_BIAS_EXTENSION_NAME);
	if (sp.have_fade) {
		names[count++] = XR_KHR_COMPOSITION_LAYER_COLOR_SCALE_BIAS_EXTENSION_NAME;
	}
	sp.have_around = sp.want_layers && count < cap && sp_have_ext(props, n, XR_KHR_COMPOSITION_LAYER_EQUIRECT2_EXTENSION_NAME);
	if (sp.have_around) {
		names[count++] = XR_KHR_COMPOSITION_LAYER_EQUIRECT2_EXTENSION_NAME;
	}
	return count;
}

static XrPath
sp_path(const char *s)
{
	XrPath p;
	XR_MUST(xrStringToPath(g.instance, s, &p), "xrStringToPath");
	return p;
}

static XrAction
sp_action(const char *name, XrActionType type, bool per_hand)
{
	XrActionCreateInfo ci = {.type = XR_TYPE_ACTION_CREATE_INFO, .actionType = type};
	snprintf(ci.actionName, sizeof(ci.actionName), "%s", name);
	snprintf(ci.localizedActionName, sizeof(ci.localizedActionName), "%s", name);
	if (per_hand) {
		ci.countSubactionPaths = 2;
		ci.subactionPaths = sp.hand_path;
	}
	XrAction a;
	XR_MUST(xrCreateAction(sp.action_set, &ci, &a), "xrCreateAction");
	return a;
}

// After the session exists: actions, action spaces, hand trackers.
static void
sp_input_setup(void)
{
	if (!sp.have_gaze && !sp.have_hands && !sp.have_ctrl) {
		if (sp.want_gaze || sp.want_hands || sp.want_ctrl) {
			logmsg("input: the runtime offers none of the requested inputs");
		}
		return;
	}
	XrActionSetCreateInfo si = {.type = XR_TYPE_ACTION_SET_CREATE_INFO};
	snprintf(si.actionSetName, sizeof(si.actionSetName), "desktop");
	snprintf(si.localizedActionSetName, sizeof(si.localizedActionSetName), "Desktop");
	XR_MUST(xrCreateActionSet(g.instance, &si, &sp.action_set), "xrCreateActionSet");
	sp.hand_path[0] = sp_path("/user/hand/left");
	sp.hand_path[1] = sp_path("/user/hand/right");
	if (sp.have_ctrl) {
		sp.aim = sp_action("aim_pose", XR_ACTION_TYPE_POSE_INPUT, true);
		sp.trigger = sp_action("trigger", XR_ACTION_TYPE_FLOAT_INPUT, true);
		XrActionSuggestedBinding b[6] = {
		    {sp.aim, sp_path("/user/hand/left/input/aim/pose")},
		    {sp.aim, sp_path("/user/hand/right/input/aim/pose")},
		    {sp.trigger, sp_path("/user/hand/left/input/trigger/value")},
		    {sp.trigger, sp_path("/user/hand/right/input/trigger/value")},
		};
		if (g.shell) {
			sp.stick = sp_action("stick", XR_ACTION_TYPE_FLOAT_INPUT, true);
			b[4] = (XrActionSuggestedBinding){sp.stick, sp_path("/user/hand/left/input/thumbstick/y")};
			b[5] = (XrActionSuggestedBinding){sp.stick, sp_path("/user/hand/right/input/thumbstick/y")};
		}
		XrInteractionProfileSuggestedBinding sb = {.type = XR_TYPE_INTERACTION_PROFILE_SUGGESTED_BINDING,
		                                           .interactionProfile = sp_path("/interaction_profiles/bytedance/pico4_controller"),
		                                           .countSuggestedBindings = g.shell ? 6 : 4,
		                                           .suggestedBindings = b};
		XR_MUST(xrSuggestInteractionProfileBindings(g.instance, &sb), "xrSuggestInteractionProfileBindings (controller)");
	}
	if (sp.have_gaze) {
		sp.gaze = sp_action("gaze", XR_ACTION_TYPE_POSE_INPUT, false);
		XrActionSuggestedBinding b = {sp.gaze, sp_path("/user/eyes_ext/input/gaze_ext/pose")};
		XrInteractionProfileSuggestedBinding sb = {.type = XR_TYPE_INTERACTION_PROFILE_SUGGESTED_BINDING,
		                                           .interactionProfile = sp_path("/interaction_profiles/ext/eye_gaze_interaction"),
		                                           .countSuggestedBindings = 1,
		                                           .suggestedBindings = &b};
		XR_MUST(xrSuggestInteractionProfileBindings(g.instance, &sb), "xrSuggestInteractionProfileBindings (gaze)");
	}
	XrSessionActionSetsAttachInfo ai = {.type = XR_TYPE_SESSION_ACTION_SETS_ATTACH_INFO, .countActionSets = 1, .actionSets = &sp.action_set};
	XR_MUST(xrAttachSessionActionSets(g.session, &ai), "xrAttachSessionActionSets");
	const XrPosef ident = {{0, 0, 0, 1}, {0, 0, 0}};
	for (int h = 0; sp.have_ctrl && h < 2; h++) {
		XrActionSpaceCreateInfo ci = {.type = XR_TYPE_ACTION_SPACE_CREATE_INFO, .action = sp.aim, .subactionPath = sp.hand_path[h], .poseInActionSpace = ident};
		XR_MUST(xrCreateActionSpace(g.session, &ci, &sp.aim_space[h]), "xrCreateActionSpace (aim)");
	}
	if (sp.have_gaze) {
		XrActionSpaceCreateInfo ci = {.type = XR_TYPE_ACTION_SPACE_CREATE_INFO, .action = sp.gaze, .poseInActionSpace = ident};
		XR_MUST(xrCreateActionSpace(g.session, &ci, &sp.gaze_space), "xrCreateActionSpace (gaze)");
	}
	if (sp.have_hands) {
		XR_MUST(xrGetInstanceProcAddr(g.instance, "xrCreateHandTrackerEXT", (PFN_xrVoidFunction *)&sp.create_hand_tracker), "xrGetInstanceProcAddr");
		XR_MUST(xrGetInstanceProcAddr(g.instance, "xrLocateHandJointsEXT", (PFN_xrVoidFunction *)&sp.locate_hand_joints), "xrGetInstanceProcAddr");
		for (int h = 0; h < 2; h++) {
			XrHandTrackerCreateInfoEXT ci = {.type = XR_TYPE_HAND_TRACKER_CREATE_INFO_EXT,
			                                 .hand = h ? XR_HAND_RIGHT_EXT : XR_HAND_LEFT_EXT,
			                                 .handJointSet = XR_HAND_JOINT_SET_DEFAULT_EXT};
			XR_MUST(sp.create_hand_tracker(g.session, &ci, &sp.tracker[h]), "xrCreateHandTrackerEXT");
		}
	}
	logmsg("input: gaze %s, hands %s, controllers %s", sp.have_gaze ? "on" : "off", sp.have_hands ? "on" : "off", sp.have_ctrl ? "on" : "off");
}

static bool
sp_located(XrSpaceLocationFlags flags)
{
	const XrSpaceLocationFlags need = XR_SPACE_LOCATION_POSITION_VALID_BIT | XR_SPACE_LOCATION_ORIENTATION_VALID_BIT;
	return (flags & need) == need;
}

static double
sp_action_value(XrAction action, int hand)
{
	XrActionStateFloat st = {.type = XR_TYPE_ACTION_STATE_FLOAT};
	XrActionStateGetInfo gi = {.type = XR_TYPE_ACTION_STATE_GET_INFO, .action = action, .subactionPath = sp.hand_path[hand]};
	return XR_SUCCEEDED(xrGetActionStateFloat(g.session, &gi, &st)) && st.isActive ? st.currentState : 0.0;
}

// Read gaze, hands and controllers for this frame (room frame).
static void
sp_input_read(XrTime time)
{
	sp.gaze_valid = false;
	for (int e = 0; e < SP_EFFECTORS; e++) {
		sp.eff[e].tracked = false;
	}
	if (!sp.action_set || !sp.focused) {
		return;
	}
	XrActiveActionSet active = {.actionSet = sp.action_set};
	XrActionsSyncInfo sync = {.type = XR_TYPE_ACTIONS_SYNC_INFO, .countActiveActionSets = 1, .activeActionSets = &active};
	if (xrSyncActions(g.session, &sync) != XR_SUCCESS) {
		return;
	}
	if (sp.have_gaze) {
		XrSpaceLocation loc = {.type = XR_TYPE_SPACE_LOCATION};
		if (XR_SUCCEEDED(xrLocateSpace(sp.gaze_space, g.stage_space, time, &loc)) && sp_located(loc.locationFlags)) {
			struct sp_pose p;
			sp_from_xr(&loc.pose, &p);
			const double fwd[3] = {0, 0, -1};
			memcpy(sp.gaze_origin, p.p, sizeof(p.p));
			quat_rotate(p.q, fwd, sp.gaze_dir);
			sp.gaze_valid = true;
		}
	}
	for (int h = 0; sp.have_hands && h < 2; h++) {
		XrHandJointLocationEXT *joints = sp.joints[h];
		XrHandJointLocationsEXT locs = {.type = XR_TYPE_HAND_JOINT_LOCATIONS_EXT, .jointCount = XR_HAND_JOINT_COUNT_EXT, .jointLocations = joints};
		XrHandJointsLocateInfoEXT li = {.type = XR_TYPE_HAND_JOINTS_LOCATE_INFO_EXT, .baseSpace = g.stage_space, .time = time};
		struct sp_effector *ef = &sp.eff[SP_HAND_LEFT + h];
		if (XR_SUCCEEDED(sp.locate_hand_joints(sp.tracker[h], &li, &locs)) && locs.isActive &&
		    (joints[XR_HAND_JOINT_THUMB_TIP_EXT].locationFlags & XR_SPACE_LOCATION_POSITION_VALID_BIT) &&
		    (joints[XR_HAND_JOINT_INDEX_TIP_EXT].locationFlags & XR_SPACE_LOCATION_POSITION_VALID_BIT)) {
			const XrVector3f a = joints[XR_HAND_JOINT_THUMB_TIP_EXT].pose.position, b = joints[XR_HAND_JOINT_INDEX_TIP_EXT].pose.position;
			double d[3] = {(double)a.x - b.x, (double)a.y - b.y, (double)a.z - b.z};
			ef->pose.p[0] = ((double)a.x + b.x) / 2;
			ef->pose.p[1] = ((double)a.y + b.y) / 2;
			ef->pose.p[2] = ((double)a.z + b.z) / 2;
			ef->pose.q[0] = ef->pose.q[1] = ef->pose.q[2] = 0;
			ef->pose.q[3] = 1;
			ef->grip = sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]);
			ef->tracked = true;
		}
	}
	for (int h = 0; sp.have_ctrl && h < 2; h++) {
		struct sp_effector *ef = &sp.eff[SP_CTRL_LEFT + h];
		XrSpaceLocation loc = {.type = XR_TYPE_SPACE_LOCATION};
		if (XR_SUCCEEDED(xrLocateSpace(sp.aim_space[h], g.stage_space, time, &loc)) && sp_located(loc.locationFlags)) {
			sp_from_xr(&loc.pose, &ef->pose);
			ef->tracked = true;
		}
		ef->grip = sp_action_value(sp.trigger, h);
		sp.stick_y[h] = g.shell ? sp_action_value(sp.stick, h) : 0;
	}
}

/*
 * On-screen keyboard: a panel drawn by this program, 10 x 4 keys.
 */

static const char sp_kbd_keys[SP_KBD_ROWS][SP_KBD_COLS + 1] = {"1234567890", "qwertyuiop", "asdfghjkl<", "zxcvbnm-_>"};

// 5 x 7 glyphs, one byte per row, bit 4 is the left column.
static const struct
{
	char c;
	uint8_t rows[7];
} sp_font[] = {
    {'a', {0x0e, 0x11, 0x11, 0x1f, 0x11, 0x11, 0x11}}, {'b', {0x1e, 0x11, 0x11, 0x1e, 0x11, 0x11, 0x1e}},
    {'c', {0x0e, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0e}}, {'d', {0x1e, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1e}},
    {'e', {0x1f, 0x10, 0x10, 0x1e, 0x10, 0x10, 0x1f}}, {'f', {0x1f, 0x10, 0x10, 0x1e, 0x10, 0x10, 0x10}},
    {'g', {0x0e, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0f}}, {'h', {0x11, 0x11, 0x11, 0x1f, 0x11, 0x11, 0x11}},
    {'i', {0x0e, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0e}}, {'j', {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0c}},
    {'k', {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11}}, {'l', {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1f}},
    {'m', {0x11, 0x1b, 0x15, 0x15, 0x11, 0x11, 0x11}}, {'n', {0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11}},
    {'o', {0x0e, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0e}}, {'p', {0x1e, 0x11, 0x11, 0x1e, 0x10, 0x10, 0x10}},
    {'q', {0x0e, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0d}}, {'r', {0x1e, 0x11, 0x11, 0x1e, 0x14, 0x12, 0x11}},
    {'s', {0x0f, 0x10, 0x10, 0x0e, 0x01, 0x01, 0x1e}}, {'t', {0x1f, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}},
    {'u', {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0e}}, {'v', {0x11, 0x11, 0x11, 0x11, 0x11, 0x0a, 0x04}},
    {'w', {0x11, 0x11, 0x11, 0x15, 0x15, 0x1b, 0x11}}, {'x', {0x11, 0x11, 0x0a, 0x04, 0x0a, 0x11, 0x11}},
    {'y', {0x11, 0x11, 0x0a, 0x04, 0x04, 0x04, 0x04}}, {'z', {0x1f, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1f}},
    {'0', {0x0e, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0e}}, {'1', {0x04, 0x0c, 0x04, 0x04, 0x04, 0x04, 0x0e}},
    {'2', {0x0e, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1f}}, {'3', {0x1e, 0x01, 0x01, 0x0e, 0x01, 0x01, 0x1e}},
    {'4', {0x02, 0x06, 0x0a, 0x12, 0x1f, 0x02, 0x02}}, {'5', {0x1f, 0x10, 0x1e, 0x01, 0x01, 0x11, 0x0e}},
    {'6', {0x06, 0x08, 0x10, 0x1e, 0x11, 0x11, 0x0e}}, {'7', {0x1f, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08}},
    {'8', {0x0e, 0x11, 0x11, 0x0e, 0x11, 0x11, 0x0e}}, {'9', {0x0e, 0x11, 0x11, 0x0f, 0x01, 0x02, 0x0c}},
    {'-', {0x00, 0x00, 0x00, 0x1f, 0x00, 0x00, 0x00}}, {'<', {0x02, 0x04, 0x08, 0x1f, 0x08, 0x04, 0x02}},
    {'_', {0x00, 0x00, 0x00, 0x00, 0x00, 0x11, 0x1f}}, {'>', {0x01, 0x01, 0x05, 0x09, 0x1f, 0x08, 0x04}},
};

static struct window *
sp_kbd_window(bool create)
{
	struct window *w = window_find(SP_KBD_ID);
	if (!w && create) {
		w = window_create(SP_KBD_ID);
		if (w) { // in front of and below the default windows, facing the room origin
			w->pos[0] = 0;
			w->pos[1] = 1.00;
			w->pos[2] = -1.00;
			w->ori[0] = w->ori[1] = w->ori[2] = 0;
			w->ori[3] = 1;
			w->width_m = 0.60;
			w->hidden = true;
		}
	}
	if (w) {
		w->builtin = true;
		w->want_w = SP_KBD_W;
		w->want_h = SP_KBD_H;
	}
	return w;
}

// Draw the panel into the window's picture (B, G, R, X).
static void
sp_kbd_draw(struct window *w)
{
	if (!w->pixels || w->pix_w != SP_KBD_W || w->pix_h != SP_KBD_H) {
		free(w->pixels);
		w->pixels = malloc((size_t)SP_KBD_W * SP_KBD_H * 4);
		w->pix_w = SP_KBD_W;
		w->pix_h = SP_KBD_H;
	}
	if (!w->pixels) {
		return;
	}
	const int cw = SP_KBD_W / SP_KBD_COLS, ch = SP_KBD_H / SP_KBD_ROWS, scale = 4;
	for (int y = 0; y < SP_KBD_H; y++) {
		for (int x = 0; x < SP_KBD_W; x++) {
			int col = x / cw, row = y / ch, cx = x % cw, cy = y % ch;
			uint8_t r = 40, gr = 40, b = 48; // gaps
			if (cx >= 3 && cx < cw - 3 && cy >= 3 && cy < ch - 3) {
				r = 72, gr = 76, b = 96; // key
				int gx = (cx - (cw - 5 * scale) / 2), gy = (cy - (ch - 7 * scale) / 2);
				if (gx >= 0 && gx < 5 * scale && gy >= 0 && gy < 7 * scale) {
					char c = sp_kbd_keys[row][col];
					for (size_t k = 0; k < sizeof(sp_font) / sizeof(sp_font[0]); k++) {
						if (sp_font[k].c == c && (sp_font[k].rows[gy / scale] >> (4 - gx / scale)) & 1) {
							r = gr = b = 255;
						}
					}
				}
			}
			uint8_t *p = w->pixels + ((size_t)y * SP_KBD_W + x) * 4;
			p[0] = b;
			p[1] = gr;
			p[2] = r;
			p[3] = 255;
		}
	}
	w->dirty = true;
}

// The key under a point of the panel (u, v from the top left corner).
static char
sp_kbd_key_at(double u, double v)
{
	int col = (int)(u * SP_KBD_COLS), row = (int)(v * SP_KBD_ROWS);
	col = col < 0 ? 0 : col >= SP_KBD_COLS ? SP_KBD_COLS - 1 : col;
	row = row < 0 ? 0 : row >= SP_KBD_ROWS ? SP_KBD_ROWS - 1 : row;
	return sp_kbd_keys[row][col];
}

#define SP_KEY_HOLD_NS 40000000LL
#define SP_KEY_GAP_NS 40000000LL
// The first key after the keymap reaches the compositor is often lost (measured with sway 1.12
// and foot: 6 of 20 keys sent right after the keymap did not arrive; none were lost after a
// 100 ms wait, or when a key without a symbol was sent first). So: wait after creating the
// keyboard, and start every burst of keys with a press of a key that types nothing.
#define SP_KEY_WARMUP_NS 200000000LL
#define SP_KEY_PRIME_AFTER_NS 300000000LL
#define SP_KEY_PRIMER (SP_KBD_ROWS * SP_KBD_COLS) // index of the key that types nothing

// The virtual keyboard of this program: one key per key of the panel, keycode 9 + its index.
// Returns 0 if there is none, 1 if it was there already, 2 if it was made now.
static int
sp_vkbd_open(void)
{
	if (sp.vkbd) {
		return 1;
	}
	if (!g.vkbd_mgr || !g.seat) {
		return 0;
	}
	static char map[8192];
	size_t n = 0;
	n += (size_t)snprintf(map + n, sizeof(map) - n, "xkb_keymap {\nxkb_keycodes \"psl\" { minimum = 8; maximum = 255;\n");
	for (int i = 0; i <= SP_KEY_PRIMER; i++) {
		n += (size_t)snprintf(map + n, sizeof(map) - n, "<K%02d> = %d;\n", i, 9 + i);
	}
	n += (size_t)snprintf(map + n, sizeof(map) - n,
	                      "};\nxkb_types \"psl\" { include \"complete\" };\nxkb_compatibility \"psl\" { include \"complete\" };\n"
	                      "xkb_symbols \"psl\" {\n");
	for (int i = 0; i < SP_KEY_PRIMER; i++) {
		char c = sp_kbd_keys[i / SP_KBD_COLS][i % SP_KBD_COLS], one[2] = {c, 0};
		const char *sym = c == '<' ? "BackSpace" : c == '_' ? "space" : c == '>' ? "Return" : c == '-' ? "minus" : one;
		n += (size_t)snprintf(map + n, sizeof(map) - n, "key <K%02d> { [ %s ] };\n", i, sym);
	}
	n += (size_t)snprintf(map + n, sizeof(map) - n, "key <K%02d> { [ VoidSymbol ] };\n};\n};\n", SP_KEY_PRIMER);
	int fd = memfd_create("psl-spaced-keymap", MFD_CLOEXEC);
	if (fd < 0 || write(fd, map, n + 1) != (ssize_t)(n + 1)) {
		logmsg("keyboard: cannot make the keymap file: %s", strerror(errno));
		if (fd >= 0) {
			close(fd);
		}
		return 0;
	}
	sp.vkbd = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(g.vkbd_mgr, g.seat);
	zwp_virtual_keyboard_v1_keymap(sp.vkbd, 1 /* WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1 */, fd, (uint32_t)(n + 1));
	close(fd);
	wl_display_flush(g.display);
	logmsg("keyboard: virtual keyboard created (%d keys)", SP_KEY_PRIMER);
	return 2;
}

// Type the waiting keys, one at a time. Called from the main loop.
static void
sp_kbd_pump(void)
{
	int64_t now = ts_ns(now_mono());
	if (sp.key_state == 1 && now - sp.key_since_ns >= SP_KEY_HOLD_NS) {
		zwp_virtual_keyboard_v1_key(sp.vkbd, (uint32_t)(now / 1000000), sp.key_code, 0);
		wl_display_flush(g.display);
		sp.key_state = 2;
		sp.key_since_ns = now;
		sp.key_last_ns = now;
		if (sp.key_code != (uint32_t)(SP_KEY_PRIMER + 1)) {
			sp.keys_typed++;
			memmove(sp.keys, sp.keys + 1, (size_t)--sp.nkeys);
		}
	} else if (sp.key_state == 2 && now - sp.key_since_ns >= SP_KEY_GAP_NS) {
		sp.key_state = 0;
	}
	if (sp.key_state != 0 || !sp.nkeys) {
		return;
	}
	int index = -1, opened = sp_vkbd_open();
	for (int i = 0; i < SP_KEY_PRIMER; i++) {
		if (sp_kbd_keys[i / SP_KBD_COLS][i % SP_KBD_COLS] == sp.keys[0]) {
			index = i;
		}
	}
	if (index < 0 || !opened) {
		if (!sp.keys_failed) {
			logmsg("keyboard: cannot type: the compositor has no virtual keyboard manager or no seat");
		}
		sp.keys_failed++;
		memmove(sp.keys, sp.keys + 1, (size_t)--sp.nkeys);
		return;
	}
	if (opened == 2) { // just made: let the keymap settle before the first key
		sp.key_state = 2;
		sp.key_since_ns = now + SP_KEY_WARMUP_NS - SP_KEY_GAP_NS;
		return;
	}
	// The first key of a burst is the one that types nothing; the key itself stays in the queue.
	if (!sp.key_last_ns || now - sp.key_last_ns > SP_KEY_PRIME_AFTER_NS) {
		index = SP_KEY_PRIMER;
	}
	sp.key_code = (uint32_t)(index + 1); // keycode minus 8
	zwp_virtual_keyboard_v1_key(sp.vkbd, (uint32_t)(now / 1000000), sp.key_code, 1);
	wl_display_flush(g.display);
	sp.key_state = 1;
	sp.key_since_ns = now;
}

// Type one key into the window that has the keyboard focus (through the compositor's virtual
// keyboard protocol).
static void
sp_kbd_press(char key, const char *by)
{
	char label[2] = {key, 0};
	const char *name = key == '<' ? "BackSpace" : key == '_' ? "space" : key == '>' ? "Return" : label;
	sp_event_begin("key", SP_KBD_ID);
	sp_event_str("by", by);
	sp_event_str("key", name);
	sp_event_end();
	logmsg("keyboard: %s by %s", name, by);
	if (sp.nkeys < (int)sizeof(sp.keys)) {
		sp.keys[sp.nkeys++] = key;
	}
	sp_kbd_pump();
}

/*
 * Interaction: one call per frame, after the inputs were read. The rules are in
 * desktop/docs/03-interaction.md and, a second time, in tests/in-container/checks.py.
 */

static void
sp_interact(void)
{
	// 1. Closed or open, with hysteresis; a held window follows its effector.
	bool was_closed[SP_EFFECTORS];
	for (int e = 0; e < SP_EFFECTORS; e++) {
		struct sp_effector *ef = &sp.eff[e];
		bool hand = e < SP_CTRL_LEFT;
		was_closed[e] = ef->closed;
		if (!ef->tracked) {
			ef->closed = false;
		} else if (hand) {
			ef->closed = ef->closed ? ef->grip <= SP_PINCH_OPEN : ef->grip < SP_PINCH_CLOSE;
		} else {
			ef->closed = ef->closed ? ef->grip >= SP_TRIGGER_OPEN : ef->grip >= SP_TRIGGER_CLOSE;
		}
		if (ef->held && ef->tracked) {
			struct window *w = ef->held;
			struct sp_pose room, frame, inv, local;
			if (!sp_window_room_pose(w, &room) || !sp_anchor_frame(w, &frame)) {
				continue;
			}
			if (hand) {
				for (int i = 0; i < 3; i++) {
					room.p[i] = ef->grab_pos[i] + (ef->pose.p[i] - ef->grab_point[i]);
				}
			} else {
				sp_pose_mul(&ef->pose, &ef->grab_rel, &room);
			}
			sp_pose_inv(&frame, &inv);
			sp_pose_mul(&inv, &room, &local);
			// Moved: by more than rounding. The effector standing still must not produce events.
			bool moved = false;
			for (int i = 0; i < 3; i++) {
				moved = moved || fabs(local.p[i] - w->pos[i]) > SP_MOVE_EPS;
			}
			for (int i = 0; i < 4; i++) {
				moved = moved || fabs(local.q[i] - w->ori[i]) > SP_MOVE_EPS;
			}
			if (moved) {
				memcpy(w->pos, local.p, sizeof(local.p));
				memcpy(w->ori, local.q, sizeof(local.q));
				sp_event_begin("window_move", w->id);
				sp_event_str("by", sp_effector_names[e]);
				sp_event_pose(w);
				sp_event_end();
			}
		}
	}
	// 2. What the gaze rests on.
	double gu = 0, gv = 0;
	struct window *hover = sp.gaze_valid ? sp_ray_pick(sp.gaze_origin, sp.gaze_dir, &gu, &gv) : NULL;
	if (hover != sp.hover) {
		if (sp.hover && sp.hover->used) {
			sp_event_begin("gaze_leave", sp.hover->id);
			sp_event_end();
		}
		if (hover) {
			sp_event_begin("gaze_enter", hover->id);
			sp_event_end();
		}
		sp.hover = hover;
	}
	// 3. Grab, tap, release.
	for (int e = 0; e < SP_EFFECTORS; e++) {
		struct sp_effector *ef = &sp.eff[e];
		bool hand = e < SP_CTRL_LEFT;
		if (ef->closed && !was_closed[e] && !ef->held) {
			double u = gu, v = gv;
			struct window *target = hand ? hover : NULL;
			if (!hand) {
				const double fwd[3] = {0, 0, -1};
				double dir[3];
				quat_rotate(ef->pose.q, fwd, dir);
				target = sp_ray_pick(ef->pose.p, dir, &u, &v);
			}
			if (!target) {
				continue;
			}
			if (target->builtin) {
				sp_kbd_press(sp_kbd_key_at(u, v), sp_effector_names[e]);
				continue;
			}
			bool taken = target->pinned;
			for (int o = 0; o < SP_EFFECTORS; o++) {
				taken = taken || sp.eff[o].held == target;
			}
			struct sp_pose room;
			if (taken || !sp_window_room_pose(target, &room)) {
				continue;
			}
			ef->held = target;
			memcpy(ef->grab_point, ef->pose.p, sizeof(ef->grab_point));
			memcpy(ef->grab_pos, room.p, sizeof(ef->grab_pos));
			struct sp_pose inv;
			sp_pose_inv(&ef->pose, &inv);
			sp_pose_mul(&inv, &room, &ef->grab_rel);
			sp_event_begin("grab", target->id);
			sp_event_str("by", sp_effector_names[e]);
			sp_event_end();
			logmsg("grab: %s by %s", target->id, sp_effector_names[e]);
		} else if (!ef->closed && ef->held) {
			struct window *w = ef->held;
			ef->held = NULL;
			sp_event_begin("release", w->id);
			sp_event_str("by", sp_effector_names[e]);
			sp_event_pose(w);
			sp_event_end();
			char line[512];
			layout_save();
			window_format(w, line, sizeof(line));
			logmsg("release: %s by %s: %s", w->id, sp_effector_names[e], line);
		}
	}
}

// A window is going away: nothing may keep pointing at it.
static void
sp_window_gone(const struct window *w)
{
	for (int e = 0; e < SP_EFFECTORS; e++) {
		if (sp.eff[e].held == w) {
			sp.eff[e].held = NULL;
		}
	}
	if (sp.hover == w) {
		sp.hover = NULL;
	}
}

/*
 * Hooks called by psl-spaced.c.
 */

static void
sp_config(void)
{
	const char *e = getenv("PSL_SPACED_SIM_CLOCK");
	if (e && e[0] && strcmp(e, "0")) {
		sp.want_clock = true;
		if (!strcmp(e, "1")) {
			default_path(sp.clock_path, sizeof(sp.clock_path), "XDG_RUNTIME_DIR", ".cache", "pico_swan_simclock");
		} else {
			snprintf(sp.clock_path, sizeof(sp.clock_path), "%s", e);
		}
	}
	e = getenv("PSL_SPACED_INPUT");
	if (!e && g.shell) {
		e = "gaze,hands,controllers";
	}
	if (e) {
		sp.want_gaze = strstr(e, "gaze") != NULL;
		sp.want_hands = strstr(e, "hands") != NULL;
		sp.want_ctrl = strstr(e, "controllers") != NULL;
	}
	sp.want_layers = g.shell;
	e = getenv("PSL_SPACED_ROOM");
	if (e && strlen(e) < sizeof(sp.room_path)) {
		strcpy(sp.room_path, e);
	}
	e = getenv("PSL_SPACED_EVENTS");
	if (e && e[0] && strlen(e) < sizeof(sp.events_path)) {
		strcpy(sp.events_path, e);
	} else {
		default_path(sp.events_path, sizeof(sp.events_path), "XDG_RUNTIME_DIR", ".cache", "psl-desktop/events.jsonl");
	}
	sp_room_load();
	if (g.shell && !(e && e[0])) {
		return; // nobody has asked for it, and it would grow for as long as the session lasts
	}
	mkdir_parents(sp.events_path);
	sp.events = fopen(sp.events_path, "w");
	if (!sp.events) {
		logmsg("events: cannot write %s: %s", sp.events_path, strerror(errno));
	}
}

static void
sp_session_state(XrSessionState state)
{
	sp.focused = state == XR_SESSION_STATE_FOCUSED;
}

static void
sp_frame_log(FILE *f)
{
	if (sp.clock_on) {
		fprintf(f, ",\"sim_frame\":%llu,\"sim_time_ns\":%lld,\"live\":%s", sp.clock_frame, sp.clock_time,
		        sp.live ? "true" : "false");
	}
}

// The pose a window's layer is submitted with, and in which space.
static bool
sp_layer_pose(const struct window *w, XrPosef *pose, bool *view_space)
{
	struct sp_pose p;
	*view_space = w->anchor == ANCHOR_HEAD;
	if (w->anchor == ANCHOR_PLANE) {
		if (!sp_window_room_pose(w, &p)) {
			return false;
		}
	} else {
		memcpy(p.p, w->pos, sizeof(p.p));
		memcpy(p.q, w->ori, sizeof(p.q));
	}
	*pose = (XrPosef){.orientation = {(float)p.q[0], (float)p.q[1], (float)p.q[2], (float)p.q[3]},
	                  .position = {(float)p.p[0], (float)p.p[1], (float)p.p[2]}};
	return true;
}

// Called at the start of a frame, before any pose is read. A frame is live when it is going to
// be drawn and the inputs can be read (the session has the focus). In a replay only live frames
// advance the recording, one step each, and nothing is read before "simclock start": which
// frames of the recording are seen does not depend on how fast this machine is.
static void
sp_frame_begin(bool should_render)
{
	sp.live = should_render && (!sp.action_set || sp.focused);
	if (!sp.clock_on) {
		return;
	}
	if (!sp.clock_started || sp.clock_held) {
		sp.live = false;
	} else if (sp.live && !sp.clock_ended) {
		if (sp.clock_first) {
			sp.clock_first = false; // frame 1 was stepped to when the clock was opened
		} else {
			sp_clock_step();
		}
		// A frame to stop at: this frame is still live (its inputs are read and acted on), the
		// following ones are not, until the release.
		for (int i = 0; i < sp.nhold && !sp.clock_ended; i++) {
			if (sp.hold_at[i] == sp.clock_frame) {
				sp.clock_held = sp.clock_frame;
				sp.hold_at[i] = sp.hold_at[--sp.nhold];
				logmsg("simulation clock: holding frame %llu", sp.clock_held);
				break;
			}
		}
	}
}

static void
sp_frame_input(XrTime time)
{
	if (sp.live) {
		sp_input_read(time);
		sp_interact();
	}
}

// Called from the main loop, also while no frames are made.
static void
sp_tick(void)
{
	sp_kbd_pump();
}

// Commands of this part. Returns false if cmd is not one of them.
//   simclock start | status      start replaying the recording; where it is
//   simclock hold F[,F...]       stop at these frames of the recording (give it before they are reached)
//   simclock release             go on after a hold
//   vkbd show | hide | toggle    the on-screen keyboard panel
//   vkbd key K | tap U V         press a key by its label / by a point of the panel
//   planes                       the planes of the room file
//   snap ID PLANE [X Y]          put a window flat on a plane, X Y metres from its centre
//   summon ID [DIST]             put a window DIST metres (default 1.2) in front of the head, facing it
//   dump ID FILE                 write the picture shown for a window to FILE (PPM)
static bool
sp_command(int argc, char **argv, struct reply *r)
{
	const char *cmd = argv[0];
	if (!strcmp(cmd, "simclock") && argc == 3 && !strcmp(argv[1], "hold")) {
		// Frames between the present one and the last one; the list is taken whole or not at all.
		unsigned long long fr[16];
		int n = 0;
		bool bad = !sp.clock_on;
		for (char *tok = strtok(argv[2], ","); tok && !bad; tok = strtok(NULL, ",")) {
			char *end = NULL;
			unsigned long long f = strtoull(tok, &end, 10);
			bad = end == tok || *end || f <= sp.clock_frame || f > sp.clock_total || n + sp.nhold >= 16;
			if (!bad) {
				fr[n++] = f;
			}
		}
		if (bad || n == 0) {
			rprintf(r, "ERR simclock hold takes frames after frame %llu and up to %llu, at most 16 (and needs the simulation clock)\n",
			        sp.clock_frame, sp.clock_total);
		} else {
			for (int i = 0; i < n; i++) {
				sp.hold_at[sp.nhold++] = fr[i];
			}
			rprintf(r, "OK %d frames to hold\n", sp.nhold);
		}
		return true;
	}
	if (!strcmp(cmd, "simclock") && argc == 2) {
		if (!sp.clock_on) {
			rprintf(r, "ERR no simulation clock (PSL_SPACED_SIM_CLOCK is not set, or the runtime is not ready)\n");
		} else if (!strcmp(argv[1], "release")) {
			if (!sp.clock_held) {
				rprintf(r, "ERR no frame is held\n");
			} else {
				rprintf(r, "OK released frame %llu\n", sp.clock_held);
				logmsg("simulation clock: released frame %llu", sp.clock_held);
				sp.clock_held = 0;
				sp.holds_done++;
			}
		} else if (!strcmp(argv[1], "start")) {
			if (!sp.clock_started) {
				sp.clock_first = sp.clock_frame == 1;
			}
			sp.clock_started = true;
			rprintf(r, "OK started at frame %llu of %llu\n", sp.clock_frame, sp.clock_total);
			logmsg("simulation clock: started at frame %llu", sp.clock_frame);
		} else if (!strcmp(argv[1], "status")) {
			rprintf(r, "OK frame=%llu frames=%llu sim_time_ns=%lld started=%d ended=%d events=%lu keys_waiting=%d keys_typed=%lu keys_failed=%lu held=%llu holds_done=%lu \n",
			        sp.clock_frame, sp.clock_total, sp.clock_time, sp.clock_started, sp.clock_ended, sp.nevents,
			        sp.nkeys, sp.keys_typed, sp.keys_failed, sp.clock_held, sp.holds_done);
		} else {
			rprintf(r, "ERR simclock takes start, status, hold FRAMES or release\n");
		}
		return true;
	}
	if (!strcmp(cmd, "planes") && argc == 1) {
		rprintf(r, "OK %d planes\n", sp.nplanes);
		for (int i = 0; i < sp.nplanes; i++) {
			rprintf(r, "plane id=%s center=%.6f,%.6f,%.6f ori=%.6f,%.6f,%.6f,%.6f\n", sp.planes[i].id, sp.planes[i].c[0], sp.planes[i].c[1],
			        sp.planes[i].c[2], sp.planes[i].q[0], sp.planes[i].q[1], sp.planes[i].q[2], sp.planes[i].q[3]);
		}
		return true;
	}
	if (!strcmp(cmd, "vkbd") && argc >= 2) {
		struct window *w = sp_kbd_window(true);
		if (!w) {
			rprintf(r, "ERR too many windows\n");
			return true;
		}
		if ((!strcmp(argv[1], "show") || !strcmp(argv[1], "hide") || !strcmp(argv[1], "toggle")) && argc == 2) {
			w->hidden = !strcmp(argv[1], "hide") || (!strcmp(argv[1], "toggle") && !w->hidden);
			if (!w->hidden && !w->pixels) {
				sp_kbd_draw(w);
			}
			if (w->hidden) {
				sp_window_gone(w);
			}
			layout_save();
			rprintf(r, "OK keyboard %s\n", w->hidden ? "hidden" : "shown");
		} else if (!strcmp(argv[1], "key") && argc == 3 && strlen(argv[2]) == 1 && strchr("1234567890qwertyuiopasdfghjkl<zxcvbnm-_>", argv[2][0])) {
			sp_kbd_press(argv[2][0], "command");
			rprintf(r, "OK\n");
		} else if (!strcmp(argv[1], "tap") && argc == 4) {
			double u, v;
			if (!parse_double(argv[2], &u) || !parse_double(argv[3], &v) || u < 0 || u > 1 || v < 0 || v > 1) {
				rprintf(r, "ERR tap takes two numbers between 0 and 1\n");
			} else {
				char k = sp_kbd_key_at(u, v);
				sp_kbd_press(k, "command");
				rprintf(r, "OK key %c\n", k);
			}
		} else {
			rprintf(r, "ERR vkbd takes show, hide, toggle, key K or tap U V\n");
		}
		return true;
	}
	if (!strcmp(cmd, "summon") && (argc == 2 || argc == 3)) { // in front of the head, facing it
		struct window *w = id_ok(argv[1]) ? window_find(argv[1]) : NULL;
		double dist = 1.2;
		if (!w) {
			rprintf(r, "ERR no window %s\n", argv[1]);
		} else if (w->pinned) {
			rprintf(r, "ERR window %s is pinned\n", argv[1]);
		} else if (argc == 3 && (!parse_double(argv[2], &dist) || dist < 0.3 || dist > 5.0)) {
			rprintf(r, "ERR distance out of range (0.3 to 5 m)\n");
		} else if (!g.head_valid) {
			rprintf(r, "ERR the head pose is not known\n");
		} else {
			struct sp_pose head;
			sp_from_xr(&g.head, &head);
			const double fwd[3] = {0, 0, -1};
			double d[3];
			quat_rotate(head.q, fwd, d);
			double n = sqrt(d[0] * d[0] + d[2] * d[2]);
			if (n < 1e-3) {
				rprintf(r, "ERR the head looks straight up or down\n");
			} else {
				w->anchor = ANCHOR_ROOM;
				w->plane[0] = 0;
				w->pos[0] = head.p[0] + dist * d[0] / n;
				w->pos[1] = head.p[1] - SP_SUMMON_DROP_M;
				w->pos[2] = head.p[2] + dist * d[2] / n;
				quat_from_yaw_pitch(atan2(-d[0], -d[2]) * 180.0 / M_PI, 0, w->ori);
				changed(r, w);
			}
		}
		return true;
	}
	if (!strcmp(cmd, "dump") && argc == 3) { // the picture this program shows for a window, as a PPM file
		struct window *w = id_ok(argv[1]) ? window_find(argv[1]) : NULL;
		FILE *f = w && w->pixels ? fopen(argv[2], "wb") : NULL;
		if (!w || !w->pixels) {
			rprintf(r, "ERR window %s has no picture\n", argv[1]);
		} else if (!f) {
			rprintf(r, "ERR cannot write %s: %s\n", argv[2], strerror(errno));
		} else {
			static uint8_t rgb[3 * 4096];
			size_t n = 0, all = (size_t)w->pix_w * w->pix_h;
			fprintf(f, "P6\n%u %u\n255\n", w->pix_w, w->pix_h);
			for (size_t i = 0; i < all; i++) {
				const uint8_t *px = w->pixels + i * 4;
				rgb[n++] = px[2];
				rgb[n++] = px[1];
				rgb[n++] = px[0];
				if (n == sizeof(rgb) || i + 1 == all) {
					fwrite(rgb, 1, n, f);
					n = 0;
				}
			}
			bool ok = !ferror(f);
			ok = fclose(f) == 0 && ok;
			rprintf(r, ok ? "OK %ux%u\n" : "ERR cannot write %ux%u pixels\n", w->pix_w, w->pix_h);
		}
		return true;
	}
	if (!strcmp(cmd, "snap") && (argc == 3 || argc == 5)) {
		struct window *w = id_ok(argv[1]) ? window_find(argv[1]) : NULL;
		const struct sp_plane *pl = sp_plane_find(argv[2]);
		double x = 0, y = 0;
		struct sp_pose room, frame, inv, local;
		if (!w) {
			rprintf(r, "ERR no window %s\n", argv[1]);
		} else if (w->pinned) {
			rprintf(r, "ERR window %s is pinned\n", argv[1]);
		} else if (!pl || strlen(argv[2]) >= sizeof(w->plane)) {
			rprintf(r, "ERR no plane %s in the room file\n", argv[2]);
		} else if (argc == 5 && (!parse_double(argv[3], &x) || !parse_double(argv[4], &y))) {
			rprintf(r, "ERR bad offset\n");
		} else {
			memcpy(frame.p, pl->c, sizeof(frame.p));
			memcpy(frame.q, pl->q, sizeof(frame.q));
			if (argc == 3 && sp_window_room_pose(w, &room)) { // where the window is now, projected onto the plane
				sp_pose_inv(&frame, &inv);
				sp_pose_mul(&inv, &room, &local);
				x = local.p[0];
				y = local.p[1];
			}
			w->anchor = ANCHOR_PLANE;
			snprintf(w->plane, sizeof(w->plane), "%s", argv[2]);
			w->pos[0] = x;
			w->pos[1] = y;
			w->pos[2] = 0.01; // one centimetre off the surface
			w->ori[0] = w->ori[1] = w->ori[2] = 0;
			w->ori[3] = 1;
			changed(r, w);
		}
		return true;
	}
	return false;
}
