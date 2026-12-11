#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Experiment 06: what the stock kernel does with
#   - signed GKI modules (original / one byte changed / signature removed /
#     signed with a key it does not know),
#   - unsigned vendor modules (as shipped / wrong vermagic / wrong CRC),
# i.e. CONFIG_MODULE_SIG=y without SIG_FORCE, CONFIG_MODULE_SIG_PROTECT=y,
# CONFIG_MODVERSIONS=y in practice.
#
# Log: logs/p0-stock-boot-06-modsig.log (the signing survey is appended)
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

survey="$O/sigtest.survey.txt"
drun -- python3 /stageb/stock/boot/mksigtests.py /stageb/out/stock-boot/sigtest | tee "$survey"
run_exp 06-modsig "$B/lists/modsig.list" "$B/payloads/modsig" ""
log="$LOG_DIR/p0-stock-boot-06-modsig.log"
{ echo "-----BEGIN HOST SURVEY (mksigtests.py)-----"; cat "$survey"; echo "-----END HOST SURVEY-----"; } >> "$log"
"$I/psl-section.sh" "$log" PAYLOAD
