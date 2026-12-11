#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""kCFI type id calculator (clang -fsanitize=kcfi).

clang computes the 32-bit kCFI type id of a function type as the low 32 bits of
xxHash64(seed 0) over the Itanium mangled canonical type name ("_ZTS" + type).  With
-fsanitize-cfi-icall-experimental-normalize-integers (CONFIG_CFI_ICALL_NORMALIZE_INTEGERS=y)
builtin integer types are mangled as vendor types (int -> u3i32, unsigned long -> u3u64, ...)
and ".normalized" is appended.

  kcfi_hash.py MANGLED...        print the type id of each mangled name
  kcfi_hash.py --selftest        check the implementation against the reference xxHash64 vectors
"""
import sys

M = (1 << 64) - 1
P1, P2, P3, P4, P5 = (11400714785074694791, 14029467366897019727, 1609587929392839161,
                      9650029242287828579, 2870177450012600261)


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & M


def _round(acc, inp):
    acc = (acc + inp * P2) & M
    return (_rotl(acc, 31) * P1) & M


def _merge(acc, val):
    acc ^= _round(0, val)
    return (acc * P1 + P4) & M


def xxh64(data, seed=0):
    n = len(data)
    i = 0
    u64 = lambda o: int.from_bytes(data[o:o + 8], "little")
    if n >= 32:
        v1, v2, v3, v4 = (seed + P1 + P2) & M, (seed + P2) & M, seed, (seed - P1) & M
        while i + 32 <= n:
            v1 = _round(v1, u64(i))
            v2 = _round(v2, u64(i + 8))
            v3 = _round(v3, u64(i + 16))
            v4 = _round(v4, u64(i + 24))
            i += 32
        h = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & M
        for v in (v1, v2, v3, v4):
            h = _merge(h, v)
    else:
        h = (seed + P5) & M
    h = (h + n) & M
    while i + 8 <= n:
        h ^= _round(0, u64(i))
        h = (_rotl(h, 27) * P1 + P4) & M
        i += 8
    if i + 4 <= n:
        h ^= (int.from_bytes(data[i:i + 4], "little") * P1) & M
        h = (_rotl(h, 23) * P2 + P3) & M
        i += 4
    while i < n:
        h ^= (data[i] * P5) & M
        h = (_rotl(h, 11) * P1) & M
        i += 1
    h ^= h >> 33
    h = (h * P2) & M
    h ^= h >> 29
    h = (h * P3) & M
    h ^= h >> 32
    return h


def kcfi_id(mangled):
    return xxh64(mangled.encode()) & 0xffffffff


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        # reference vectors of xxHash64 (seed 0)
        assert xxh64(b"") == 0xEF46DB3751D8E999, hex(xxh64(b""))
        assert xxh64(b"a") == 0xD24EC4F1A98C6E5B, hex(xxh64(b"a"))
        assert xxh64(b"abc") == 0x44BC2CF5AD770999, hex(xxh64(b"abc"))
        print("xxh64 selftest OK")
        sys.exit(0)
    for m in sys.argv[1:]:
        print("0x%08x  %s" % (kcfi_id(m), m))
