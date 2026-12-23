// SPDX-License-Identifier: BSL-1.0
/*
 * psl-pinyin - turns pinyin into Chinese words for the keyboard of the shell (desktop/docs/05-shell.md 9.10), with librime
 * and the words of its luna_pinyin dictionary.
 *
 * psl-shell writes requests to its standard input, one on a line, and gets one line of JSON for each of them. It ends when
 * the input does. Exit status: 3 if librime or its dictionary is not there, 1 if there is no place for temporary files.
 *
 * What librime makes out of its dictionary and our schema takes only milliseconds. It is made at every start, in a folder
 * that is gone before the first request, and so can neither be out of date nor damaged. Kept is only what librime learns
 * from the words that are chosen, in $XDG_DATA_HOME/psl-pinyin. What is typed goes nowhere else: no log, no message.
 *
 * Environment: PSL_PINYIN_DATA (default /usr/share/psl/pinyin), XDG_DATA_HOME, XDG_RUNTIME_DIR.
 */
#define _GNU_SOURCE
#include <leveldb/c.h>
#include <rime_api.h>

#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <limits.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include <xkbcommon/xkbcommon.h>

#define LONGEST 100    // letters of pinyin: every one more makes the next key slower
#define WORDS 9        // in an answer, if nothing else is asked for
#define MOST_WORDS 100 // that can be asked for

static void *library; // librime
static RimeApi *rime;
static RimeSessionId session;
static bool ascii; // all keys are for the shell
static struct window // the part of the list of words that the shell shows
{
	int from, count;
} window = {0, WORDS};

/*
 * Words
 */

// The characters beyond the basic plane that the font of the system has. The dictionary has 14000 others, which would come
// out as empty boxes.
static const char beyond[] =
    "𠂇𠂉𠃌𠅤𠘨𠙶𠳐𡎚𡐓𡗗𢦏𣗋𣲗𣲘𣸣𤇾𤈎𤣩𤧛𤨁𤩽𤫉𥔲𥕢𥖨𥫗𥻗𦈡𦒍𦙶𦝼𦭜𦰡𧢲𧺯𧾷𧿹𨐈𨙸𨚕𨟠𨭉𨱇𨱏𨱑𨱔𨸏𨺙𩙿𩠐𩽾𩾃𩾌𪟝𪣻𪤗𪨰𪨶𪩘𪾢𫄧"
    "𫄨𫄷𫄸𫇭𫌀𫍣𫍯𫍲𫍽𫐄𫐐𫐓𫑡𫓧𫓯𫓶𫓹𫔍𫔎𫔶𫖮𫖯𫖳𫗧𫗴𫘜𫘝𫘦𫘧𫘨𫘪𫘬𫚕𫚖𫚭𫛭𫞩𫟅𫟦𫟹𫟼𫠆𫠊𫠜𫢸𫫇𫭟𫭢𫭼𫮃𫰛𫵷𫶇𫷷𫸩𬀩𬀪𬂩𬃊𬇕𬇙𬇹𬉼"
    "𬊈𬊤𬌗𬍛𬍡𬍤𬒈𬒔𬒗𬕂𬘓𬘘𬘡𬘩𬘫𬘬𬘭𬘯𬙂𬙊𬙋𬜬𬜯𬞟𬟁𬟽𬣙𬣞𬣡𬣳𬤇𬤊𬤝𬨂𬨎𬩽𬪩𬬩𬬭𬬮𬬱𬬸𬬹𬬻𬬿𬭁𬭊𬭎𬭚𬭛𬭤𬭩𬭬𬭯𬭳𬭶𬭸𬭼𬮱𬮿𬯀𬯎𬱖"
    "𬱟𬳵𬳶𬳽𬳿𬴂𬴃𬴊𬶋𬶍𬶏𬶐𬶟𬶠𬶨𬶭𬶮𬷕𬸘𬸚𬸣𬸦𬸪𬹼𬺈𬺓";

static bool
showable(const char *word)
{
	for (const char *s = word; *s; s++) {
		if ((unsigned char)*s >= 0xf0) { // the first of four bytes
			char c[5] = {0};
			memcpy(c, s, strnlen(s, 4));
			if (!strstr(beyond, c)) {
				return false;
			}
		}
	}
	return true;
}

static bool
next_word(RimeCandidateListIterator *it)
{
	while (rime->candidate_list_next(it)) {
		if (showable(it->candidate.text)) {
			return true;
		}
	}
	return false;
}

