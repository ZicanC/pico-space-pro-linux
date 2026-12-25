// SPDX-License-Identifier: BSL-1.0
/*
 * draw.c - what is drawn inside the panels: shapes, text, icons, widgets. See ui.h.
 */
#define _GNU_SOURCE
#include "ui_private.h"

#include <librsvg/rsvg.h>
#include <locale.h>
#include <math.h>
#include <pango/pangocairo.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

int draw_cuts;
static char icon_dir[256];
static cairo_t *measure; // for text that is only measured
static bool chinese, chinese_font;
static const char *app_locale;

void
ui_color(cairo_t *cr, uint32_t rgb, double alpha)
{
	cairo_set_source_rgba(cr, ((rgb >> 16) & 255) / 255.0, ((rgb >> 8) & 255) / 255.0, (rgb & 255) / 255.0, alpha);
}

void
ui_round(cairo_t *cr, double x, double y, double w, double h, double r)
{
	r = fmin(r, fmin(w, h) / 2);
	cairo_new_sub_path(cr);
	if (r <= 0) {
		cairo_rectangle(cr, x, y, w, h);
		return;
	}
	cairo_arc(cr, x + w - r, y + r, r, -M_PI / 2, 0);
	cairo_arc(cr, x + w - r, y + h - r, r, 0, M_PI / 2);
	cairo_arc(cr, x + r, y + h - r, r, M_PI / 2, M_PI);
	cairo_arc(cr, x + r, y + r, r, M_PI, 3 * M_PI / 2);
	cairo_close_path(cr);
}

void
ui_box(cairo_t *cr, double x, double y, double w, double h, double r, uint32_t rgb, double alpha)
{
	ui_round(cr, x, y, w, h, r);
	ui_color(cr, rgb, alpha);
	cairo_fill(cr);
}

void
ui_ring(cairo_t *cr, double x, double y, double w, double h, double r)
{
	double in = UI_RING_W / 2;
	ui_round(cr, x + in, y + in, w - 2 * in, h - 2 * in, r - in);
	ui_color(cr, UI_RING, 1);
	cairo_set_line_width(cr, UI_RING_W);
	cairo_stroke(cr);
}

void
ui_plate(cairo_t *cr, double x, double y, double w, double h, double r)
{
	ui_box(cr, x, y, w, h, r, UI_PLATE, UI_PLATE_A);
	ui_round(cr, x + 0.5, y + 0.5, w - 1, h - 1, r - 0.5);
	ui_color(cr, 0xFFFFFF, 0.14);
	cairo_set_line_width(cr, 1);
	cairo_stroke(cr);
}

void
ui_shade(cairo_t *cr, double cx, double cy, double r)
{
	cairo_pattern_t *p = cairo_pattern_create_radial(cx, cy, 0, cx, cy, r);
	const double a[] = {0.62, 0.62, 0.36, 0.12, 0};
	for (int i = 0; i < 5; i++) {
		cairo_pattern_add_color_stop_rgba(p, i / 4.0, 0.04, 0.07, 0.07, a[i]);
	}
	cairo_set_source(cr, p);
	cairo_rectangle(cr, cx - r, cy - r, 2 * r, 2 * r);
	cairo_fill(cr);
	cairo_pattern_destroy(p);
}

/*
 * Text.
 */

#define PITCH 1.3 // from one line to the next, in parts of the size; Chinese fonts would put them further apart than two texts

static void
feature(PangoAttrList *attrs, const char *name, const char *text, const char *from, const char *to)
{
	PangoAttribute *a = pango_attr_font_features_new(name);
	a->start_index = (guint)(from - text);
	a->end_index = (guint)(to - text);
	pango_attr_list_insert(attrs, a);
}

