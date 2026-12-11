# pico-copro - LiteRPC / LiteQueue compatibility library (local research code)
CC      ?= cc
AR      ?= ar
CFLAGS  ?= -O2 -g
override CFLAGS += -std=c11 -Wall -Wextra -Wshadow -Wno-unused-parameter -fPIC -Iinclude -D_GNU_SOURCE
override LDLIBS += -lpthread

SRC  = src/common.c src/literpc.c src/litequeue.c src/tracking.c src/services.c src/sensor.c src/timesync.c
OBJ  = $(SRC:.c=.o)

all: libpicocopro.a copro-cli

libpicocopro.a: $(OBJ)
	$(AR) rcs $@ $^

libpicocopro.so: $(OBJ)
	$(CC) -shared -o $@ $^ $(LDLIBS)

copro-cli: tools/copro-cli.o libpicocopro.a
	$(CC) -o $@ $^ $(LDLIBS)

test_host: tests/test_host.o libpicocopro.a
	$(CC) -o $@ $^ $(LDLIBS) -lm

check: test_host
	./test_host

%.o: %.c include/*.h src/internal.h
	$(CC) $(CFLAGS) -c -o $@ $<

clean:
	rm -f $(OBJ) tools/*.o tests/*.o libpicocopro.a libpicocopro.so copro-cli test_host

.PHONY: all check clean
