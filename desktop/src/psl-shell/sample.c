// SPDX-License-Identifier: BSL-1.0
// sample.c - made-up applications, windows and state for pictures of the panels (psl-shell --shots).
#define _GNU_SOURCE
#include "shell.h"

#include <stdio.h>
#include <string.h>

static void
app(const char *id, const char *en, const char *zh)
{
	struct app *a = &apps[napps++];
	memset(a, 0, sizeof(*a));
	copy_str(a->id, sizeof(a->id), id);
	copy_str(a->name, sizeof(a->name), T(en, zh));
	copy_str(a->app_id, sizeof(a->app_id), id);
	copy_str(a->exec, sizeof(a->exec), "true");
	a->w = 1280;
	a->h = 800;
}

static void
win(int i, const char *id, const char *app_id, const char *title, bool min, bool focus)
{
	struct win *w = &wins[i];
	memset(w, 0, sizeof(*w));
	w->used = true;
	copy_str(w->id, sizeof(w->id), id);
	copy_str(w->app, sizeof(w->app), app_id);
	copy_str(w->title, sizeof(w->title), title);
	snprintf(w->output, sizeof(w->output), "HEADLESS-%d", i + 1);
	w->w = 1280;
	w->h = 800;
	w->visible = !min;
	w->min = min;
	w->focus = focus;
	w->space = space_now;
	w->order = (unsigned long)i + 1;
}

void
sample_group(int n)
{
	static const int seats[GROUP] = {0, 1, -1};
	for (int i = 0; i < GROUP; i++) {
		copy_str(wins[i].host, sizeof(wins[i].host), i < n ? wins[0].id : "");
		wins[i].seat = i < n ? seats[i] : 0;
	}
	wins[2].min = n < GROUP; // nobody minimises one of a group alone
	wins[2].visible = !wins[2].min;
}

static void
space(const char *kind, const char *name, const char *environment, double immersion)
{
	struct space *s = &spaces[nspaces++];
	*s = (struct space){.id = nspaces, .immersion = immersion};
	copy_str(s->kind, sizeof(s->kind), kind);
	copy_str(s->name, sizeof(s->name), name);
	copy_str(s->environment, sizeof(s->environment), environment);
	copy_str(s->last, sizeof(s->last), !strcmp(environment, "none") ? "lake" : environment);
	copy_str(s->dock, sizeof(s->dock), settings.dock);
}

void
sample_fill(void)
{
	settings = (struct settings){.pointing = "eyes", .pinch = "standard", .window_size = "large", .immersion = 0.5,
	                             .language = "auto", .dock = "browser,files,terminal,text", .environment = "none", .lock_after = 5};
	nspaces = 0;
	space_now = 1;
	space("default", "", "none", 0.5);
	space("viewing", "", "studio", 1);
	space("meditation", "", "lake", 1);
	space("productivity", "", "clouds", 0.5);
	napps = 0;
	app("browser", "Browser", "浏览器");
	app("files", "Files", "文件");
	app("terminal", "Terminal", "终端");
	app("text", "Text Editor", "文本编辑器");
	app("photos", "Photos", "照片");
	app("music", "Music", "音乐");
	app("video", "Video Player", "视频播放器");
	app("calendar", "Calendar", "日历");
	app("calc", "Calculator", "计算器");
	app("mail", "Mail", "邮件");
	app("maps", "Maps", "地图");
	app("top", "System Monitor", "系统监视器");
	app("draw", "Drawing", "画图");
	app("notes", "Notes", "便签");
	app("clock", "Clock", "时钟");
	app("weather", "Weather", "天气");
	app("long", "An application with a rather long name", "名字特别特别长的一个应用程序");
	app("disk", "Disks", "磁盘");
	memset(wins, 0, sizeof(wins));
	win(0, "browser", "browser", "What’s New in PICO Space Linux", false, true);
	win(1, "terminal", "terminal", "psl@pico: ~", false, false);
	win(2, "calc", "calc", "Calculator", true, false);
	win(3, "music", "music", "Kind of Blue", false, false);
	wins[3].space = 2;
	wins[3].visible = false;
	status = (struct status){.has_battery = true, .battery = 76, .has_wifi = true, .wifi_on = true, .wifi_bars = 3,
	                         .has_network = true, .has_volume = true, .volume = 0.4};
	copy_str(status.wifi_name, sizeof(status.wifi_name), "Home");
	status.now = (struct tm){.tm_year = 126, .tm_mon = 11, .tm_mday = 21, .tm_hour = 10, .tm_min = 24, .tm_wday = 1};
}