// In a Chinese font every mark has the square of a Chinese character, also those that Latin texts use: ‘ ’ “ ” … · •
// They get the form of Latin ones in a text without Chinese, and in a Chinese one where no Chinese character is next to them.
// A Chinese mark fills one half of its square and leaves the other one empty. That half is taken away where a text begins
// or ends: with it the text would not begin where the one above it does, and would not be in the middle of its button.
static void
fit_marks(PangoAttrList *attrs, const char *text)
{
	static const char *const latin = "pwid, halt"; // the narrow form; without one, the square without its empty part
	const char *const end = text + strlen(text), *const last = g_utf8_find_prev_char(text, end);
	const char *s = text, *next;
	while (*s && !g_unichar_iswide(g_utf8_get_char(s))) {
		s = g_utf8_find_next_char(s, NULL);
	}
	if (s == end) {
		feature(attrs, latin, text, text, end);
		return;
	}
	gunichar before = 0;
	for (s = text; *s; s = next) {
		gunichar c = g_utf8_get_char(s);
		next = g_utf8_find_next_char(s, NULL);
		if (before && *next && !g_unichar_iswide(before) && !g_unichar_iswide(g_utf8_get_char(next))) {
			if (g_utf8_strchr("‘’“”…·•", -1, c)) {
				feature(attrs, latin, text, s, next);
			}
		} else if ((s == text && g_utf8_strchr("“‘（《【「『〈〔［｛", -1, c)) ||
		           (s == last && g_utf8_strchr("”’）》】」』〉〕］｝，。、；：？！", -1, c))) {
			feature(attrs, "halt", text, s, next);
		}
		before = c;
	}
}

static PangoLayout *
layout(cairo_t *cr, const char *text, double w, const struct ui_text *st)
{
	static PangoFontDescription *fd;
	if (!fd) {
		fd = pango_font_description_from_string("Noto Sans SC,Noto Sans CJK SC,Source Han Sans SC,Source Han Sans CN,"
		                                        "WenQuanYi Micro Hei,WenQuanYi Zen Hei,Adwaita Sans,sans-serif");
	}
	PangoLayout *l = pango_cairo_create_layout(cr);
	PangoContext *c = pango_layout_get_context(l);
	cairo_font_options_t *fo = cairo_font_options_create();
	cairo_font_options_set_antialias(fo, CAIRO_ANTIALIAS_GRAY);
	cairo_font_options_set_hint_style(fo, CAIRO_HINT_STYLE_NONE);
	cairo_font_options_set_hint_metrics(fo, CAIRO_HINT_METRICS_OFF);
	pango_cairo_context_set_font_options(c, fo);
	cairo_font_options_destroy(fo);
	pango_context_set_language(c, pango_language_from_string("zh-cn"));
	pango_context_set_round_glyph_positions(c, FALSE);
	pango_layout_context_changed(l);
	pango_font_description_set_weight(fd, (PangoWeight)(st->weight ? st->weight : 500));
	pango_font_description_set_absolute_size(fd, st->size * PANGO_SCALE);
	pango_layout_set_font_description(l, fd);
	int lines = st->lines > 0 ? st->lines : 1, breaks = 0;
	char *copy = g_strdup(text); // names come from the applications: no control characters, only so many new lines
	for (char *s = copy; *s; s++) {
		if ((unsigned char)*s < 0x20 && (*s != '\n' || ++breaks >= lines)) {
			*s = ' ';
		}
	}
	pango_layout_set_text(l, copy, -1);
	PangoAttrList *attrs = pango_attr_list_new();
	pango_attr_list_insert(attrs, pango_attr_insert_hyphens_new(FALSE)); // not in the names of files, and Chinese fonts have a wide one
	pango_attr_list_insert(attrs, pango_attr_line_height_new_absolute((int)(PITCH * st->size * PANGO_SCALE)));
	fit_marks(attrs, copy);
	pango_layout_set_attributes(l, attrs);
	pango_attr_list_unref(attrs);
	if (lines == 1) {
		pango_layout_set_single_paragraph_mode(l, TRUE);
	}
	if (w > 0) {
		pango_layout_set_width(l, (int)floor(w * PANGO_SCALE));
		pango_layout_set_height(l, -lines);
		pango_layout_set_wrap(l, PANGO_WRAP_WORD_CHAR);
		pango_layout_set_ellipsize(l, PANGO_ELLIPSIZE_END);
		pango_layout_set_alignment(l, st->align == UI_CENTER ? PANGO_ALIGN_CENTER : st->align == UI_RIGHT ? PANGO_ALIGN_RIGHT : PANGO_ALIGN_LEFT);
		// Pango counts the lines of every paragraph by itself.
		for (char *s; pango_layout_get_line_count(l) > lines && (s = strrchr(copy, '\n'));) {
			*s = ' ';
			pango_layout_set_text(l, copy, -1);
		}
	}
	g_free(copy);
	return l;
}

