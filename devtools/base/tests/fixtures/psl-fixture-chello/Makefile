psl-fixture-chello: chello.o util.o
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ chello.o util.o

%.o: %.c
	$(CC) $(CPPFLAGS) $(CFLAGS) -c -o $@ $<
