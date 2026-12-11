#!/usr/bin/env bash
# Compare the .config of a built stage B kernel variant with the stock GKI IKCONFIG.
#
#   kernel/compare-stock.sh [base|debug]     -> logs/kernel-build-stockdiff-<variant>.log
#
# Part 1: every symbol asserted in stageb.fragment / config.expect (and debug.fragment for the
#         debug variant) whose final value differs from stock. Each of them must be a
#         deliberate difference documented in docs/p2-kernel-build.md.
# Part 2: all differences within the subsystems the co-processor drivers touch (symbol prefix
#         list below), asserted or not.
# Part 3: stock symbols of those subsystems that do not exist in mainline 6.12.58 at all
#         (ACK/vendor additions).
source "$(dirname "$0")/../env.sh"
VARIANT=${1:-base}
case "$VARIANT" in base|debug) ;; *) die "usage: $0 [base|debug]" ;; esac
STOCK=${STOCK_CONFIG:-$PSL_WORK/stageA/kernel-test/stock-gki-6.12.58-android16.config}
CFG=$OUT_DIR/kernel/$VARIANT/config
KC=$OUT_DIR/kernel/$VARIANT/Kconfig.stageb
[ -f "$STOCK" ] || die "stock config not found: $STOCK"
[ -f "$CFG" ] || die "variant $VARIANT is not built: $CFG"
LOG=${STOCKDIFF_LOG:-$LOG_DIR/kernel-build-stockdiff-$VARIANT.log}
frags=("$STAGEB_DIR/kernel/stageb.fragment" "$STAGEB_DIR/kernel/config.expect")
[ "$VARIANT" = base ] || frags+=("$STAGEB_DIR/kernel/debug.fragment")

python3 - "$STOCK" "$CFG" "$VARIANT" "${frags[@]}" > "$LOG" <<'EOF'
import re, sys
stock_p, cfg_p, variant, *frags = sys.argv[1:]

def load(p):
    d = {}
    for line in open(p):
        m = re.match(r'^(CONFIG_\w+)=(.*)$', line)
        if m:
            d[m[1]] = m[2]
            continue
        m = re.match(r'^# (CONFIG_\w+) is not set$', line)
        if m:
            d[m[1]] = 'n'
    return d

stock, ours = load(stock_p), load(cfg_p)
asserted = []
for f in frags:
    for line in open(f):
        m = re.match(r'^(CONFIG_\w+)=', line) or re.match(r'^# (CONFIG_\w+) is not set$', line)
        if m and m[1] not in asserted:
            asserted.append(m[1])

def val(d, s, missing):
    return d.get(s, missing)

print(f"# stage B kernel ({variant}) vs stock GKI IKCONFIG")
print(f"# stock: {stock_p}")
print(f"# ours:  {cfg_p}")
print(f"# 'absent' = the symbol is not in that .config at all (not visible / does not exist)")
print()
print(f"## 1. asserted symbols that differ from stock ({len(asserted)} asserted)")
n = 0
for s in asserted:
    a, b = val(stock, s, 'absent'), val(ours, s, 'absent')
    if a in ('n', 'absent') and b in ('n', 'absent'):
        continue
    if a != b:
        n += 1
        print(f"{s:48} stock={a:12} ours={b}")
print(f"-> {n} differences")
print()

prefixes = ('RPMSG', 'REMOTEPROC', 'MAILBOX', 'VIRTIO', 'PCI', 'PCIE', 'HOTPLUG_PCI', 'GENERIC_MSI',
            'ARM_GIC', 'IRQ_', 'GENERIC_IRQ', 'IOMMU', 'ARM_SMMU', 'DMA', 'SWIOTLB', 'CMA', 'UIO',
            'CFI', 'SHADOW_CALL', 'DYNAMIC_SCS', 'UNWIND_PATCH', 'ARM64_PTR_AUTH', 'ARM64_BTI', 'MODULE',
            'MODVERSIONS', 'TRIM_UNUSED', 'KASAN', 'KFENCE', 'UBSAN', 'PANIC', 'DEBUG_FS', 'DYNAMIC_DEBUG',
            'KALLSYMS', 'SERIAL_AMBA', 'DEVMEM', 'STRICT_DEVMEM', 'DEVTMPFS', 'FW_LOADER', 'PM_', 'SUSPEND',
            'OF_', 'REGMAP', 'GPIOLIB', 'PINCTRL', 'INTERCONNECT', 'TRACE_MMIO', 'PREEMPT', 'HZ', 'ARM64_VA',
            'ARM64_4K', 'ARM64_PA_BITS', 'NR_CPUS', 'RCU_', 'INIT_STACK', 'INIT_ON_', 'LIST_HARDENED',
            'BUG_ON_DATA', 'AUXILIARY', 'STACKPROTECTOR', 'FORTIFY', 'HARDENED_USERCOPY', 'VMAP_STACK', 'DEBUG_')
def relevant(s):
    return s[len('CONFIG_'):].startswith(prefixes)

syms = sorted({s for s in list(stock) + list(ours) if relevant(s)})
print("## 2. all differences in the driver-relevant subsystems (prefix list in compare-stock.sh)")
print("##    '*' = asserted by a stage B fragment / config.expect")
n = 0
for s in syms:
    a, b = val(stock, s, 'absent'), val(ours, s, 'absent')
    if a in ('n', 'absent') and b in ('n', 'absent'):
        continue
    if a != b:
        n += 1
        mark = '*' if s in asserted else ' '
        print(f"{mark} {s:46} stock={a:12} ours={b}")
print(f"-> {n} differences")
EOF
log "wrote $LOG ($(grep -E '^-> ' "$LOG" | tr '\n' ' '))"