// The box of a text goes from ASCENT above its first line to DESCENT below its last one, whatever room the font asks for
// (parts of its size; what Adwaita Sans asks for). Chinese fonts want far more above the line than below it: with their own
// boxes a text would stand too low in its button, and everything would move when the language changes.
#define ASCENT 0.96875
#define DESCENT 0.24121

static double
box(PangoLayout *l, double size, double *over)
{
	PangoLayoutIter *i = pango_layout_get_iter(l);
	double first = (double)pango_layout_iter_get_baseline(i) / PANGO_SCALE;
	while (pango_layout_iter_next_line(i)) {
	}
	double last = (double)pango_layout_iter_get_baseline(i) / PANGO_SCALE;
	pango_layout_iter_free(i);
	*over = first - ASCENT * size; // what the font wants above that
	return last - first + (ASCENT + DESCENT) * size;
}

static double
text_at(cairo_t *cr, const char *text, double x, double y, bool mid, double w, struct ui_text st)
{
	PangoLayout *l = layout(cr, text, w, &st);
	double over, h = box(l, st.size, &over);
	if (ui_offline && pango_layout_is_ellipsized(l)) {
		printf("cut: %s\n", text);
		draw_cuts++;
	}
	ui_color(cr, st.rgb ? st.rgb : UI_TEXT, st.alpha > 0 ? st.alpha : 1);
	cairo_move_to(cr, x, (mid ? y - h / 2 : y) - over);
	pango_cairo_show_layout(cr, l);
	cairo_new_path(cr);
	g_object_unref(l);
	return h;
}

double
ui_text(cairo_t *cr, const char *text, double x, double y, double w, struct ui_text style)
{
	return text_at(cr, text, x, y, false, w, style);
}

void
ui_text_mid(cairo_t *cr, const char *text, double x, double cy, double w, struct ui_text style)
{
	text_at(cr, text, x, cy, true, w, style);
}

double
ui_text_width(const char *text, struct ui_text style)
{
	style.lines = 1;
	PangoLayout *l = layout(measure, text, 0, &style);
	PangoRectangle r;
	pango_layout_get_extents(l, NULL, &r);
	g_object_unref(l);
	return (double)r.width / PANGO_SCALE;
}

double
ui_text_height(const char *text, double w, struct ui_text style)
{
	PangoLayout *l = layout(measure, text, w, &style);
	double over, h = box(l, style.size, &over);
	g_object_unref(l);
	return h;
}

bool
ui_chinese(void)
{
	return chinese;
}

const char *
ui_app_locale(void)
{
	return app_locale;
}

void
ui_language(const char *setting)
{
	bool want = !strcmp(setting, "zh");
	if (!strcmp(setting, "auto")) {
		const char *l = getenv("LC_ALL");
		l = l && l[0] ? l : getenv("LC_MESSAGES");
		l = l && l[0] ? l : getenv("LANG");
		want = l && !strncmp(l, "zh", 2);
	}
	want = want && chinese_font;
	setlocale(LC_COLLATE, want ? "zh_CN.UTF-8" : ""); // the order of names: in the one of English, Chinese ones would seem to have none
	const char *lang = want ? "LANG=zh_CN.UTF-8" : "LANG=en_US.UTF-8";
	locale_t there = strcmp(setting, "auto") ? newlocale(LC_ALL_MASK, strchr(lang, '=') + 1, (locale_t)0) : (locale_t)0;
	app_locale = there ? lang : NULL;
	if (there) {
		freelocale(there);
	}
	if (want != chinese) {
		chinese = want;
		panels_redraw_all();
	}
}

