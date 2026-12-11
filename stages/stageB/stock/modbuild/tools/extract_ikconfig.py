#!/usr/bin/env python3
# Extract the embedded kernel configuration (CONFIG_IKCONFIG) from an uncompressed kernel Image.
# The gzip stream sits between the markers "IKCFG_ST" and "IKCFG_ED".
# Usage: extract_ikconfig.py IMAGE > config
import sys
import zlib

d = open(sys.argv[1], "rb").read()
s = d.find(b"IKCFG_ST")
e = d.find(b"IKCFG_ED", s)
if s < 0 or e < 0:
    sys.exit("extract_ikconfig: markers not found (kernel built without CONFIG_IKCONFIG?)")
sys.stdout.buffer.write(zlib.decompress(d[s + 8:e], 16 + zlib.MAX_WBITS))
