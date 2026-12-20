"""
东方栖霞园 THBDB 资源包重打包工具
=================================

把一棵解包后的文件树重新打包成引擎能读的 `data`（或 `*.res`）。

格式与 thbdb_unpack.py 对应，即 **WinZip AES-256 (AE-2)** + STORE：

    ZIP compression_method = 99        (WinZip AES 标记)
    general_purpose_flag   = 0x0001    (加密)
    extra field 0x9901     : version=2, vendor='AE', strength=3, actual_method=0
    crc                    = 0         (AE-2 不存 CRC)

每个条目：
    [salt 16][口令校验 2][AES-256-CTR 密文][HMAC-SHA1 10]
    csize = usize + 28

用法
----
    # 用目录重建 packs/data
    python thbdb_repack.py --src unpacked/data --out build/data

    # 在已有资源包上「替换/新增」若干文件（只改动这些条目）
    python thbdb_repack.py --patch data --map mod/cheat=src/cheat --out build/data

    # 校验产出能否被原工具解开
    python thbdb_repack.py --selftest build/data
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import struct
import sys

PASSWORD = b'XbvDw7dVEOLRsbqs6r8RY2eXsiROKCPN'
AES_EXTRA_ID = 0x9901
SALT_LEN = 16
KEY_LEN = 32
AUTH_LEN = 10
PBKDF2_ITERS = 1000

# DOS epoch used by most zip writers
DOS_TIME = 0x0000
DOS_DATE = 0x2821  # 2000-01-01


# --------------------------------------------------------------------------- #
# AES helpers
# --------------------------------------------------------------------------- #
def derive(password: bytes, salt: bytes):
    dk = hashlib.pbkdf2_hmac('sha1', password, salt, PBKDF2_ITERS, 66)
    return dk[0:KEY_LEN], dk[KEY_LEN:2 * KEY_LEN], dk[2 * KEY_LEN:2 * KEY_LEN + 2]


def aes_ctr(key: bytes, data: bytes) -> bytes:
    from Crypto.Cipher import AES
    from Crypto.Util import Counter
    ctr = Counter.new(128, initial_value=1, little_endian=True)
    return AES.new(key, AES.MODE_CTR, counter=ctr).encrypt(data)


def encrypt_entry(password: bytes, plaintext: bytes) -> bytes:
    salt = os.urandom(SALT_LEN)
    key, hmac_key, verifier = derive(password, salt)
    cipher = aes_ctr(key, plaintext)
    auth = hmac.new(hmac_key, cipher, hashlib.sha1).digest()[:AUTH_LEN]
    return salt + verifier + cipher + auth


def build_aes_extra() -> bytes:
    """WinZip AES extra field: version=2, 'AE', strength=3 (256), method=0."""
    data = struct.pack('<H2sBH', 2, b'AE', 3, 0)
    return struct.pack('<HH', AES_EXTRA_ID, len(data)) + data


# --------------------------------------------------------------------------- #
# ZIP writer
# --------------------------------------------------------------------------- #
class ZipWriter:
    """Minimal zip writer that always writes WinZip AES-256 + STORE entries."""

    def __init__(self, password: bytes = PASSWORD):
        self.password = password
        self.out = bytearray()
        self.central: list[bytes] = []
        self.count = 0
        self.extra = build_aes_extra()

    def add(self, name: str, plaintext: bytes):
        name_bytes = name.encode('utf-8')
        blob = encrypt_entry(self.password, plaintext)
        csize = len(blob)
        usize = len(plaintext)
        lho = len(self.out)

        # ---- local file header ----
        self.out += struct.pack(
            '<IHHHHHIIIHH',
            0x04034b50,   # signature
            20,           # version needed
            0x0001,       # flags: encrypted
            99,           # method: WinZip AES marker
            DOS_TIME, DOS_DATE,
            0,            # crc (0 for AE-2)
            csize, usize,
            len(name_bytes), len(self.extra),
        )
        self.out += name_bytes + self.extra + blob

        # ---- central directory record ----
        self.central.append(struct.pack(
            '<IHHHHHHIIIHHHHHII',
            0x02014b50,   # signature
            20,           # version made by
            20,           # version needed
            0x0001,       # flags
            99,           # method
            DOS_TIME, DOS_DATE,
            0, csize, usize,
            len(name_bytes), len(self.extra), 0,  # nlen, elen, clen
            0,            # disk number
            0,            # internal attrs
            0x20,         # external attrs (archive)
            lho,
        ) + name_bytes + self.extra)
        self.count += 1

    def add_directory(self, name: str):
        """Directory entries are written unencrypted + STORE, size 0."""
        if not name.endswith('/'):
            name += '/'
        name_bytes = name.encode('utf-8')
        lho = len(self.out)
        self.out += struct.pack(
            '<IHHHHHIIIHH',
            0x04034b50, 20, 0x0000, 0, DOS_TIME, DOS_DATE,
            0, 0, 0, len(name_bytes), 0,
        )
        self.out += name_bytes
        self.central.append(struct.pack(
            '<IHHHHHHIIIHHHHHII',
            0x02014b50, 20, 20, 0x0000, 0, DOS_TIME, DOS_DATE,
            0, 0, 0, len(name_bytes), 0, 0, 0, 0, 0x10, lho,
        ) + name_bytes)
        self.count += 1

    def finish(self) -> bytes:
        cd_off = len(self.out)
        for rec in self.central:
            self.out += rec
        cd_size = len(self.out) - cd_off
        self.out += struct.pack(
            '<IHHHHIIH',
            0x06054b50, 0, 0, self.count, self.count,
            cd_size, cd_off, 0,
        )
        return bytes(self.out)


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def walk_files(root: str):
    """Yield (zip_name, abs_path) for every file under root, sorted."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            ap = os.path.join(dirpath, fn)
            rel = os.path.relpath(ap, root).replace(os.sep, '/')
            out.append((rel, ap))
    return out