/*
 * Icons.
 */

static struct picture
{
	char name[256];
	int px;
	uint32_t rgb;
	cairo_surface_t *surface; // NULL: the file cannot be used
	bool own;
	struct timespec when; // files of others: they may be written while this program runs
	off_t size;
} pictures[256];
static int npictures, next_picture;

static cairo_surface_t *
render_svg(const char *path, int px, const char *css)
{
	GError *err = NULL;
	RsvgHandle *h = rsvg_handle_new_from_file(path, &err);
	if (!h) {
		fprintf(stderr, "psl-shell: %s: %s\n", path, err ? err->message : "cannot be read");
		g_clear_error(&err);
		return NULL;
	}
	if (css) {
		rsvg_handle_set_stylesheet(h, (const guint8 *)css, strlen(css), NULL);
	}
	cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, px, px);
	cairo_t *cr = cairo_create(s);
	RsvgRectangle vp = {0, 0, px, px};
	bool ok = rsvg_handle_render_document(h, cr, &vp, &err);
	if (!ok) {
		fprintf(stderr, "psl-shell: %s: %s\n", path, err ? err->message : "cannot be drawn");
		g_clear_error(&err);
	}
	cairo_destroy(cr);
	g_object_unref(h);
	if (!ok) {
		cairo_surface_destroy(s);
		return NULL;
	}
	return s;
}

static cairo_surface_t *
render_png(const char *path, int px)
{
	cairo_surface_t *in = cairo_image_surface_create_from_png(path);
	if (cairo_surface_status(in) != CAIRO_STATUS_SUCCESS) {
		fprintf(stderr, "psl-shell: %s: %s\n", path, cairo_status_to_string(cairo_surface_status(in)));
		cairo_surface_destroy(in);
		return NULL;
	}
	int w = cairo_image_surface_get_width(in), h = cairo_image_surface_get_height(in);
	double f = (double)px / (w > h ? w : h);
	cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, px, px);
	cairo_t *cr = cairo_create(s);
	cairo_translate(cr, (px - w * f) / 2, (px - h * f) / 2);
	cairo_scale(cr, f, f);
	cairo_set_source_surface(cr, in, 0, 0);
	cairo_pattern_set_filter(cairo_get_source(cr), CAIRO_FILTER_BEST);
	cairo_paint(cr);
	cairo_destroy(cr);
	cairo_surface_destroy(in);
	return s;
}

static void
file_state(const char *path, struct timespec *when, off_t *size)
{
	struct stat st;
	bool there = stat(path, &st) == 0;
	*when = there ? st.st_mtim : (struct timespec){0};
	*size = there ? st.st_size : -1;
}

bool
ui_icons_changed(void)
{
	bool any = false;
	for (int i = npictures - 1; i >= 0; i--) {
		struct timespec when;
		off_t size;
		if (pictures[i].own) {
			continue;
		}
		file_state(pictures[i].name, &when, &size);
		if (when.tv_sec == pictures[i].when.tv_sec && when.tv_nsec == pictures[i].when.tv_nsec && size == pictures[i].size) {
			continue;
		}
		if (pictures[i].surface) {
			cairo_surface_destroy(pictures[i].surface);
		}
		pictures[i] = pictures[--npictures];
		pictures[npictures].surface = NULL;
		any = true;
	}
	return any;
}

