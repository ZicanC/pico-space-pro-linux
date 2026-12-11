#!/usr/bin/env python3
"""Make modified copies of stock modules for the signature / module-ABI checks
(experiment 06-modsig.sh).  Runs inside the stage-B container.

    mksigtests.py OUTDIR        (OUTDIR must be below /stageb/out)

A signed module is: ELF | PKCS#7 | struct module_signature | magic string.  The
stock GKI modules carry TWO such layers one after the other; the kernel only
looks at the last one, so removing one layer still leaves a validly signed file.

Variants written to OUTDIR (derived from stock binaries: never distribute):
  from signed GKI modules (system_dlkm)
    sig1-<m>.ko          outer signature layer removed, inner one kept
    tampered-<m>.ko      both layers kept, one content byte changed
    unsigned-<m>.ko      all signature layers removed
    unsigned-oot-<m>.ko  unsigned, "intree=Y" modinfo entry disabled
    renamed-<m>.ko       unsigned, module name changed (last letter -> 'x')
    resigned-<m>.ko      unsigned, then signed with a throw-away key that the
                         kernel does not know (the private key is deleted)
  from unsigned vendor modules
    resigned-<m>.ko       signed with the throw-away key
    intree-<m>.ko         "intree=Y" modinfo entry added (replaces author=)
    vermagic-<m>.ko       kernel release in vermagic changed (6.12.58 -> 6.12.59)
    vermagicflags-<m>.ko  flag part of vermagic changed (SMP -> SMQ)
    crcbasic-<m>.ko       CRC of the first __versions entry changed
    crcext-<m>.ko         first __version_ext_crcs entry changed

It also prints, without any signer name or key id, how the stock modules are
signed (counts per directory, layers, hash algorithm, number of distinct keys).
"""
import os
import struct
import subprocess
import sys
import tempfile

GKI = "/fwfs/system_dlkm/lib/modules"
VENDOR = "/fwfs/vendor_dlkm/lib/modules"
VBOOT = "/fw/boot/vendor_boot/vendor_ramdisk00.d/lib/modules"
MAGIC = b"~Module signature appended~\n"


def pop_sig(data):
    """remove one signature layer -> (rest, pkcs7) or (data, None)"""
    if not data.endswith(MAGIC):
        return data, None
    info = data[-len(MAGIC) - 12:-len(MAGIC)]
    sig_len = struct.unpack(">I", info[8:12])[0]
    end = len(data) - len(MAGIC) - 12
    return data[:end - sig_len], data[end - sig_len:end]


def strip_all(data):
    """remove every signature layer -> (elf, [pkcs7 inner .. outer])"""
    sigs = []
    while True:
        data, sig = pop_sig(data)
        if sig is None:
            return data, sigs[::-1]
        sigs.append(sig)


def append_sig(content, pkcs7):
    # struct module_signature: algo, hash, id_type (2 = PKCS#7), signer_len, key_id_len, pad[3], be32 sig_len
    return content + pkcs7 + struct.pack(">BBBBB3xI", 0, 0, 2, 0, 0, len(pkcs7)) + MAGIC


def sections(elf):
    """name -> (offset, size) of an ELF64 little-endian relocatable"""
    shoff = struct.unpack_from("<Q", elf, 0x28)[0]
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", elf, 0x3A)
    hdrs = [struct.unpack_from("<IIQQQQIIQQ", elf, shoff + i * shentsize) for i in range(shnum)]
    stroff = hdrs[shstrndx][4]
    out = {}
    for h in hdrs:
        name = elf[stroff + h[0]:elf.index(b"\0", stroff + h[0])].decode()
        out[name] = (h[4], h[5])
    return out


def flip(data, offset, mask=0x01):
    b = bytearray(data)
    b[offset] ^= mask
    return bytes(b)


def patch(data, pos, new):
    return data[:pos] + new + data[pos + len(new):]


def modinfo_pos(elf, needle):
    off, size = sections(elf)[".modinfo"]
    return elf.index(needle, off, off + size)


def sign_unknown_key(content):
    """detached CMS signature (what scripts/sign-file produces) with a fresh key"""
    with tempfile.TemporaryDirectory() as d:
        key, cert, mod, sig = (os.path.join(d, n) for n in ("k.pem", "c.pem", "m.ko", "m.p7s"))
        subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=psl stage-B throw-away test key", "-keyout", key, "-out", cert],
                       check=True, capture_output=True)
        with open(mod, "wb") as f:
            f.write(content)
        subprocess.run(["openssl", "cms", "-sign", "-binary", "-noattr", "-nocerts", "-keyid", "-md", "sha256",
                        "-signer", cert, "-inkey", key, "-in", mod, "-outform", "DER", "-out", sig],
                       check=True, capture_output=True)
        with open(sig, "rb") as f:
            return f.read()     # the temporary directory, key included, is removed here


