// SPDX-License-Identifier: BSL-1.0
/*
 * caret - says when one can type in a page (05-shell.md 9.8, 10.3). Part of psl-browser-words.so, which only NetSurf loads.
 *
 * NetSurf has an input context for every page and hands it the keys, but it never says that the cursor is in a field. No input
 * method hears of it then: the keyboard does not come up, and there is no Chinese with a real one.
 *
 * It can be seen from outside. NetSurf connects the context and the view of a page with the same data. It has the strip of the
 * cursor drawn anew, one wide, where it was and where it is now, and then gives the view the focus. When it takes the cursor
 * away, which it also does when the view loses the focus, it only has the strip drawn where it was. It resets the context for
 * every click into the page, before it looks what is there.
 *
 * Three times it only hides the cursor, and the field keeps the keys: while words are selected (it has the field drawn anew just
 * before), in a frame of a page as soon as the click is over that has put the cursor there, and when the window is there again
 * after another one, or a menu, has had the focus. When there is another page meanwhile, it has nothing drawn for a cursor that is
 * not seen. The title of the window says that then.
 *
 * It forgets that a page can be pulled: it does not say where the cursor is then, and draws it where it would be otherwise.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <glib-object.h>
#include <pango/pangocairo.h>
#include <pthread.h>
#include <setjmp.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

// As in words.c: there are no headers of GTK 3 where this is built, and nothing of it in a program without GTK.
typedef cairo_rectangle_int_t GdkRectangle;
__attribute__((weak)) GType gtk_layout_get_type(void);
__attribute__((weak)) void *gtk_widget_get_window(GObject *widget);
__attribute__((weak)) void gtk_im_context_set_client_window(GObject *context, void *window);
__attribute__((weak)) void gtk_im_context_set_cursor_location(GObject *context, const GdkRectangle *area);
__attribute__((weak)) void gtk_im_context_focus_in(GObject *context);
__attribute__((weak)) void gtk_im_context_focus_out(GObject *context);
__attribute__((weak)) void gtk_im_context_set_surrounding(GObject *context, const char *text, int bytes, int cursor);
__attribute__((weak)) void gtk_im_context_get_preedit_string(GObject *context, char **text, PangoAttrList **look, int *cursor);
__attribute__((weak)) void gtk_widget_queue_draw(GObject *widget);
__attribute__((weak)) gboolean gtk_widget_is_focus(GObject *widget);
__attribute__((weak)) GObject *gtk_window_get_focus(GObject *window);
__attribute__((weak)) const char *gtk_window_get_title(GObject *window);
__attribute__((weak)) gboolean gtk_get_current_event_state(guint *state);
__attribute__((weak)) GObject *gtk_scrollable_get_hadjustment(GObject *view);
__attribute__((weak)) GObject *gtk_scrollable_get_vadjustment(GObject *view);
__attribute__((weak)) double gtk_adjustment_get_value(GObject *adjustment);
__attribute__((weak)) GType gtk_drawing_area_get_type(void);
__attribute__((weak)) gboolean gdk_event_get_keyval(const void *event, guint *key);
void gtk_widget_queue_draw_area(GObject *widget, int x, int y, int w, int h);
void gtk_widget_grab_focus(GObject *widget);
void gtk_window_set_title(GObject *window, const char *title);
void gtk_im_context_reset(GObject *context);
void gtk_im_context_set_use_preedit(GObject *context, gboolean use);

struct page
{
	GObject *view, *context; // the context may go first
	GdkRectangle strip;      // the cursor, in the page
	bool there;              // there is a cursor
	bool hidden;             // it is not seen, but the keys go there
	bool by_click;           // the last click has put it there
	bool waits;              // it was there when the window lost the focus
	char *typed;             // letters that are not a word yet

	guint look;          // to come, when NetSurf is through with what it does now. Until now it has
	bool clicked;        // got a click into the page
	bool put;            // put the cursor somewhere, and given the view the focus
	bool drawn;          // had a strip drawn anew, and the view has not got the focus since
	GdkRectangle around; // had something else drawn anew: this, in the view
};

#define PAGE "psl-page"
#define HELD (1 << 8)        // GDK_BUTTON1_MASK, also when the button comes up
#define NO_KEYBOARD (1 << 7) // GTK_INPUT_HINT_INHIBIT_OSK
enum { LEFT = 0xff51, DOWN = 0xff54, KEYPAD_LEFT = 0xff96, KEYPAD_DOWN = 0xff99 }; // GDK_KEY_...; up and right are between these

static const struct page *writing; // the one with the cursor

static void *
next_one(const char *name)
{
	return dlsym(RTLD_NEXT, name); // that of the library
}

// A strip of the view (1: in the page; -1: of the page, in the view). The page may have been pulled in between.
static GdkRectangle
pulled(GdkRectangle strip, GObject *view, int way)
{
	strip.x += way * (int)gtk_adjustment_get_value(gtk_scrollable_get_hadjustment(view));
	strip.y += way * (int)gtk_adjustment_get_value(gtk_scrollable_get_vadjustment(view));
	return strip;
}

static void
taken_away(struct page *p)
{
	p->there = p->hidden = false;
	writing = writing == p ? NULL : writing;
	if (p->context) {
		gtk_im_context_focus_out(p->context);
	}
}

static void
put_there(struct page *p)
{
	const GdkRectangle strip = pulled(p->strip, p->view, -1);
	p->there = true;
	writing = p;
	gtk_im_context_set_client_window(p->context, gtk_widget_get_window(p->view));
	gtk_im_context_set_cursor_location(p->context, &strip);
	gtk_im_context_focus_in(p->context);
}

// NetSurf may have put the cursor somewhere and taken it away again: what counts is how it is in the end. A click that has put it
// somewhere may have hit another field: what was to become a word in the last one is not for this one, so it is left and entered.
// While the cursor is hidden, a click that has not put it anywhere has left the field: there is nothing to be drawn anew then.
static gboolean
looked(gpointer data)
{
	struct page *p = data;
	const bool gone = p->drawn && !p->hidden;
	if (p->there && (gone || (p->clicked && !p->drawn && (p->put || p->hidden)))) {
		taken_away(p);
	}
	if (p->put && !gone && p->context) {
		put_there(p);
	}
	p->look = 0;
	p->clicked = p->put = p->drawn = false;
	p->around.width = 0;
	return G_SOURCE_REMOVE;
}

static void
look_soon(struct page *p)
{
	if (!p->look) {
		p->look = g_idle_add_full(G_PRIORITY_HIGH, looked, p, NULL);
	}
}

void
gtk_widget_queue_draw_area(GObject *widget, int x, int y, int w, int h)
{
	static void (*next)(GObject *, int, int, int, int);
	if (!next) {
		*(void **)&next = next_one("gtk_widget_queue_draw_area");
	}
	next(widget, x, y, w, h);
	struct page *p = g_object_get_data(widget, PAGE);
	if (p && w != 1) {
		p->around = (GdkRectangle){x, y, w, h};
		look_soon(p);
	} else if (p && !(p->there && !p->hidden && h != p->strip.height && !p->drawn)) {
		const GdkRectangle *a = &p->around;
		guint buttons = 0;
		p->hidden = (p->there || p->put) &&
			((x >= a->x && x < a->x + a->width && y >= a->y && y < a->y + a->height) ||
			 (p->by_click && gtk_get_current_event_state(&buttons) && buttons & HELD));
		p->strip = pulled((GdkRectangle){x, y, w, h}, widget, 1);
		p->drawn = true;
		look_soon(p);
	}
}

void
gtk_widget_grab_focus(GObject *widget)
{
	static void (*next)(GObject *);
	if (!next) {
		*(void **)&next = next_one("gtk_widget_grab_focus");
	}
	next(widget);
	struct page *p = g_object_get_data(widget, PAGE);
	if (p && p->drawn) {
		p->put = true;
		p->by_click = p->clicked;
		p->drawn = p->hidden = false;
		p->around.width = 0;
	}
}

// The view loses the focus. What gets it may be a field as well, and says so next: the one in the page is left before that.
static gboolean
left(GObject *view)
{
	struct page *p = g_object_get_data(view, PAGE);
	p->waits = p->there && gtk_widget_is_focus(view); // it is still the one in its window that gets the keys
	if (p->there) {
		taken_away(p);
	}
	return FALSE;
}

static gboolean
there_again(GObject *view)
{
	struct page *p = g_object_get_data(view, PAGE);
	if (p->waits && p->context) {
		p->hidden = true;
		put_there(p);
	}
	p->waits = false;
	return FALSE;
}

void
gtk_window_set_title(GObject *window, const char *title)
{
	static void (*next)(GObject *, const char *);
	if (!next) {
		*(void **)&next = next_one("gtk_window_set_title");
	}
	const char *was = gtk_window_get_title(window);
	const bool same = was && title && !strcmp(was, title);
	next(window, title);
	GObject *view = gtk_window_get_focus(window);
	struct page *p = view && !same ? g_object_get_data(view, PAGE) : NULL;
	if (p) {
		p->waits = false;
		if (p->there && p->hidden) {
			taken_away(p);
		}
	}
}

// NetSurf does this for every click into the page. An input method would take it for one into the field that has the cursor (9.8),
// so it is not told.
void
gtk_im_context_reset(GObject *context)
{
	static void (*next)(GObject *);
	if (!next) {
		*(void **)&next = next_one("gtk_im_context_reset");
	}
	struct page *p = g_object_get_data(context, PAGE);
	if (p) {
		p->clicked = true;
		p->by_click = false;
		look_soon(p);
	} else {
		next(context);
	}
}

// The cursor: a line from its place in the page downwards. It belongs to where that is in the view.
void
cairo_line_to(cairo_t *cr, double x, double y)
{
	static void (*next)(cairo_t *, double, double);
	const struct page *p = writing;
	double x0, y0;
	if (!next) {
		*(void **)&next = next_one("cairo_line_to");
	}
	if (p && x == p->strip.x + 0.5 && y == p->strip.y + p->strip.height - 2) {
		cairo_get_current_point(cr, &x0, &y0);
		if (x0 == x && y0 == p->strip.y) {
			const GdkRectangle by = pulled((GdkRectangle){0}, p->view, -1);
			cairo_move_to(cr, x += by.x, y0 + by.y);
			y += by.y;
		}
	}
	next(cr, x, y);
}

// NetSurf shows only what is decided, so the letters are drawn here, over what comes after the cursor.
void
gtk_im_context_set_use_preedit(GObject *context, gboolean use)
{
	static void (*next)(GObject *, gboolean);
	if (!next) {
		*(void **)&next = next_one("gtk_im_context_set_use_preedit");
	}
	(void)use;
	next(context, TRUE);
}

static void
typed(GObject *context, GObject *view)
{
	struct page *p = g_object_get_data(view, PAGE);
	g_clear_pointer(&p->typed, g_free);
	gtk_im_context_get_preedit_string(context, &p->typed, NULL, NULL);
	if (p->there) {
		const GdkRectangle strip = pulled(p->strip, view, -1);
		gtk_im_context_set_cursor_location(context, &strip); // the words of a real keyboard stand there
	}
	gtk_widget_queue_draw(view);
}

static gboolean
draw(GObject *view, cairo_t *cr)
{
	const struct page *p = g_object_get_data(view, PAGE);
	if (!p->there || !p->typed || !p->typed[0]) {
		return FALSE;
	}
	PangoLayout *text = pango_cairo_create_layout(cr);
	PangoFontDescription *font = pango_font_description_from_string("sans");
	PangoAttrList *look = pango_attr_list_new();
	const GdkRectangle strip = pulled(p->strip, view, -1);
	int w, h;
	pango_font_description_set_absolute_size(font, strip.height * 0.7 * PANGO_SCALE);
	pango_attr_list_insert(look, pango_attr_underline_new(PANGO_UNDERLINE_SINGLE));
	pango_layout_set_font_description(text, font);
	pango_layout_set_attributes(text, look);
	pango_layout_set_text(text, p->typed, -1);
	pango_layout_get_pixel_size(text, &w, &h);
	cairo_set_source_rgb(cr, 1, 1, 1);
	cairo_rectangle(cr, strip.x, strip.y, w + 4, strip.height);
	cairo_fill(cr);
	cairo_set_source_rgb(cr, 0.1, 0.1, 0.1);
	cairo_move_to(cr, strip.x + 2, strip.y + (strip.height - h) / 2);
	pango_cairo_show_layout(cr, text);
	pango_attr_list_unref(look);
	pango_font_description_free(font);
	g_object_unref(text);
	return FALSE;
}

// What is in the field NetSurf tells nobody. A window that says nothing about it counts as one field (9.8), and a pinch at its
// scroll bar would bring the keyboard. So this says that there is something, always the same.
static gboolean
text_around(GObject *context)
{
	static const char some[] = "…";
	gtk_im_context_set_surrounding(context, some, sizeof(some) - 1, sizeof(some) - 1);
	return TRUE;
}

static void
page_free(gpointer data)
{
	struct page *p = data;
	writing = writing == p ? NULL : writing;
	if (p->look) {
		g_source_remove(p->look);
	}
	if (p->context) {
		if (p->there) {
			gtk_im_context_focus_out(p->context);
		}
		g_object_set_data(p->context, PAGE, NULL);
		g_object_remove_weak_pointer(p->context, (gpointer *)&p->context);
	}
	g_free(p->typed);
	g_free(p);
}

/*
 * Nothing to do with the cursor, but it goes through the same function. NetSurf ends, with all its pages, when an arrow key comes
 * to one of its lists (history, bookmarks, cookies) while no line is marked, and marks none either: it wants to bring the marked
 * one into view, and does not look whether there is one. That is so in an empty list, for left and right, and in a search for down
 * as well: at once, or once more below the last line found, where the key before has taken the mark away. The list has done its work
 * then, and all that comes is a look at an address next to zero. So this is caught, and only this: in this thread, while an arrow
 * key is with a list.
 */
