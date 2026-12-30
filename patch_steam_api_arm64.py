#!/usr/bin/env python3
"""Fix ARM64 libsteam_api.so for tModLoader + Steamworks.NET 2025.162.4.

Two problems with the ARM64 libsteam_api.so used on Linux ARM64:

1. tModLoader's Steamworks.NET 2025.162.4 calls
   SteamAPI_ISteamClient_GetISteamGameSearch and SteamAPI_ISteamClient_GetISteamMusicRemote
   during CSteamAPIContext.Init(), but this libsteam_api.so (SDK 164+) no longer exports
   those two C symbols -> EntryPointNotFoundException at startup.

2. Its ISteamClient stub table assumes a newer SteamClient vtable layout than the
   installed steamclient.so's SteamClient021, so many GetISteam*() wrappers return NULL
   (or log "Missing interface adapter") -> "Please ensure Steam is logged in and running".

All GetISteam*() wrappers (except GetISteamUtils, whose C signature has no HSteamUser)
share the exact ABI of SteamAPI_ISteamClient_GetISteamGenericInterface:

    void *SteamAPI_ISteamClient_GetISteamGenericInterface(
        ISteamClient *self, HSteamUser, HSteamPipe, const char *pchVersion);

and GetISteamGenericInterface resolves every interface version correctly. So we add the
two missing exports and retarget all other GetISteam* exports to that one function by
rebuilding .dynsym/.dynstr/.gnu.hash/.gnu.version and fixing relocation symbol indices.
No code, compiler or root access is needed: a new read-only PT_LOAD segment (with
vaddr == file offset) carries the rebuilt tables and an expanded program header table,
while the dynamic tags and section headers are updated in place.

Usage: patch_steam_api_arm64.py <input.so> <output.so>
"""

import struct
import sys

MISSING = (
    "SteamAPI_ISteamClient_GetISteamGameSearch",
    "SteamAPI_ISteamClient_GetISteamMusicRemote",
)
TARGET = "SteamAPI_ISteamClient_GetISteamGenericInterface"
PREFIX = "SteamAPI_ISteamClient_GetISteam"
KEEP_ORIGINAL = frozenset((TARGET, "SteamAPI_ISteamClient_GetISteamUtils"))
RETARGETED = []

DT_NULL = 0
DT_STRTAB = 5
DT_SYMTAB = 6
DT_STRSZ = 10
DT_GNU_HASH = 0x6FFFFEF5
DT_VERSYM = 0x6FFFFFF0
PT_LOAD = 1

SHT_GNU_HASH = 0x6FFFFFF6
SHT_GNU_VERSYM = 0x6FFFFFFF


def gnu_hash(name: bytes) -> int:
    h = 5381
    for c in name:
        h = (h * 33 + c) & 0xFFFFFFFF
    return h


def align(n: int, a: int) -> int:
    return (n + a - 1) // a * a