// librime's number of the n-th word; -1: there are not so many
static int
index_of(int n)
{
	RimeCandidateListIterator it = {0};
	int index = -1;
	if (rime->candidate_list_begin(session, &it)) {
		while (n >= 0 && next_word(&it)) {
			n--;
		}
		if (n < 0) {
			index = it.index;
		}
		rime->candidate_list_end(&it);
	}
	return index;
}

/*
 * What is being typed
 */

static size_t
letters(void) // of the pinyin
{
	const char *input = rime->get_input(session);
	return input ? strlen(input) : 0;
}

// A key for librime's editor. The words are others after it, so the list begins again.
static void
edit(xkb_keysym_t sym)
{
	if (sym == XKB_KEY_Return) {
		rime->set_caret_pos(session, letters()); // librime would drop the letters behind the cursor
	}
	rime->process_key(session, (int)sym, 0);
	for (const char *input; (input = rime->get_input(session)) && input[0] == '\'';) { // it separates nothing any more
		rime->set_caret_pos(session, 0);
		rime->process_key(session, XKB_KEY_Delete, 0);
	}
	window.from = 0;
}

static bool
pick(int n)
{
	int index = index_of(n);
	if (index < 0) {
		return false;
	}
	window.from = 0;
	return rime->select_candidate(session, (size_t)index);
}

// All of it becomes text: the first word that is shown, then the most likely ones. Letters that make no word stay letters.
static void
settle(void)
{
	while (letters() && pick(window.from)) {
	}
	if (letters()) {
		edit(XKB_KEY_Return);
	}
}

static void
turn_page(int pages)
{
	int from = window.from + pages * window.count;
	if (from < 0) {
		window.from = 0;
	} else if (pages < 0 || index_of(from) >= 0) {
		window.from = from;
	}
}

/*
 * Keys
 */

static struct mark
{
	uint32_t key;
	const char *text, *second; // second: closes what the first one has opened
	bool open;
} marks[] = {
    {',', "，", NULL, false},  {'.', "。", NULL, false},   {'?', "？", NULL, false},   {'!', "！", NULL, false},
    {':', "：", NULL, false},  {';', "；", NULL, false},   {'(', "（", NULL, false},   {')', "）", NULL, false},
    {'"', "“", "”", false},    {'\'', "‘", "’", false},    {'\\', "、", NULL, false},  {'<', "《", NULL, false},
    {'>', "》", NULL, false},  {'[', "【", NULL, false},   {']', "】", NULL, false},   {'^', "……", NULL, false},
    {'_', "——", NULL, false}, {'$', "￥", NULL, false},   {'`', "·", NULL, false},
};
#define MARKS (sizeof(marks) / sizeof(marks[0]))
static struct mark *last_mark; // written by the last key
static bool after_digit;       // the last key was a digit for the shell

// While there is pinyin. False: the key means nothing to it.
static bool
press_in_pinyin(xkb_keysym_t sym, uint32_t c)
{
	switch (sym) {
	case XKB_KEY_space:
		if (!pick(window.from)) {
			edit(XKB_KEY_Return);
		}
		return true;
	case XKB_KEY_Return:
	case XKB_KEY_KP_Enter: edit(XKB_KEY_Return); return true;
	case XKB_KEY_Escape: rime->clear_composition(session); return true;
	case XKB_KEY_apostrophe: // goes between two syllables
	case XKB_KEY_BackSpace:
	case XKB_KEY_Delete:
	case XKB_KEY_Left:
	case XKB_KEY_Right:
	case XKB_KEY_Home:
	case XKB_KEY_End: edit(sym); return true;
	case XKB_KEY_Up:
	case XKB_KEY_Page_Up: turn_page(-1); return true;
	case XKB_KEY_Down:
	case XKB_KEY_Page_Down: turn_page(1); return true;
	}
	if (index_of(0) < 0) {
		return false; // no words to choose from
	}
	if (c == '-' || c == '=') {
		turn_page(c == '-' ? -1 : 1);
		return true;
	}
	if (c >= '0' && c <= '9') {
		int n = c == '0' ? 9 : (int)(c - '1');
		if (n < window.count) {
			pick(window.from + n);
		}
		return true;
	}
	return false;
}