struct keys
{
	gboolean (*handler)(GObject *list, void *event, gpointer data); // that of NetSurf
	gpointer data;
};

static struct sigaction before;
static sigjmp_buf without;
static pthread_t here;

static void
nothing_marked(int number, siginfo_t *info, void *context)
{
	(void)context;
	if ((uintptr_t)info->si_addr < 4096 && pthread_equal(pthread_self(), here)) {
		siglongjmp(without, 1);
	}
	sigaction(number, &before, NULL); // what has failed is done again, and ends as it does without this
}

static gboolean
key_for_list(GObject *list, void *event, gpointer data)
{
	const struct keys *keys = data;
	const struct sigaction caught = {.sa_sigaction = nothing_marked, .sa_flags = SA_SIGINFO};
	guint key = 0;
	gdk_event_get_keyval(event, &key);
	if (!(key >= LEFT && key <= DOWN) && !(key >= KEYPAD_LEFT && key <= KEYPAD_DOWN)) {
		return keys->handler(list, event, keys->data);
	}
	volatile gboolean done = TRUE;
	here = pthread_self();
	sigaction(SIGSEGV, &caught, &before);
	if (!sigsetjmp(without, 1)) {
		done = keys->handler(list, event, keys->data);
	} // else no line was marked before either: nothing has changed, and nothing has to be drawn anew
	sigaction(SIGSEGV, &before, NULL);
	return done;
}

