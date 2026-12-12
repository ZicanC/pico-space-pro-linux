/* 假内核模块 B（只给 base/tests/linux-fixture-check.sh 用，不是能加载的模块）：导出 psl_fixture_b_func
 * （depmod 从 __ksymtab_strings 节读导出符号的名字）。 */
static const char modinfo_license[] __attribute__((section(".modinfo"), used)) = "license=GPL";
static const char modinfo_desc[] __attribute__((section(".modinfo"), used)) = "description=PSL fixture module B";
static const char kstrtab_b_func[] __attribute__((section("__ksymtab_strings"), used)) = "psl_fixture_b_func";

int psl_fixture_b_func(int x)
{
	return x + 1;
}