// False: the key is for the shell. mark: what it writes after the words.
static bool
press(const char *name, bool shift, bool ctrl, const char **mark)
{
	xkb_keysym_t sym = xkb_keysym_from_name(name, XKB_KEYSYM_NO_FLAGS);
	uint32_t c = xkb_keysym_to_utf32(sym);
	if (sym >= XKB_KEY_Shift_L && sym <= XKB_KEY_Hyper_R) {
		return false; // only held for the key that comes next
	}
	struct mark *before = last_mark;
	bool number = after_digit;
	last_mark = NULL;
	after_digit = false;

	if (ctrl) {
		return false;
	}
	if (c >= 'a' && c <= 'z' && !shift) {
		if (letters() < LONGEST) {
			edit(sym);
		}
		return true;
	}
	if (letters()) {
		if (press_in_pinyin(sym, c)) {
			return true;
		}
		if (c <= ' ') {
			return false; // writes nothing
		}
		settle();
	}
	// Not a key for librime, but it has to know: BackSpace right after a word makes it forget the word again, later it does not
	edit(sym == XKB_KEY_BackSpace ? sym : XKB_KEY_VoidSymbol);
	if (before && sym == XKB_KEY_BackSpace) {
		before->open = !before->open;
	}
	for (struct mark *m = marks; m < marks + MARKS; m++) {
		if (m->key == c && !(number && (c == '.' || c == ':'))) { // 3.14, 12:30
			*mark = m->open ? m->second : m->text;
			m->open = m->second && !m->open;
			last_mark = m->second ? m : NULL;
			return true;
		}
	}
	after_digit = c >= '0' && c <= '9';
	return false;
}

/*
 * Requests and answers
 */

static void
print_text(const char *s) // in the quotes of a JSON string
{
	for (; s && *s; s++) {
		if ((unsigned char)*s < ' ') {
			printf("\\u%04x", (unsigned)*s);
			continue;
		}
		if (*s == '"' || *s == '\\') {
			putchar('\\');
		}
		putchar(*s);
	}
}

static void
answer(bool taken, const char *mark)
{
	RIME_STRUCT(RimeCommit, commit);
	RIME_STRUCT(RimeContext, context);
	RimeCandidateListIterator it = {0};
	bool more = false;
	rime->get_commit(session, &commit);
	rime->get_context(session, &context);
	printf("{\"taken\":%s,\"commit\":\"", taken ? "true" : "false");
	print_text(commit.text);
	print_text(mark);
	printf("\",\"input\":\"");
	print_text(rime->get_input(session));
	printf("\",\"preedit\":\"");
	print_text(context.composition.preedit);
	printf("\",\"cursor\":%d,\"words\":[", context.composition.cursor_pos);
	if (rime->candidate_list_begin(session, &it)) {
		for (int n = 0; !more && next_word(&it); n++) {
			more = n >= window.from + window.count;
			if (n >= window.from && !more) {
				printf(n > window.from ? ",\"" : "\"");
				print_text(it.candidate.text);
				printf("\"");
			}
		}
		rime->candidate_list_end(&it);
	}
	printf("],\"from\":%d,\"more\":%s}\n", window.from, more ? "true" : "false");
	fflush(stdout);
	rime->free_commit(&commit);
	rime->free_context(&context);
}

static bool
number(const char *word, int *n)
{
	size_t len = strspn(word, "0123456789");
	*n = atoi(word);
	return len < 10 && !word[len];
}

static void
request(char *line)
{
	char *word[5] = {"", "", "", "", ""}, *rest = NULL;
	int n = 0, a, b;
	for (char *w = strtok_r(line, " ", &rest); w && n < 5; w = strtok_r(NULL, " ", &rest)) {
		word[n++] = w;
	}
	bool taken = false, typing = letters() > 0;
	const char *mark = NULL;
	if (!strcmp(word[0], "words") && n == 3 && number(word[1], &a) && number(word[2], &b)) {
		window = (struct window){a, b < MOST_WORDS ? b : MOST_WORDS};
		taken = true;
	} else if (!strcmp(word[0], "key")) {
		bool shift = !strcmp(word[2], "shift") || !strcmp(word[3], "shift");
		bool ctrl = !strcmp(word[2], "ctrl") || !strcmp(word[3], "ctrl");
		taken = !ascii && n == 2 + shift + ctrl && press(word[1], shift, ctrl, &mark);
	} else if (!strcmp(word[0], "pick") && n == 2 && number(word[1], &a)) {
		taken = pick(a);
	} else if (!strcmp(word[0], "clear") && n == 1) {
		rime->clear_composition(session);
		press("VoidSymbol", false, false, &mark); // like any other key: what comes next is not right after a word or a digit
		window = (struct window){0, WORDS};
		for (struct mark *m = marks; m < marks + MARKS; m++) {
			m->open = false;
		}
		taken = true;
	} else if (!strcmp(word[0], "ascii") && n == 2 && number(word[1], &a) && a < 2) {
		if (letters()) {
			edit(XKB_KEY_Return);
		}
		press("VoidSymbol", false, false, &mark); // what comes next is not right after a word, a digit or a quote
		ascii = a;
		taken = true;
	}
	if (typing && !letters()) {
		window = (struct window){0, WORDS};
	}
	answer(taken, mark);
}