static void
keys_free(gpointer data, GClosure *closure)
{
	(void)closure;
	g_free(data);
}

gulong
g_signal_connect_data(gpointer object, const gchar *signal, GCallback handler, gpointer data, GClosureNotify destroy, GConnectFlags flags)
{
	static gulong (*next)(gpointer, const gchar *, GCallback, gpointer, GClosureNotify, GConnectFlags);
	static GObject *view; // the last one whose keys somebody wants to have, and with what
	static gpointer with;
	if (!next) {
		*(void **)&next = next_one("g_signal_connect_data");
	}
	if (!gtk_layout_get_type) {
		return next(object, signal, handler, data, destroy, flags);
	}
	const bool keys = !strcmp(signal, "key-press-event") && data;
	if (keys && !destroy && !flags && G_TYPE_CHECK_INSTANCE_TYPE(object, gtk_drawing_area_get_type())) {
		struct keys *k = g_new(struct keys, 1);
		*k = (struct keys){(gboolean (*)(GObject *, void *, gpointer))handler, data};
		return next(object, signal, G_CALLBACK(key_for_list), k, keys_free, 0);
	}
	if (keys && G_TYPE_CHECK_INSTANCE_TYPE(object, gtk_layout_get_type())) {
		view = object;
		with = data;
	} else if (!strcmp(signal, "commit") && data && data == with) {
		struct page *p = g_new0(struct page, 1);
		p->view = view;
		p->context = object;
		g_object_add_weak_pointer(object, (gpointer *)&p->context);
		g_object_set_data(object, PAGE, p);
		g_object_set_data_full(view, PAGE, p, page_free);
		// To GTK the whole view is one field, and it says so again with every click into it (9.8). With this hint it does not, and
		// that is all it does with it.
		g_object_set(object, "input-hints", NO_KEYBOARD, NULL);
		g_signal_connect_object(object, "preedit-changed", G_CALLBACK(typed), view, 0);
		next(object, "retrieve-surrounding", G_CALLBACK(text_around), NULL, NULL, 0);
		next(view, "draw", G_CALLBACK(draw), NULL, NULL, G_CONNECT_AFTER);
		next(view, "focus-out-event", G_CALLBACK(left), NULL, NULL, 0);
		next(view, "focus-in-event", G_CALLBACK(there_again), NULL, NULL, 0);
		with = NULL;
	}
	return next(object, signal, handler, data, destroy, flags);
}