def patch(src: bytes) -> bytes:
    assert src[:5] == b"\x7fELF\x02", "expected 64-bit ELF"
    assert src[4] == 2 and struct.unpack_from("<H", src, 0x12)[0] == 183, "expected AArch64"

    e_phoff, = struct.unpack_from("<Q", src, 0x20)
    e_shoff, = struct.unpack_from("<Q", src, 0x28)
    e_phentsize, e_phnum = struct.unpack_from("<HH", src, 0x36)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", src, 0x3A)

    phdrs = [list(struct.unpack_from("<IIQQQQQQ", src, e_phoff + i * e_phentsize))
             for i in range(e_phnum)]
    shdrs = [list(struct.unpack_from("<IIQQQQIIQQ", src, e_shoff + i * e_shentsize))
             for i in range(e_shnum)]
    shstr = shdrs[e_shstrndx]

    def sec_name(off: int) -> str:
        end = src.find(b"\0", shstr[4] + off)
        return src[shstr[4] + off:end].decode()

    by_name = {sec_name(s[0]): i for i, s in enumerate(shdrs)}
    gh_i, sym_i, str_i, ver_i = (by_name[x] for x in
                                 (".gnu.hash", ".dynsym", ".dynstr", ".gnu.version"))
    gh, sym, stbl, ver = (shdrs[i] for i in (gh_i, sym_i, str_i, ver_i))

    dyn_i = by_name[".dynamic"]
    dyn = shdrs[dyn_i]
    dt = {}
    for off in range(dyn[4], dyn[4] + dyn[5], 16):
        tag, val = struct.unpack_from("<qQ", src, off)
        if tag == DT_NULL:
            break
        dt[tag] = val
    assert dt[DT_GNU_HASH] == gh[3] and dt[DT_SYMTAB] == sym[3] and dt[DT_STRTAB] == stbl[3]

    nbuckets, symoffset, bloom_size, bloom_shift = struct.unpack_from("<IIII", src, gh[4])
    bloom_off = 16
    buckets_off = bloom_off + bloom_size * 8
    chain_off = buckets_off + nbuckets * 4
    old_buckets = struct.unpack_from(f"<{nbuckets}I", src, gh[4] + buckets_off)
    n_old = sym[5] // 24
    n_chain = (gh[5] - chain_off) // 4
    assert n_chain == n_old - symoffset

    dynstr = src[stbl[4]:stbl[4] + stbl[5]]

    def sname(off: int) -> str:
        end = dynstr.find(b"\0", off)
        return dynstr[off:end].decode()

    def read_sym(i: int):
        fields = struct.unpack_from("<IBBHQQ", src, sym[4] + i * 24)
        return (fields[0], fields[1], fields[2], fields[3], fields[4], fields[5], sname(fields[0]))

    old_syms = [read_sym(i) for i in range(n_old)]
    old_ver = struct.unpack_from(f"<{ver[5] // 2}H", src, ver[4])
    assert len(old_ver) == n_old

    target_idx = next(i for i, s in enumerate(old_syms) if s[6] == TARGET)
    for name in MISSING:
        assert all(s[6] != name for s in old_syms), f"{name} already present"
    target = old_syms[target_idx]

    # Retarget every GetISteam* wrapper with the generic-interface ABI to the
    # working generic-interface implementation.
    RETARGETED.clear()
    for i in range(symoffset, n_old):
        s = old_syms[i]
        if s[6].startswith(PREFIX) and s[6] not in KEEP_ORIGINAL:
            old_syms[i] = s[:4] + (target[4], target[5]) + (s[6],)
            RETARGETED.append(s[6])
    assert target[4], "generic-interface symbol has no address"

    # Append the two missing names to .dynstr.
    new_dynstr = dynstr
    name_off = {}
    for name in MISSING:
        name_off[name] = len(new_dynstr)
        new_dynstr += name.encode() + b"\0"

    # New exported symbols alias the generic-interface function (identical ABI).
    extra = [(name_off[name], target[1], target[2], target[3], target[4], target[5], name)
             for name in MISSING]

    # Keep undefined imports (0..symoffset-1) at their original indices so all
    # existing relocations referring to them stay untouched; reorder exports by
    # (bucket, hash) as required by .gnu.hash.
    exports = list(enumerate(old_syms[symoffset:], start=symoffset)) + [
        (n_old + k, s) for k, s in enumerate(extra)
    ]
    exports.sort(key=lambda pair: (gnu_hash(pair[1][6].encode()) % nbuckets,
                                   gnu_hash(pair[1][6].encode())))

    new_syms = old_syms[:symoffset]
    new_ver = list(old_ver[:symoffset])
    old_to_new = {}
    for old_i, s in exports:
        old_to_new[old_i] = len(new_syms)
        new_syms.append(s)
        new_ver.append(1 if old_i >= n_old else old_ver[old_i])
    assert len(new_syms) == n_old + len(MISSING)

    # Rebuild .gnu.hash (bloom filter + buckets + chain).
    bloom = [0] * bloom_size
    buckets = [0] * nbuckets
    chain = []
    for new_i, s in enumerate(new_syms[symoffset:], start=symoffset):
        h = gnu_hash(s[6].encode())
        b = h % nbuckets
        # glibc checks both bit positions in the single word selected by h / 64.
        bloom[(h // 64) % bloom_size] |= (1 << (h % 64)) | (
            1 << ((h >> bloom_shift) % 64))
        if buckets[b] == 0:
            buckets[b] = new_i
        chain.append(h & ~1)
    # Mark the last symbol of every bucket chain with bit 0 set.
    for i in range(len(chain) - 1):
        b = gnu_hash(new_syms[symoffset + i][6].encode()) % nbuckets
        b_next = gnu_hash(new_syms[symoffset + i + 1][6].encode()) % nbuckets
        if b != b_next:
            chain[i] |= 1
    if chain:
        chain[-1] |= 1

    new_gh = struct.pack("<IIII", nbuckets, symoffset, bloom_size, bloom_shift)
    new_gh += struct.pack(f"<{bloom_size}Q", *bloom)
    new_gh += struct.pack(f"<{nbuckets}I", *buckets)
    new_gh += struct.pack(f"<{len(chain)}I", *chain)

    new_sym_blob = b"".join(struct.pack("<IBBHQQ", *s[:6]) for s in new_syms)
    new_ver_blob = struct.pack(f"<{len(new_ver)}H", *new_ver)

    # Append the rebuilt tables and a new program header table at the end of the
    # file. The new PT_LOAD is identity-mapped (vaddr == file offset) and page
    # aligned, so it does not disturb the original segments or glibc's page-size
    # heuristic for 64K-page systems.
    out = bytearray(src)
    start = align(len(out), 0x1000)
    out.extend(b"\0" * (start - len(out)))
    blobs = {}
    for key, data in (("gh", new_gh), ("sym", new_sym_blob),
                      ("str", new_dynstr), ("ver", new_ver_blob)):
        blobs[key] = len(out)
        out.extend(data)
    new_phoff = align(len(out), 8)
    out.extend(b"\0" * (new_phoff - len(out)))
    segment_end = len(out)

    new_load = [PT_LOAD, 4, start, start, start,
                segment_end - start, segment_end - start, 0x1000]
    new_phdrs = src[e_phoff:e_phoff + len(phdrs) * e_phentsize] + struct.pack(
        "<IIQQQQQQ", *new_load)
    out[new_phoff:new_phoff + len(new_phdrs)] = new_phdrs

    struct.pack_into("<Q", out, 0x20, new_phoff)       # e_phoff
    struct.pack_into("<H", out, 0x38, len(phdrs) + 1)  # e_phnum

    # Update dynamic tags in place.
    for tag, val in ((DT_GNU_HASH, blobs["gh"]), (DT_SYMTAB, blobs["sym"]),
                     (DT_STRTAB, blobs["str"]), (DT_STRSZ, len(new_dynstr)),
                     (DT_VERSYM, blobs["ver"])):
        for off in range(dyn[4], dyn[4] + dyn[5], 16):
            t, = struct.unpack_from("<q", out, off)
            if t == tag:
                struct.pack_into("<Q", out, off + 8, val)
                break
        else:
            raise AssertionError(f"dynamic tag {tag:#x} not found")

    # Update section headers for the rebuilt sections.
    for idx, key, size in ((gh_i, "gh", len(new_gh)), (sym_i, "sym", len(new_sym_blob)),
                           (str_i, "str", len(new_dynstr)), (ver_i, "ver", len(new_ver_blob))):
        s = shdrs[idx]
        s[3] = blobs[key]  # sh_addr
        s[4] = blobs[key]  # sh_offset
        s[5] = size        # sh_size
        struct.pack_into("<IIQQQQIIQQ", out, e_shoff + idx * e_shentsize, *s)

    # Remap symbol indices in .rela.dyn and .rela.plt.
    for rel_name in (".rela.dyn", ".rela.plt"):
        ri = by_name[rel_name]
        r = shdrs[ri]
        for off in range(r[4], r[4] + r[5], 24):
            info, = struct.unpack_from("<Q", out, off + 8)
            sym_idx = info >> 32
            if sym_idx in old_to_new:
                struct.pack_into("<Q", out, off + 8,
                                 (old_to_new[sym_idx] << 32) | (info & 0xFFFFFFFF))

    # Validate glibc's GNU-hash lookup for every exported symbol.
    def lookup(name: str):
        h = gnu_hash(name.encode())
        word = bloom[(h // 64) % bloom_size]
        if not ((word >> (h % 64)) & (word >> ((h >> bloom_shift) % 64)) & 1):
            return None
        b = h % nbuckets
        i = buckets[b]
        if i == 0:
            return None
        while True:
            c = chain[i - symoffset]
            if (c | 1) == (h | 1) and new_syms[i][6] == name:
                return i
            if c & 1:
                return None
            i += 1

    for _, s in exports:
        assert lookup(s[6]) is not None, f"validation failed for {s[6]}"
    return bytes(out)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    data = open(sys.argv[1], "rb").read()
    patched = patch(data)
    open(sys.argv[2], "wb").write(patched)
    print(f"Patched {len(data)} -> {len(patched)} bytes: added {', '.join(MISSING)}, "
          f"retargeted {len(RETARGETED)} GetISteam* wrappers")