// Reads a line; one that is too long or has a zero in it is as good as an empty one. False: the end.
static bool
read_line(char *line, size_t size)
{
	size_t n = 0;
	bool good = true;
	int c;
	while ((c = getchar()) != EOF && c != '\n') {
		good = good && c && n + 1 < size;
		if (good) {
			line[n++] = (char)c;
		}
	}
	line[good ? n : 0] = 0;
	return c != EOF;
}

/*
 * Folders
 */

static int
remove_entry(const char *path, const struct stat *st, int type, struct FTW *ftw)
{
	(void)st;
	(void)type;
	(void)ftw;
	return remove(path);
}

static void
remove_folder(const char *path)
{
	nftw(path, remove_entry, 8, FTW_DEPTH | FTW_PHYS);
}

// Whether there is room for a file of this size in the folder; librime crashes when a file that it has mapped cannot grow.
static bool
has_room(int fd, off_t size)
{
	int room = openat(fd, "room", O_WRONLY | O_CREAT | O_CLOEXEC, 0600);
	bool ok = room >= 0 && posix_fallocate(room, 0, size) == 0;
	close(room);
	unlinkat(fd, "room", 0);
	return ok;
}

static bool
temporary_folder(char *path, size_t size)
{
	const char *in[] = {getenv("XDG_RUNTIME_DIR"), "/tmp"};
	for (int i = 0; i < 2; i++) {
		if (in[i] && snprintf(path, size, "%s/psl-pinyin.XXXXXX", in[i]) < (int)size && mkdtemp(path)) {
			int fd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
			bool ok = has_room(fd, 200000);
			close(fd);
			if (ok) {
				return true;
			}
			rmdir(path);
			errno = ENOSPC;
		}
	}
	return false;
}

/*
 * The folder for the words that are learned, for this process alone: librime would take a database that is in use for a
 * damaged one. The process before this one may still be ending. False: nothing can be kept there.
 */
static bool
user_folder(char *path, size_t size)
{
	const char *data = getenv("XDG_DATA_HOME"), *home = getenv("HOME");
	int n = data && data[0] == '/' ? snprintf(path, size, "%s/psl-pinyin/", data)
	                               : snprintf(path, size, "%s/.local/share/psl-pinyin/", home ? home : "");
	if (n >= (int)size) {
		return false;
	}
	for (char *p = path + 1; (p = strchr(p, '/')); p++) {
		*p = 0;
		mkdir(path, 0700);
		*p = '/';
	}
	int fd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC); // stays open: it is the lock
	for (int tries = 100; flock(fd, LOCK_EX | LOCK_NB) != 0; tries--) {
		if (fd < 0 || !tries) {
			return false;
		}
		usleep(10000);
	}
	fchmod(fd, 0700);
	bool ok = has_room(fd, 1000000); // a full disk must not look like a damaged database
	return ok;
}

/*
 * What has been learned is in a database of LevelDB. librime mends one that cannot be opened; but it never learns again
 * with one whose contents are damaged, and some damages make LevelDB end the program, at every start. So a child looks at
 * all of it before librime does.
 */

// Reads the whole database; mend: after saving what is good in it. The child cleans up by ending.
static bool
try_database(const char *path, bool mend)
{
#define LEVELDB(function) __typeof__(leveldb_##function) *function = dlsym(library, "leveldb_" #function)
	LEVELDB(options_create);
	LEVELDB(options_set_paranoid_checks);
	LEVELDB(repair_db);
	LEVELDB(open);
	LEVELDB(readoptions_create);
	LEVELDB(readoptions_set_verify_checksums);
	LEVELDB(create_iterator);
	LEVELDB(iter_seek);
	LEVELDB(iter_valid);
	LEVELDB(iter_next);
	LEVELDB(iter_get_error);
	char *error = NULL;
	leveldb_options_t *options = options_create();
	if (mend) {
		options_set_paranoid_checks(options, 1); // it would keep damaged words otherwise
		repair_db(options, path, &error);
	}
	leveldb_t *db = error ? NULL : open(options, path, &error);
	if (!db) {
		return false;
	}
	leveldb_readoptions_t *reading = readoptions_create();
	readoptions_set_verify_checksums(reading, 1);
	leveldb_iterator_t *it = create_iterator(db, reading);
	for (iter_seek(it, "", 0); iter_valid(it); iter_next(it)) {
	}
	iter_get_error(it, &error);
	return !error;
}