def cmd_build(src: str, out_path: str, password: bytes):
    files = walk_files(src)
    if not files:
        sys.exit(f'no files under {src}')
    zw = ZipWriter(password)
    # directory entries (so the engine can enumerate folders)
    dirs = set()
    for rel, _ in files:
        parts = rel.split('/')
        for i in range(1, len(parts)):
            dirs.add('/'.join(parts[:i]) + '/')
    for d in sorted(dirs):
        zw.add_directory(d)
    total = 0
    for rel, ap in files:
        data = open(ap, 'rb').read()
        zw.add(rel, data)
        total += len(data)
    blob = zw.finish()
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'wb') as fh:
        fh.write(blob)
    print(f'built {out_path}')
    print(f'  files={len(files)}  payload={total/1024/1024:.2f} MB  '
          f'pack={len(blob)/1024/1024:.2f} MB  entries={zw.count}')


def patch_pack(
    orig_pack_path: str,
    out_pack_path: str,
    extra_files: dict[str, bytes] | None = None,
    transform_files: dict[str, object] | None = None,
    password: bytes = PASSWORD,
) -> dict:
    """在原版 WinZip AES-256 (AE-2) data 包上做纯增量补丁。

    未修改的条目直接拷贝原始加密 payload 与 ZIP 头部字段（无需解密或
    落地解包目录，耗时 < 0.2s），仅对 transform_files 与 extra_files
    执行解密/补丁/重新加密写入，并在输出完成后自检修改过的条目。
    """
    from thbdb_unpack import decrypt_entry, parse_extra

    extra_files = extra_files or {}
    transform_files = transform_files or {}

    raw = open(orig_pack_path, 'rb').read()
    eocd = raw.rfind(b'PK\x05\x06')
    if eocd < 0:
        raise ValueError(f'{orig_pack_path}: not a valid zip')
    (_sig, _disk, _cd_disk, _n_disk, n_total, _cd_size, cd_off, _clen) = \
        struct.unpack_from('<IHHHHIIH', raw, eocd)

    out = bytearray()
    central: list[bytes] = []
    seen_names: set[str] = set()
    aes_extra = build_aes_extra()
    count = 0
    patched_names: list[str] = []

    def append_encrypted(name: str, plaintext: bytes):
        nonlocal count
        name_bytes = name.encode('utf-8')
        blob = encrypt_entry(password, plaintext)
        csize = len(blob)
        usize = len(plaintext)
        lho = len(out)
        out.extend(struct.pack(
            '<IHHHHHIIIHH',
            0x04034b50, 20, 0x0001, 99, DOS_TIME, DOS_DATE,
            0, csize, usize, len(name_bytes), len(aes_extra),
        ))
        out.extend(name_bytes)
        out.extend(aes_extra)
        out.extend(blob)
        central.append(struct.pack(
            '<IHHHHHHIIIHHHHHII',
            0x02014b50, 20, 20, 0x0001, 99, DOS_TIME, DOS_DATE,
            0, csize, usize, len(name_bytes), len(aes_extra), 0,
            0, 0, 0x20, lho,
        ) + name_bytes + aes_extra)
        count += 1

    def append_dir(name: str):
        nonlocal count
        if not name.endswith('/'):
            name += '/'
        name_bytes = name.encode('utf-8')
        lho = len(out)
        out.extend(struct.pack(
            '<IHHHHHIIIHH',
            0x04034b50, 20, 0x0000, 0, DOS_TIME, DOS_DATE,
            0, 0, 0, len(name_bytes), 0,
        ))
        out.extend(name_bytes)
        central.append(struct.pack(
            '<IHHHHHHIIIHHHHHII',
            0x02014b50, 20, 20, 0x0000, 0, DOS_TIME, DOS_DATE,
            0, 0, 0, len(name_bytes), 0, 0, 0, 0, 0x10, lho,
        ) + name_bytes)
        count += 1

    p = cd_off
    for _ in range(n_total):
        if raw[p:p + 4] != b'PK\x01\x02':
            break
        (_sig2, vmade, vneed, flag, method, mt, md, crc, csize, usize,
         nlen, elen, clen2, dsk, iattr, eattr, lho) = \
            struct.unpack_from('<IHHHHHHIIIHHHHHII', raw, p)
        name_raw = raw[p + 46:p + 46 + nlen]
        extra = raw[p + 46 + nlen:p + 46 + nlen + elen]
        comment = raw[p + 46 + nlen + elen:p + 46 + nlen + elen + clen2]
        p += 46 + nlen + elen + clen2

        try:
            name = name_raw.decode('utf-8')
        except UnicodeDecodeError:
            name = name_raw.decode('gbk', 'replace')
        seen_names.add(name)

        if name in extra_files:
            append_encrypted(name, extra_files[name])
            patched_names.append(name)
            continue

        (_lsig, _lv, _lflag, _lmethod, _lmt, _lmd, _lcrc, _lcsize, _lusize, lnl, lel) = \
            struct.unpack_from('<IHHHHHIIIHH', raw, lho)
        dstart = lho + 30 + lnl + lel
        payload = raw[dstart:dstart + csize]

        if name in transform_files:
            if method == 99:
                from thbdb_unpack import Entry
                ent = Entry()
                ent.name, ent.flag, ent.method = name, flag, method
                ent.csize, ent.usize, ent.crc, ent.lho = csize, usize, crc, lho
                ent.extra = extra
                ent.aes_version = ent.aes_strength = ent.actual_method = None
                for hid, ed in parse_extra(extra):
                    if hid == AES_EXTRA_ID and len(ed) >= 7:
                        ent.aes_version, _vendor, ent.aes_strength, ent.actual_method = \
                            struct.unpack_from('<H2sBH', ed, 0)
                plain = decrypt_entry(password, ent, payload)
            else:
                plain = payload
            new_plain = transform_files[name](plain)
            append_encrypted(name, new_plain)
            patched_names.append(name)
            continue

        # 未修改条目：原样拷贝 local header + payload + central dir record
        new_lho = len(out)
        out.extend(raw[lho:dstart + csize])
        central.append(struct.pack(
            '<IHHHHHHIIIHHHHHII',
            0x02014b50, vmade, vneed, flag, method, mt, md,
            crc, csize, usize, nlen, elen, clen2,
            dsk, iattr, eattr, new_lho,
        ) + name_raw + extra + comment)
        count += 1

    # 为新增文件补齐目录条目
    needed_dirs: set[str] = set()
    for name in extra_files:
        if name in seen_names:
            continue
        parts = name.split('/')
        for i in range(1, len(parts)):
            d = '/'.join(parts[:i]) + '/'
            if d not in seen_names:
                needed_dirs.add(d)
    for d in sorted(needed_dirs):
        append_dir(d)
        seen_names.add(d)

    for name, content in extra_files.items():
        if name not in patched_names:
            append_encrypted(name, content)
            patched_names.append(name)

    cd_new_off = len(out)
    for rec in central:
        out.extend(rec)
    cd_new_size = len(out) - cd_new_off
    out.extend(struct.pack(
        '<IHHHHIIH',
        0x06054b50, 0, 0, count, count,
        cd_new_size, cd_new_off, 0,
    ))

    os.makedirs(os.path.dirname(os.path.abspath(out_pack_path)), exist_ok=True)
    tmp_path = out_pack_path + '.tmp'
    with open(tmp_path, 'wb') as fh:
        fh.write(out)
    os.replace(tmp_path, out_pack_path)

    # 自检修改与新增条目
    from thbdb_unpack import read_pack, entry_blob
    verify_entries = {e.name: e for e in read_pack(out_pack_path)}
    for pn in patched_names:
        ent = verify_entries.get(pn)
        if ent is None:
            raise RuntimeError(f'selftest missing entry: {pn}')
        decrypt_entry(password, ent, entry_blob(out_pack_path, ent))

    return {
        'entries': count,
        'patched': patched_names,
        'size': len(out),
    }


