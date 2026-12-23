// SPDX-License-Identifier: BSL-1.0
/*
 * An application for test_keyboard_view.py: a window with a text field, and in front of it a dialog that has one as well.
 *
 *     dialog FIFO LOG
 *
 * Out of the FIFO come "open", "free" (a dialog that does not block the window), "shut" (the dialog closes by itself), "gone"
 * (the window does, and the dialog stays) and "end". Ctrl and W and the button that fills the lower half of the dialog close
 * it, too. LOG gets a line for all that happens: "open", "shut", "gone" and what a field shows, "window TEXT|PREEDIT" or
 * "dialog TEXT|PREEDIT".
 */
#include <gtk/gtk.h>

#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static GtkWidget *window, *dialog;
static FILE *out;

static void
on_preedit(GtkEntry *field, const char *preedit, gpointer name)
{
	fprintf(out, "%s %s|%s\n", (const char *)name, gtk_entry_get_text(field), preedit);
}

static void
on_text(GtkEntry *field, gpointer name)
{
	on_preedit(field, "", name);
}

static GtkWidget *
add_field(GtkWidget *w, char *name)
{
	GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0), *field = gtk_entry_new();
	gtk_container_add(GTK_CONTAINER(w), box);
	gtk_box_pack_start(GTK_BOX(box), field, FALSE, FALSE, 0);
	g_signal_connect(field, "preedit-changed", G_CALLBACK(on_preedit), name);
	g_signal_connect(field, "changed", G_CALLBACK(on_text), name);
	gtk_widget_grab_focus(field);
	return box;
}

static void
shut(void)
{
	if (dialog) {
		gtk_widget_destroy(dialog);
		dialog = NULL;
		fprintf(out, "shut\n");
	}
}

static gboolean
on_key(GtkWidget *w, GdkEventKey *e, gpointer data)
{
	(void)w;
	(void)data;
	gboolean closes = (e->state & GDK_CONTROL_MASK) && e->keyval == GDK_KEY_w;
	if (closes) {
		shut();
	}
	return closes;
}

static void
open_dialog(gboolean blocks)
{
	dialog = gtk_window_new(GTK_WINDOW_TOPLEVEL);
	gtk_window_set_transient_for(GTK_WINDOW(dialog), GTK_WINDOW(window));
	gtk_window_set_modal(GTK_WINDOW(dialog), blocks);
	gtk_window_set_default_size(GTK_WINDOW(dialog), 500, 300);
	GtkWidget *box = add_field(dialog, "dialog"), *button = gtk_button_new_with_label("Close");
	gtk_box_pack_end(GTK_BOX(box), button, FALSE, FALSE, 0);
	gtk_widget_set_size_request(button, -1, 150);
	g_signal_connect(button, "clicked", G_CALLBACK(shut), NULL);
	g_signal_connect(dialog, "key-press-event", G_CALLBACK(on_key), NULL);
	gtk_widget_show_all(dialog);
	fprintf(out, "open\n");
}

static void
lose_window(void)
{
	gtk_window_set_transient_for(GTK_WINDOW(dialog), NULL);
	g_signal_handlers_disconnect_by_func(window, G_CALLBACK(gtk_main_quit), NULL);
	gtk_widget_destroy(window);
	fprintf(out, "gone\n");
}

static gboolean
on_word(GIOChannel *in, GIOCondition condition, gpointer data)
{
	(void)condition;
	(void)data;
	char word[16] = "";
	if (read(g_io_channel_unix_get_fd(in), word, sizeof(word) - 1) > 0) {
		if ((!strncmp(word, "open", 4) || !strncmp(word, "free", 4)) && !dialog) {
			open_dialog(word[0] == 'o');
		} else if (!strncmp(word, "shut", 4)) {
			shut();
		} else if (!strncmp(word, "gone", 4) && dialog) {
			lose_window();
		} else if (!strncmp(word, "end", 3)) {
			gtk_main_quit();
		}
	}
	return TRUE;
}

int
main(int argc, char **argv)
{
	gtk_init(&argc, &argv);
	int in = argc == 3 ? open(argv[1], O_RDWR | O_NONBLOCK) : -1; // so there is always a writer, and it never ends
	out = in >= 0 ? fopen(argv[2], "a") : NULL;
	if (!out) {
		perror("dialog FIFO LOG");
		return 1;
	}
	setvbuf(out, NULL, _IOLBF, 0);
	window = gtk_window_new(GTK_WINDOW_TOPLEVEL);
	gtk_window_set_default_size(GTK_WINDOW(window), 1000, 700);
	g_signal_connect(window, "destroy", G_CALLBACK(gtk_main_quit), NULL);
	add_field(window, "window");
	g_io_add_watch(g_io_channel_unix_new(in), G_IO_IN, on_word, NULL);
	gtk_widget_show_all(window);
	gtk_main();
	return 0;
}
