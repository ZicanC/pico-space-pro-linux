/* 假内核模块 A（只给 base/tests/linux-fixture-check.sh 用，不是能加载的模块）：一个可重定位的目标文件，
 * 带 .modinfo，引用模块 B 导出的符号和一个“内核”符号（在假的 System.map 里）。depmod 据此算出 A 依赖 B。 */
extern int psl_fixture_b_func(int);
extern int psl_fixture_vmlinux_sym(int);

static const char modinfo_license[] __attribute__((section(".modinfo"), used)) = "license=GPL";
static const char modinfo_desc[] __attribute__((section(".modinfo"), used)) = "description=PSL fixture module A";

int psl_fixture_a_init(int x)
{
	return psl_fixture_b_func(x) + psl_fixture_vmlinux_sym(x);
}
