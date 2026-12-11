/* crt_bionic.c - minimal replacement for bionic's crtbegin_dynamic.o (no NDK needed). */
typedef struct {
    void (**preinit_array)(void);
    void (**init_array)(void);
    void (**fini_array)(void);
} structors_array_t;

extern void __libc_init(void *raw_args, void (*onexit)(void),
                        int (*slingshot)(int, char **, char **), structors_array_t const *const s);
extern int main(int, char **, char **);

/* bionic's call_array() skips the leading -1 and stops at NULL */
static void (*preinit[])(void) = { (void (*)(void))-1, 0 };
static void (*init[])(void) = { (void (*)(void))-1, 0 };
static void (*fini[])(void) = { (void (*)(void))-1, 0 };

__attribute__((used)) void _start_main(void *raw)
{
    static const structors_array_t a = { preinit, init, fini };
    __libc_init(raw, 0, main, &a);
}

__attribute__((naked)) void _start(void)
{
    __asm__("mov x0, sp\n\tb _start_main");
}