static cairo_surface_t *
picture(const char *path, bool own, int px, uint32_t rgb)
{
	for (int i = 0; i < npictures; i++) {
		if (pictures[i].px == px && pictures[i].rgb == rgb && !strcmp(pictures[i].name, path)) {
			return pictures[i].surface;
		}
	}
	int k = npictures < 256 ? npictures++ : (next_picture++ & 255);
	if (pictures[k].surface) {
		cairo_surface_destroy(pictures[k].surface);
	}
	snprintf(pictures[k].name, sizeof(pictures[k].name), "%s", path);
	pictures[k].px = px;
	pictures[k].rgb = rgb;
	pictures[k].own = own;
	file_state(path, &pictures[k].when, &pictures[k].size); // before it is read
	size_t n = strlen(path);
	char css[64];
	snprintf(css, sizeof(css), "svg { color: #%06x; }", rgb & 0xffffff);
	if (n > 4 && !strcmp(path + n - 4, ".svg")) {
		pictures[k].surface = render_svg(path, px, own ? css : NULL);
	} else {
		pictures[k].surface = render_png(path, px);
	}
	return pictures[k].surface;
}

// Draws a square picture centred at cx, cy, one pixel of it on one pixel of the canvas.
static bool
paint(cairo_t *cr, const char *path, bool own, double cx, double cy, double size, uint32_t rgb, double alpha)
{
	double sx = size, sy = 0;
	cairo_user_to_device_distance(cr, &sx, &sy);
	int px = (int)lround(hypot(sx, sy));
	if (px < 1) {
		return true;
	}
	cairo_surface_t *s = picture(path, own, px, rgb);
	if (!s) {
		return false;
	}
	double x = cx, y = cy;
	cairo_user_to_device(cr, &x, &y);
	cairo_save(cr);
	cairo_identity_matrix(cr);
	cairo_set_source_surface(cr, s, round(x - px / 2.0), round(y - px / 2.0));
	cairo_paint_with_alpha(cr, alpha);
	cairo_restore(cr);
	return true;
}

void
ui_icon(cairo_t *cr, const char *name, double cx, double cy, double size, uint32_t rgb, double alpha)
{
	char path[256 + 64];
	snprintf(path, sizeof(path), "%s/%s.svg", icon_dir, name);
	if (strlen(path) >= sizeof(pictures[0].name) || !paint(cr, path, true, cx, cy, size, rgb, alpha)) {
		// Something shows where the icon belongs.
		cairo_arc(cr, cx, cy, size / 4, 0, 2 * M_PI);
		ui_color(cr, rgb, alpha);
		cairo_fill(cr);
	}
}

void
ui_app_icon(cairo_t *cr, const char *file, const char *name, double cx, double cy, double d)
{
	static const uint32_t grounds[] = {0x2F6E8F, 0x7A5BA6, 0x3B7F5C, 0xA6603B, 0x8F3F5E, 0x4A5FA8, 0x7B7A2E, 0x5A6B72};
	bool have = file && file[0];
	unsigned sum = 0;
	for (const unsigned char *c = (const unsigned char *)name; *c; c++) {
		sum = sum * 31 + *c;
	}
	cairo_arc(cr, cx, cy, d / 2, 0, 2 * M_PI);
	ui_color(cr, have ? 0xE6ECEA : grounds[sum % 8], 1);
	cairo_fill(cr);
	if (have && paint(cr, file, false, cx, cy, d * 0.62, 0, 1)) {
		return;
	}
	if (have) {
		cairo_arc(cr, cx, cy, d / 2, 0, 2 * M_PI);
		ui_color(cr, grounds[sum % 8], 1);
		cairo_fill(cr);
	}
	// The first character of the name, a small letter as a capital one.
	char first[8] = "?";
	if (name[0]) {
		const char *end = g_utf8_find_next_char(name, NULL);
		size_t n = (size_t)(end - name);
		if (n < sizeof(first)) {
			memcpy(first, name, n);
			first[n] = 0;
			if (n == 1) {
				first[0] = g_ascii_toupper(first[0]);
			}
		}
	}
	bool offline = ui_offline;
	ui_offline = false; // not a text that can be cut
	ui_text_mid(cr, first, cx - d / 2, cy, d, (struct ui_text){.size = d * 0.46, .weight = 600, .rgb = 0xFFFFFF, .align = UI_CENTER});
	ui_offline = offline;
}

/*
 * Widgets.
 */