static bool
database_is_good(const char *path, bool mend)
{
	int status = 0;
	pid_t child = fork();
	if (child == 0) {
		alarm(5);
		dup2(open("/dev/null", O_WRONLY), STDERR_FILENO); // LevelDB writes there why it ends the program
		_exit(try_database(path, mend) ? 0 : 1);
	}
	return waitpid(child, &status, 0) != child || status == 0; // without a child nothing is known
}

static void
check_database(const char *user)
{
	char path[PATH_MAX + 64], aside[PATH_MAX + 64];
	struct stat st;
	snprintf(path, sizeof(path), "%s/luna_pinyin.userdb", user);
	snprintf(aside, sizeof(aside), "%s/luna_pinyin.userdb.old", user);
	if (lstat(path, &st) != 0 || !dlsym(library, "leveldb_open")) {
		return; // nothing learned yet; or a librime that has LevelDB built in
	}
	if (!database_is_good(path, false) && !database_is_good(path, true)) {
		fprintf(stderr, "psl-pinyin: what has been learned is damaged beyond repair, it begins anew\n");
		remove_folder(aside);
		rename(path, aside);
	}
}

/*
 * librime
 */

// By hand, because it may not be installed: a program that is linked to it would not even get to say so.
static bool
load_rime(void)
{
	library = dlopen("librime.so.1", RTLD_NOW);
	RimeApi *(*get_api)(void) = library ? dlsym(library, "rime_get_api") : NULL;
	rime = get_api ? get_api() : NULL;
	return rime != NULL;
}

// False: there are no words
static bool
start_rime(const char *user, const char *temporary)
{
	const char *data = getenv("PSL_PINYIN_DATA"), *modules[] = {"default", "levers", NULL};
	char path[PATH_MAX + 64];
	RIME_STRUCT(RimeTraits, traits);
	traits.shared_data_dir = data && data[0] ? data : "/usr/share/psl/pinyin";
	traits.prebuilt_data_dir = "/usr/share/rime-data/build";
	traits.user_data_dir = user;
	traits.staging_dir = temporary;
	traits.modules = modules;
	traits.app_name = "rime.psl-pinyin";
	traits.min_log_level = RIME_LOG_FATAL; // no log: what is typed would be in it
	rime->setup(&traits);
	rime->initialize(&traits);
	snprintf(path, sizeof(path), "%s/psl_pinyin.schema.yaml", traits.shared_data_dir);
	rime->deploy_schema(path);
	session = rime->create_session();
	rime->select_schema(session, "psl_pinyin");
	for (int i = 0; i < 2; i++) { // the database writes a log of its own into its folder
		snprintf(path, sizeof(path), "%s/luna_pinyin.userdb/LOG%s", user, i ? ".old" : "");
		unlink(path);
	}
	edit('a'); // this also loads what the first key would have to wait for
	bool words = index_of(0) >= 0;
	rime->clear_composition(session);
	return words;
}

int
main(void)
{
	char temporary[PATH_MAX], user[PATH_MAX], line[256];
	signal(SIGPIPE, SIG_IGN);
	signal(SIGCHLD, SIG_DFL); // the parent may have ignored it, and then nothing would be heard of the child
	prctl(PR_SET_DUMPABLE, 0); // what is typed would be in a core file
	umask(077);
	if (!load_rime()) {
		fprintf(stderr, "psl-pinyin: librime is not installed\n");
		return 3;
	}
	if (!temporary_folder(temporary, sizeof(temporary))) {
		fprintf(stderr, "psl-pinyin: no place for temporary files: %s\n", strerror(errno));
		return 1;
	}
	bool kept = user_folder(user, sizeof(user)), ok = false;
	if (kept) {
		check_database(user);
		ok = start_rime(user, temporary);
	}
	if (!ok) { // then without the user's folder
		if (kept) {
			rime->finalize();
		}
		kept = false;
		ok = start_rime(temporary, temporary);
	}
	if (kept || !ok) {
		remove_folder(temporary);
	}
	if (!ok) {
		fprintf(stderr, "psl-pinyin: librime has no words, is rime-luna-pinyin installed?\n");
	} else {
		if (!kept) {
			fprintf(stderr, "psl-pinyin: the folder for new words cannot be used, they will not be kept\n");
		}
		printf("{\"ready\":true}\n");
		fflush(stdout);
		while (!ferror(stdout) && read_line(line, sizeof(line))) {
			request(line);
		}
	}
	rime->finalize(); // writes what it has learned last
	if (!kept) {
		remove_folder(temporary);
	}
	return ok ? 0 : 3;
}