def cmd_selftest(path: str, password: bytes):
    """Re-open our own output with the decryption routine and verify."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from thbdb_unpack import read_pack, entry_blob, decrypt_entry
    entries = [e for e in read_pack(path) if e.method == 99]
    print(f'{path}: {len(entries)} encrypted entries')
    ok = bad = 0
    for e in entries[:200]:
        try:
            decrypt_entry(password, e, entry_blob(path, e))
            ok += 1
        except Exception as exc:
            bad += 1
            print(f'  FAIL {e.name}: {exc}')
    print(f'  selftest: {ok} ok, {bad} failed')
    return 0 if bad == 0 else 1


def main():
    ap = argparse.ArgumentParser(description='THBDB 资源包重打包工具')
    ap.add_argument('--src', help='要打包的目录（整包重建）')
    ap.add_argument('--out', required=False, help='输出的 pack 文件路径')
    ap.add_argument('--password', default=None)
    ap.add_argument('--selftest', help='校验一个 pack 能否被解开')
    args = ap.parse_args()

    pw = args.password.encode() if args.password else PASSWORD
    if args.selftest:
        return cmd_selftest(args.selftest, pw)
    if not args.src or not args.out:
        ap.error('需要 --src 和 --out')
    return cmd_build(args.src, args.out, pw)


if __name__ == '__main__':
    sys.exit(main())