struct look
{
	uint32_t ground;
	double ground_alpha, alpha;
	bool ring;
	double scale;
};

static struct look
look(const struct panel *p, const char *region, unsigned flags)
{
	bool hot = ui_hot(p, region), down = ui_down(p, region);
	struct look l = {.ground = UI_TILE, .ground_alpha = 1, .alpha = 1, .ring = hot || down, .scale = down ? 0.95 : 1};
	if (flags & UI_ON) {
		l.ground = UI_ACCENT;
	} else if (hot || down) {
		l.ground = (flags & UI_RED) ? UI_DANGER : UI_TILE_HOT;
	} else if (flags & UI_FLAT) {
		l.ground_alpha = 0;
	}
	if (flags & UI_FAINT) {
		l.alpha = 0.45;
		l.ground_alpha *= 0.6;
	}
	return l;
}

static void
begin_scaled(cairo_t *cr, double cx, double cy, double s)
{
	cairo_save(cr);
	cairo_translate(cr, cx, cy);
	cairo_scale(cr, s, s);
	cairo_translate(cr, -cx, -cy);
}

void
ui_round_button(struct panel *p, cairo_t *cr, const char *region, const char *icon, double cx, double cy, double d, double hw,
                double hh, unsigned flags)
{
	ui_region(p, region, UI_BUTTON, cx - hw / 2, cy - hh / 2, hw, hh);
	struct look l = look(p, region, flags);
	begin_scaled(cr, cx, cy, l.scale);
	ui_box(cr, cx - d / 2, cy - d / 2, d, d, d / 2, l.ground, l.ground_alpha);
	ui_icon(cr, icon, cx, cy, round(d * 0.5), UI_TEXT, l.alpha);
	if (l.ring) {
		ui_ring(cr, cx - d / 2, cy - d / 2, d, d, d / 2);
	}
	cairo_restore(cr);
}

#define BELOW_D 48.0 // of the buttons below a panel
#define BELOW_W 64.0 // of their regions

void
ui_home_button(struct panel *p, cairo_t *cr, double cx, double cy)
{
	if (!ui_hot(p, "home") && !ui_down(p, "home")) {
		ui_shade(cr, cx, cy, 28);
	}
	ui_round_button(p, cr, "home", "home", cx, cy, BELOW_D, BELOW_W, 56, UI_FLAT);
}

void
ui_close_button(struct panel *p, cairo_t *cr, double cx, double cy, double hh)
{
	const double d = BELOW_D, x = cx - d / 2, y = cy - d / 2;
	ui_region(p, "close", UI_BUTTON, cx - BELOW_W / 2, cy - hh / 2, BELOW_W, hh);
	struct look l = look(p, "close", 0);
	begin_scaled(cr, cx, cy, l.scale);
	ui_box(cr, x, y, d, d, d / 2, UI_TEXT, l.ring ? 0.95 : 0.6);
	ui_round(cr, x + 0.5, y + 0.5, d - 1, d - 1, d / 2);
	ui_color(cr, UI_PLATE, 0.3);
	cairo_set_line_width(cr, 1);
	cairo_stroke(cr);
	ui_icon(cr, "close", cx, cy, d / 2, UI_PLATE, 1);
	if (l.ring) {
		ui_ring(cr, x, y, d, d, d / 2);
	}
	cairo_restore(cr);
}

