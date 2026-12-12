#include <stdio.h>
#include <psl-fixture.h>

int psl_fixture_answer(void);

int main(void)
{
    printf("%s %d\n", PSL_FIXTURE_GREETING, psl_fixture_answer());
    return 0;
}
