// SPDX-License-Identifier: BSL-1.0
/*
 * words - the words of GTK in NetSurf (05-shell.md 10.3). psl-browser loads this into NetSurf, and into nothing else.
 *
 * netsurf-gtk3 has functions of its own with the names gettext, dgettext and dcgettext, which look into the table of its own
 * texts. The linker gives them to every library in the process. So GTK asks NetSurf for its words, gets none, and shows its
 * dialogs in English whatever the language is.
 *
 * Loaded before the libraries (LD_PRELOAD), this file answers in the place of the three functions of GLib through which GTK asks:
 * for the words of a library it goes to the C library, for those of NetSurf (without a domain) to NetSurf, as before.
 *
 * It is a module of GTK as well (GTK_MODULES), for what NetSurf never asks anybody about: names of icons on buttons, titles, two
 * words in its menus, the bar with a title and a button to close it that a window has elsewhere (nobody draws it here), an address
 * that is marked when it is pinched, and the known addresses that come up while one types on the screen.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <glib-object.h>
#include <libintl.h>
#include <stdbool.h>
#include <string.h>

// All that is needed of GTK 3, which does not change any more: the package is built without its headers. A program without GTK
// that is started in the place of NetSurf, a script say, can load this file as well: then these are not there, nor ever called.
typedef struct
{
	const char *id, *label;
	unsigned state, key;
	const char *domain;
} GtkStockItem;
__attribute__((weak)) void gtk_stock_add(const GtkStockItem *items, unsigned n);
__attribute__((weak)) GType gtk_widget_get_type(void);
__attribute__((weak)) GType gtk_window_get_type(void);
__attribute__((weak)) GType gtk_menu_item_get_type(void);
__attribute__((weak)) GObject *gtk_bin_get_child(GObject *bin);
__attribute__((weak)) GObject *gtk_header_bar_new(void);
__attribute__((weak)) void gtk_widget_show(GObject *widget);
__attribute__((weak)) GObject *gtk_window_get_titlebar(GObject *window);
__attribute__((weak)) gboolean gtk_window_get_modal(GObject *window);
__attribute__((weak)) void gtk_window_set_titlebar(GObject *window, GObject *bar);
__attribute__((weak)) GType gtk_editable_get_type(void);
__attribute__((weak)) GType gtk_entry_get_type(void);
__attribute__((weak)) GType gtk_entry_completion_get_type(void);
__attribute__((weak)) GObject *gtk_entry_get_completion(GObject *entry);
__attribute__((weak)) GObject *gtk_entry_completion_get_model(GObject *completion);
__attribute__((weak)) void gtk_list_store_clear(GObject *list);
__attribute__((weak)) GType gtk_tool_item_get_type(void);
__attribute__((weak)) GObject *gtk_widget_get_ancestor(GObject *widget, GType type);
__attribute__((weak)) gboolean gtk_widget_has_focus(GObject *widget);
__attribute__((weak)) gboolean gtk_widget_get_mapped(GObject *widget);
__attribute__((weak)) void *gtk_widget_get_window(GObject *widget);
__attribute__((weak)) void gtk_widget_destroy(GObject *widget);
__attribute__((weak)) gboolean gdk_window_is_visible(void *window);
__attribute__((weak)) gboolean gtk_widget_is_focus(GObject *widget);
__attribute__((weak)) gboolean gtk_editable_get_selection_bounds(GObject *field, int *from, int *to);
__attribute__((weak)) void gtk_editable_select_region(GObject *field, int from, int to);
__attribute__((weak)) gboolean gdk_event_get_button(const void *event, guint *button);
void gtk_module_init(int *argc, char ***argv);

#define GTK "gtk30" // the domain of its words
#define DOWNLOADS "Downloads - NetSurf"

// What NetSurf has in English only; and a wrong word in its own table: the menu "Edit" is called "Quit" in Chinese.
static const struct
{
	const char *en, *zh;
} own[] = {
    {DOWNLOADS, "下载"}, {"Resume", "继续"}, {"Open File", "打开文件"}, {"Save File", "保存文件"}, {"Select File", "选择文件"},
    {"Stop", "停止"}, {"退出(_E)", "编辑(_E)"},
    // its windows for the history, the bookmarks, the cookies and the text of a page
    {"NetSurf Global History", "全局历史记录"}, {"NetSurf Bookmarks", "书签"}, {"NetSurf Cookies", "Cookies"},
    {"_File", "文件(_F)"}, {"_Edit", "编辑(_E)"}, {"_View", "视图(_V)"}, {"_Launch", "打开(_L)"}, {"_Help", "帮助(_H)"},
    {"_Export", "导出(_E)"}, {"New _folder", "新建文件夹(_F)"}, {"New _entry", "新建书签(_E)"}, {"_Delete", "删除(_D)"},
    {"D_elete all", "全部删除(_E)"}, {"_Select all", "全选(_S)"}, {"_Clear selection", "取消选择(_C)"}, {"_Expand", "展开(_E)"},
    {"_Collapse", "收起(_C)"}, {"Collapse", "收起"}, {"_All", "全部(_A)"}, {"_Directories", "文件夹(_D)"},
    {"Add_resses", "网址(_R)"}, {"_Domains", "网站(_D)"}, {"_Cookies", "Cookies(_C)"},
};

static const char *
own_word(const char *text)
{
	bool chinese = g_str_has_prefix(g_get_language_names()[0], "zh");
	for (size_t i = 0; chinese && i < G_N_ELEMENTS(own); i++) {
		if (!strcmp(own[i].en, text)) {
			return own[i].zh;
		}
	}
	return text;
}

const gchar *
g_dgettext(const gchar *domain, const gchar *text)
{
	static char *(*library)(const char *, const char *);
	if (!library) {
		*(void **)&library = dlsym(RTLD_NEXT, "dgettext"); // the next one after this file: that of NetSurf comes before it
	}
	if (domain && library) {
		return library(domain, text);
	}
	const char *word = dgettext(domain, text);
	return strcmp(word, text) ? word : own_word(text);
}

const gchar *
g_dpgettext2(const gchar *domain, const gchar *context, const gchar *text)
{
	char *both = g_strconcat(context, "\004", text, NULL);
	const char *word = g_dgettext(domain, both);
	word = word == both ? text : word;
	g_free(both);
	return word;
}

// Context and text in one, with a character 4 between them, and the text begins at "offset". With 0 it is "context|text", or a
// text alone.
const gchar *
g_dpgettext(const gchar *domain, const gchar *both, gsize offset)
{
	const char *word = g_dgettext(domain, both), *bar = strchr(both, '|');
	if (word != both) {
		return word;
	}
	if (offset || !bar) {
		return both + offset;
	}
	char *context = g_strndup(both, (gsize)(bar - both));
	word = g_dpgettext2(domain, context, bar + 1);
	g_free(context);
	return word;
}

// Puts right what a widget says. Returns what it says now, to be freed.
static char *
put_right(GObject *widget, const char *property)
{
	char *text = NULL;
	g_object_get(widget, property, &text, NULL);
	const char *word = text ? own_word(text) : NULL;
	if (word != text) {
		g_object_set(widget, property, word, NULL);
		g_free(text);
		text = g_strdup(word);
	}
	return text;
}

static gboolean
to_be_shown(GSignalInvocationHint *hint, guint n, const GValue *values, gpointer data)
{
	(void)hint;
	(void)n;
	(void)data;
	GObject *widget = g_value_get_object(values);
	if (g_type_is_a(G_OBJECT_TYPE(widget), gtk_menu_item_get_type()) && gtk_bin_get_child(widget)) { // a line between two has none
		g_free(put_right(widget, "label"));
	}
	if (g_type_is_a(G_OBJECT_TYPE(widget), gtk_window_get_type())) {
		char *title = put_right(widget, "title"); // that of the list of downloads is translated already
		// This list comes up by itself in front of the page, and has no button that takes it away.
		if (title && !strcmp(title, own_word(DOWNLOADS)) && !gtk_window_get_titlebar(widget)) {
			GObject *bar = gtk_header_bar_new();
			g_object_set(bar, "title", title, "show-close-button", TRUE, "decoration-layout", ":close", NULL);
			gtk_widget_show(bar);
			gtk_window_set_titlebar(widget, bar);
		}
		g_free(title);
	}
	return TRUE; // and the next one as well
}

// A pinch into the line with the address, or into the field beside it, marks all that is in there: what is typed or pasted then
// takes its place. Another one goes where it hits, until Enter or a choice from the list has taken the user somewhere: NetSurf
// leaves the cursor in the line then. GTK marks only what one comes to with Tab.
static GObject *known; // the field into which the last pinch went

static bool
in_the_bar(GObject *widget)
{
	return g_type_is_a(G_OBJECT_TYPE(widget), gtk_editable_get_type()) && gtk_widget_get_ancestor(widget, gtk_tool_item_get_type());
}

// While one types an address, GTK shows the known ones that begin like it, but only when it knows the device that the letters come
// from. It asks the event that has changed the text, and there is none when an input method types, as the keyboard on the screen
// does. So the text "changes" with the pinch into the line, and there is nothing to be shown yet.
static void
know_the_device(GObject *line)
{
	GObject *known_ones = gtk_entry_get_completion(line);
	if (known_ones) {
		g_signal_emit_by_name(line, "changed");
		gtk_list_store_clear(gtk_entry_completion_get_model(known_ones));
	}
}

static gboolean
pinched(GSignalInvocationHint *hint, guint n, const GValue *values, gpointer down)
{
	static GObject *entered; // by the pinch that has just begun
	GObject *widget = g_value_get_object(values);
	guint button = 0;
	(void)hint;
	(void)n;
	if (down) {
		bool field = in_the_bar(widget);
		entered = field && !(widget == known && gtk_widget_has_focus(widget)) ? widget : NULL;
		known = field ? widget : known;
		if (field) {
			know_the_device(widget);
		}
		gdk_event_get_button(g_value_get_boxed(values + 1), &button);
	}
	// The menu, in which is "Paste", comes at once and gets the rest of the pinch. The icon in the line does not take the cursor.
	bool now = down ? button == 3 : gtk_widget_has_focus(widget);
	if (widget == entered && now && !gtk_editable_get_selection_bounds(widget, NULL, NULL)) {
		gtk_editable_select_region(widget, 0, -1);
	}
	return TRUE;
}

static gboolean
unmark(gpointer widget)
{
	if (!gtk_widget_is_focus(widget)) {
		gtk_editable_select_region(widget, 0, 0);
	}
	return G_SOURCE_REMOVE;
}

// The mark goes when the cursor goes to another place in the window, but stays while the window is left for the menu. It goes only
// when the line has let go of the input method, which would take this for a pinch into the line (9.8): the keyboard flashed up.
static gboolean
left_alone(GSignalInvocationHint *hint, guint n, const GValue *values, gpointer data)
{
	GObject *widget = g_value_get_object(values);
	(void)hint;
	(void)n;
	(void)data;
	if (in_the_bar(widget) && !gtk_widget_is_focus(widget)) {
		g_idle_add_full(G_PRIORITY_HIGH, unmark, g_object_ref(widget), g_object_unref);
	}
	return TRUE;
}

static gboolean
went_there(GSignalInvocationHint *hint, guint n, const GValue *values, gpointer data)
{
	(void)hint;
	(void)n;
	(void)values;
	(void)data;
	known = NULL;
	return TRUE;
}

// sway takes the little window about the page away when the focus goes to another window. NetSurf does not hear of that, and the
// window still had GTK's grab: the next pinch was lost, and the browser did not listen when it was to close.
static gboolean
close_it(gpointer window)
{
	gboolean done = FALSE;
	if (gtk_widget_get_mapped(window)) {
		g_signal_emit_by_name(window, "delete-event", NULL, &done); // NetSurf forgets it
		if (!done) {
			gtk_widget_destroy(window);
		}
	}
	return G_SOURCE_REMOVE;
}

static gboolean
taken_away(GSignalInvocationHint *hint, guint n, const GValue *values, gpointer data)
{
	GObject *window = g_value_get_object(values);
	(void)hint;
	(void)n;
	(void)data;
	if (g_type_is_a(G_OBJECT_TYPE(window), gtk_window_get_type()) && gtk_window_get_modal(window) && gtk_widget_get_mapped(window) &&
	    !gdk_window_is_visible(gtk_widget_get_window(window))) {
		// The browser may have been told to close in the same moment: that is read after this.
		g_idle_add_full(G_PRIORITY_HIGH, close_it, g_object_ref(window), g_object_unref);
	}
	return TRUE;
}

// The programs that NetSurf may start are not to load this file. psl-browser has put it in front of what was there before.
static void
take_out(const char *variable)
{
	const char *all = g_getenv(variable), *rest = all ? strchr(all, ':') : NULL;
	char *others = g_strdup(rest ? rest + 1 : "");
	others[0] ? (void)g_setenv(variable, others, TRUE) : g_unsetenv(variable);
	g_free(others);
}

void
gtk_module_init(int *argc, char ***argv)
{
	(void)argc;
	(void)argv;
	// GTK looks up the label of every button of a dialog here.
	const GtkStockItem items[] = {
	    {"document-save", "_Save", 0, 0, GTK}, {"document-save-as", "Save _As", 0, 0, GTK}, {"_Cancel", "_Cancel", 0, 0, GTK},
	    {"_Open", "_Open", 0, 0, GTK},         {"_Replace", g_dgettext(GTK, "_Replace"), 0, 0, NULL},
	};
	gtk_stock_add(items, G_N_ELEMENTS(items));
	g_type_class_unref(g_type_class_ref(gtk_widget_get_type())); // now it has its signals
	g_signal_add_emission_hook(g_signal_lookup("show", gtk_widget_get_type()), 0, to_be_shown, NULL, NULL);
	g_signal_add_emission_hook(g_signal_lookup("button-press-event", gtk_widget_get_type()), 0, pinched, "", NULL);
	g_signal_add_emission_hook(g_signal_lookup("button-release-event", gtk_widget_get_type()), 0, pinched, NULL, NULL);
	g_signal_add_emission_hook(g_signal_lookup("focus-out-event", gtk_widget_get_type()), 0, left_alone, NULL, NULL);
	g_signal_add_emission_hook(g_signal_lookup("window-state-event", gtk_widget_get_type()), 0, taken_away, NULL, NULL);
	g_type_class_unref(g_type_class_ref(gtk_entry_get_type()));
	g_signal_add_emission_hook(g_signal_lookup("activate", gtk_entry_get_type()), 0, went_there, NULL, NULL);
	g_type_class_unref(g_type_class_ref(gtk_entry_completion_get_type()));
	g_signal_add_emission_hook(g_signal_lookup("match-selected", gtk_entry_completion_get_type()), 0, went_there, NULL, NULL);
	take_out("GTK_MODULES");
	take_out("LD_PRELOAD");
}