void
ui_pill(struct panel *p, cairo_t *cr, const char *region, const char *icon, const char *title, const char *sub, double x,
        double y, double w, double h, unsigned flags)
{
	ui_region(p, region, UI_BUTTON, x, y, w, h);
	struct look l = look(p, region, flags);
	double r = fmin(h / 2, 28), tx = x + 16;
	begin_scaled(cr, x + w / 2, y + h / 2, l.scale);
	ui_box(cr, x, y, w, h, r, l.ground, l.ground_alpha);
	if (icon) {
		ui_icon(cr, icon, x + 28, y + h / 2, 24, UI_TEXT, l.alpha);
		tx = x + 48;
	}
	struct ui_text t1 = {.size = 14, .weight = 600, .alpha = l.alpha};
	struct ui_text t2 = {.size = 12, .weight = 400, .alpha = l.alpha, .rgb = flags & UI_ON ? UI_TEXT : UI_TEXT2};
	double tw = x + w - 8 - tx;
	if (sub && sub[0]) {
		double h1 = ui_text_height(title, tw, t1), h2 = ui_text_height(sub, tw, t2);
		double top = y + (h - h1 - h2) / 2;
		ui_text(cr, title, tx, top, tw, t1);
		ui_text(cr, sub, tx, top + h1, tw, t2);
	} else {
		ui_text_mid(cr, title, tx, y + h / 2, tw, t1);
	}
	if (l.ring) {
		ui_ring(cr, x, y, w, h, r);
	}
	cairo_restore(cr);
}

void
ui_text_button(struct panel *p, cairo_t *cr, const char *region, const char *text, double x, double y, double w, double h,
               unsigned flags)
{
	if (region) {
		ui_region(p, region, UI_BUTTON, x, y, w, h);
	}
	struct look l = look(p, region ? region : "", flags);
	double r = fmin(h / 2, 28);
	begin_scaled(cr, x + w / 2, y + h / 2, l.scale);
	ui_box(cr, x, y, w, h, r, l.ground, l.ground_alpha);
	uint32_t rgb = (flags & UI_RED) && !l.ring ? 0xFF8A7E : UI_TEXT;
	ui_text_mid(cr, text, x + 12, y + h / 2, w - 24, (struct ui_text){.size = 16, .weight = 600, .alpha = l.alpha, .rgb = rgb, .align = UI_CENTER});
	if (l.ring) {
		ui_ring(cr, x, y, w, h, r);
	}
	cairo_restore(cr);
}

#define SLIDER_PAD 4.0

void
ui_slider(struct panel *p, cairo_t *cr, const char *region, const char *icon, double value, double x, double y, double w, double h,
          unsigned flags)
{
	ui_region(p, region, UI_SLIDER, x, y, w, h);
	struct look l = look(p, region, flags & ~(unsigned)UI_ON);
	double bar = h - 2 * SLIDER_PAD;
	ui_box(cr, x, y, w, h, h / 2, l.ring ? UI_TILE_HOT : UI_TILE, l.ground_alpha);
	if (!(flags & UI_FAINT)) {
		value = value < 0 ? 0 : value > 1 ? 1 : value;
		ui_box(cr, x + SLIDER_PAD, y + SLIDER_PAD, bar + value * (w - 2 * SLIDER_PAD - bar), bar, bar / 2, UI_ACCENT, 1);
	}
	ui_icon(cr, icon, x + h / 2, y + h / 2, 24, UI_TEXT, l.alpha);
	if (l.ring) {
		ui_ring(cr, x, y, w, h, h / 2);
	}
}

double
ui_slider_at(double px, double x, double w, double h)
{
	double bar = h - 2 * SLIDER_PAD, room = w - 2 * SLIDER_PAD - bar;
	double v = room > 0 ? (px - x - SLIDER_PAD - bar / 2) / room : 0;
	return v < 0 ? 0 : v > 1 ? 1 : v;
}

/*
 * Start.
 */

void
draw_scale(int scale)
{
	cairo_identity_matrix(measure);
	cairo_scale(measure, scale, scale);
}

void
draw_init(const char *data_dir)
{
	snprintf(icon_dir, sizeof(icon_dir), "%s/icons", data_dir);
	cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, 1, 1);
	measure = cairo_create(s);
	cairo_surface_destroy(s);
	struct ui_text st = {.size = 16};
	PangoLayout *l = layout(measure, "中文主页设置关闭", 0, &st);
	chinese_font = pango_layout_get_unknown_glyphs_count(l) == 0;
	g_object_unref(l);
}

void
ui_init(const char *data_dir, bool offline)
{
	ui_offline = offline;
	draw_init(data_dir);
}