def read(path):
    with open(path, "rb") as f:
        return f.read()


def modinfo_field(path, field):
    return subprocess.run(["modinfo", "-F", field, path], capture_output=True, text=True).stdout.strip()


def survey():
    for label, d in (("system_dlkm", GKI), ("vendor_dlkm", VENDOR), ("vendor_boot ramdisk", VBOOT)):
        n = signed = 0
        hashes, keys, layers, same = set(), set(), set(), set()
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".ko"):
                continue
            n += 1
            p = os.path.join(d, fn)
            _, sigs = strip_all(read(p))
            if not sigs:
                continue
            signed += 1
            layers.add(len(sigs))
            same.add(len(set(sigs)) == 1)
            hashes.add(modinfo_field(p, "sig_hashalgo"))
            keys.add(modinfo_field(p, "sig_key"))
        print(f"survey: {label}: {n} modules, {signed} signed, {n - signed} unsigned; "
              f"signature layers per module={sorted(layers) or '-'}; layers byte-identical={sorted(same) or '-'}; "
              f"hash={','.join(sorted(hashes)) or '-'}; distinct signing keys (outer layer)={len(keys)}")


def main():
    out = sys.argv[1]
    if not os.path.realpath(out).startswith("/stageb/out/"):
        sys.exit("OUTDIR must be below /stageb/out (derived stock binaries)")
    os.makedirs(out, exist_ok=True)

    def write(name, data):
        with open(os.path.join(out, name), "wb") as f:
            f.write(data)
        print(f"wrote {name} ({len(data)} bytes)")

    survey()

    # ---- signed GKI modules
    full = read(f"{GKI}/rpmsg_ns.ko")
    elf, sigs = strip_all(full)
    write("sig1-rpmsg_ns.ko", pop_sig(full)[0])
    write("tampered-rpmsg_ns.ko", flip(full, modinfo_pos(elf, b"description=") + len(b"description=")))
    write("resigned-rpmsg_ns.ko", append_sig(elf, sign_unknown_key(elf)))

    for m in ("rpmsg_ns", "virtio_rpmsg_bus", "virtio_pci", "virtio_blk", "virtio_console", "9pnet"):
        elf, sigs = strip_all(read(f"{GKI}/{m}.ko"))
        assert sigs, m
        write(f"unsigned-{m}.ko", elf)
        if m in ("rpmsg_ns", "9pnet"):
            write(f"unsigned-oot-{m}.ko", patch(elf, modinfo_pos(elf, b"intree=Y"), b"xntree=Y"))
        if m in ("virtio_pci", "9pnet"):
            new = (m[:-1] + "x").encode()
            ren = patch(elf, modinfo_pos(elf, b"name=" + m.encode() + b"\0") + 5, new)
            pos = sections(elf)[".gnu.linkonce.this_module"][0] + 24    # struct module: state, list, name[]
            assert elf[pos:pos + len(m) + 1] == m.encode() + b"\0", m
            write(f"renamed-{m}.ko", patch(ren, pos, new))

    # ---- unsigned vendor modules
    elf = read(f"{VENDOR}/bd_event.ko")
    write("resigned-bd_event.ko", append_sig(elf, sign_unknown_key(elf)))

    elf = read(f"{VENDOR}/trace_console.ko")
    # "author=<text>" becomes "intree=Y" plus a left-over string that is no key=value pair
    write("intree-trace_console.ko", patch(elf, modinfo_pos(elf, b"author="), b"intree=Y\0"))

    elf = read(f"{VBOOT}/debug_symbol.ko")
    write("vermagic-debug_symbol.ko", patch(elf, modinfo_pos(elf, b"vermagic=6.12.58") + len(b"vermagic=6.12.5"), b"9"))

    elf = read(f"{VBOOT}/smem.ko")
    pos = elf.index(b" SMP preempt", modinfo_pos(elf, b"vermagic=")) + 3
    write("vermagicflags-smem.ko", patch(elf, pos, b"Q"))

    elf = read(f"{VENDOR}/pcie-pdc.ko")
    off, _ = sections(elf)["__versions"]
    print(f"crcbasic: first __versions entry of pcie-pdc.ko is '{elf[off + 8:elf.index(bytes(1), off + 8)].decode()}'")
    write("crcbasic-pcie-pdc.ko", flip(elf, off))

    elf = read(f"{VBOOT}/icc-clk.ko")
    secs = sections(elf)
    noff = secs["__version_ext_names"][0]
    print(f"crcext: first __version_ext_names entry of icc-clk.ko is '{elf[noff:elf.index(bytes(1), noff)].decode()}'")
    write("crcext-icc-clk.ko", flip(elf, secs["__version_ext_crcs"][0]))


if __name__ == "__main__":
    main()
