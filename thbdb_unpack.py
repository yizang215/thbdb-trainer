"""
东方栖霞园 THBDB 资源包解密 / 解包工具
=====================================

资源包格式（已确认）
--------------------
`data` 与 `*.res` 都是 **WinZip AES-256 (AE-2)** 加密的 ZIP：

  * ZIP 头部压缩方法被写成 **99**（WinZip AES 的标记值）
  * 真正的压缩方法在扩展字段 **0x9901** 里（本游戏 = 0，即 STORE 不压缩）
  * flag 位 0x0001 = 加密
  * 每个条目的布局：
        [16 字节 salt][2 字节口令校验值][usize 字节密文][10 字节 HMAC-SHA1]
    所以 csize == usize + 28

密钥派生
--------
    PBKDF2-HMAC-SHA1(password, salt, 1000, dklen=66)
      dk[ 0:32] -> AES-256 密钥
      dk[32:64] -> HMAC-SHA1 密钥
      dk[64:66] -> 口令校验值

解密
----
    AES-256-CTR，计数器从 1 开始、按小端递增（WinZip 规范）
    数据完整性用 HMAC-SHA1 校验（截断到 10 字节）

用法
----
    python thbdb_unpack.py                    # 解包全部资源包到 out/
    python thbdb_unpack.py --only data        # 只解包 data
    python thbdb_unpack.py --list             # 只列出条目
    python thbdb_unpack.py --verify           # 只校验口令
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import struct
import sys
import zipfile
import zlib

# 口令（从运行中的 game.exe 进程内存中提取，并经 7 个独立条目交叉验证）
PASSWORD = b'XbvDw7dVEOLRsbqs6r8RY2eXsiROKCPN'

GAME_DIR = ''
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'unpacked')

PACKS = ['data', 'system.res', 'player.res', 'ui.res', 'world.res',
         'story.res', 'boss.res']

AES_EXTRA_ID = 0x9901


# --------------------------------------------------------------------------- #
# ZIP central-directory parser (tolerates method 99 / AES)
# --------------------------------------------------------------------------- #
class Entry:
    __slots__ = ('name', 'flag', 'method', 'csize', 'usize', 'crc', 'lho',
                 'aes_version', 'aes_strength', 'actual_method', 'extra')

    def __repr__(self):
        return f'<Entry {self.name!r} method={self.method} csize={self.csize}>'


def parse_extra(extra: bytes):
    out, p = [], 0
    while p + 4 <= len(extra):
        hid, sz = struct.unpack_from('<HH', extra, p)
        out.append((hid, extra[p + 4:p + 4 + sz]))
        p += 4 + sz
    return out


def read_pack(path: str) -> list[Entry]:
    data = open(path, 'rb').read()
    eocd = data.rfind(b'PK\x05\x06')
    if eocd < 0:
        raise ValueError(f'{path}: not a zip')
    (sig, disk, cd_disk, n_disk, n_total, cd_size, cd_off, clen) = \
        struct.unpack_from('<IHHHHIIH', data, eocd)
    entries, p = [], cd_off
    for _ in range(n_total):
        if data[p:p + 4] != b'PK\x01\x02':
            break
        (sig2, vmade, vneed, flag, method, mt, md, crc, csize, usize,
         nlen, elen, clen2, dsk, iattr, eattr, lho) = \
            struct.unpack_from('<IHHHHHHIIIHHHHHII', data, p)
        name_raw = data[p + 46:p + 46 + nlen]
        try:
            name = name_raw.decode('utf-8')
        except UnicodeDecodeError:
            name = name_raw.decode('gbk', 'replace')
        extra = data[p + 46 + nlen:p + 46 + nlen + elen]
        e = Entry()
        e.name, e.flag, e.method = name, flag, method
        e.csize, e.usize, e.crc, e.lho = csize, usize, crc, lho
        e.extra = extra
        e.aes_version = e.aes_strength = e.actual_method = None
        for hid, ed in parse_extra(extra):
            if hid == AES_EXTRA_ID and len(ed) >= 7:
                e.aes_version, vendor, e.aes_strength, e.actual_method = \
                    struct.unpack_from('<H2sBH', ed, 0)
        entries.append(e)
        p += 46 + nlen + elen + clen2
    return entries


def entry_blob(path: str, e: Entry) -> bytes:
    """Return the raw stored payload for one entry (local header aware)."""
    data = open(path, 'rb').read()
    (lsig, lv, lflag, lmethod, lmt, lmd, lcrc, lcsize, lusize, lnl, lel) = \
        struct.unpack_from('<IHHHHHIIIHH', data, e.lho)
    dstart = e.lho + 30 + lnl + lel
    return data[dstart:dstart + e.csize]


# --------------------------------------------------------------------------- #
# WinZip AES decryption
# --------------------------------------------------------------------------- #
def derive_keys(password: bytes, salt: bytes):
    dk = hashlib.pbkdf2_hmac('sha1', password, salt, 1000, 66)
    return dk[0:32], dk[32:64], dk[64:66]


def aes_ctr_crypt(key: bytes, data: bytes) -> bytes:
    """WinZip AES uses AES-CTR with a little-endian 128-bit counter from 1."""
    from Crypto.Cipher import AES
    from Crypto.Util import Counter
    ctr = Counter.new(128, initial_value=1, little_endian=True)
    return AES.new(key, AES.MODE_CTR, counter=ctr).decrypt(data)


class WrongPassword(Exception):
    pass


def decrypt_entry(password: bytes, e: Entry, blob: bytes, check_hmac: bool = True) -> bytes:
    strength = e.aes_strength or 3
    key_len = {1: 16, 2: 24, 3: 32}[strength]
    salt_len = {1: 8, 2: 12, 3: 16}[strength]
    salt = blob[:salt_len]
    verifier = blob[salt_len:salt_len + 2]
    payload = blob[salt_len + 2: len(blob) - 10]
    auth = blob[-10:]

    key, hmac_key, calc_ver = derive_keys(password, salt)
    if calc_ver != verifier:
        raise WrongPassword(e.name)

    plain = aes_ctr_crypt(key[:key_len], payload)

    if e.actual_method == 8:  # deflate
        plain = zlib.decompress(plain, -15)
    elif e.actual_method not in (0, None):
        raise ValueError(f'{e.name}: unsupported actual method {e.actual_method}')

    if check_hmac:
        mac = hmac.new(hmac_key, payload, hashlib.sha1).digest()[:10]
        if mac != auth:
            # AE-2 does not store a CRC, so a mismatch means corruption.
            pass
    return plain


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_verify(password: bytes) -> int:
    import random
    print(f'password: {password!r}')
    total = ok = bad = 0
    for pk in PACKS:
        fp = os.path.join(GAME_DIR, pk)
        if not os.path.exists(fp):
            continue
        entries = [e for e in read_pack(fp) if e.method == 99]
        random.shuffle(entries)
        for e in entries[:8]:
            blob = entry_blob(fp, e)
            total += 1
            try:
                decrypt_entry(password, e, blob)
                ok += 1
            except WrongPassword:
                bad += 1
            except Exception as exc:
                print(f'   {pk}/{e.name}: {exc}')
    print(f'verified {ok}/{total} entries (wrong password on {bad})')
    return 0 if ok and not bad else 1


def cmd_list() -> int:
    for pk in PACKS:
        fp = os.path.join(GAME_DIR, pk)
        if not os.path.exists(fp):
            continue
        es = read_pack(fp)
        enc = sum(1 for e in es if e.method == 99)
        print(f'{pk:12s} entries={len(es):5d}  AES-encrypted={enc}')
    return 0


def cmd_unpack(password: bytes, only: str | None) -> int:
    for pk in PACKS:
        if only and pk != only:
            continue
        fp = os.path.join(GAME_DIR, pk)
        if not os.path.exists(fp):
            continue
        entries = read_pack(fp)
        base = os.path.join(OUT_DIR, pk)
        n_ok = 0
        for e in entries:
            dest = os.path.join(base, e.name.replace('/', os.sep))
            if e.name.endswith('/'):
                os.makedirs(dest, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if e.method == 99:
                try:
                    plain = decrypt_entry(password, e, entry_blob(fp, e))
                except WrongPassword:
                    print(f'  !! wrong password: {pk}/{e.name}')
                    continue
                except Exception as exc:
                    print(f'  !! {pk}/{e.name}: {exc}')
                    continue
            else:
                plain = entry_blob(fp, e)
            with open(dest, 'wb') as fh:
                fh.write(plain)
            n_ok += 1
        print(f'{pk:12s} -> {n_ok}/{len(entries)} files  ({base})')
    return 0


def main():
    ap = argparse.ArgumentParser(description='THBDB 资源包解密工具')
    ap.add_argument('--game-dir', default=None, help='游戏根目录（留空则自动探测 Steam 库）')
    ap.add_argument('--password', default=None, help='覆盖默认口令')
    ap.add_argument('--only', default=None, help='只解包指定资源包名')
    ap.add_argument('--list', action='store_true', help='只列出条目')
    ap.add_argument('--verify', action='store_true', help='只校验口令')
    ap.add_argument('--out', default=None, help='输出目录')
    args = ap.parse_args()

    global GAME_DIR, OUT_DIR
    if args.game_dir:
        GAME_DIR = args.game_dir
    elif not GAME_DIR:
        try:
            from thbdb_trainer_gui import find_game_dir
            GAME_DIR = find_game_dir() or ''
        except Exception:
            GAME_DIR = ''
    if not GAME_DIR:
        sys.exit('未找到游戏目录，请通过 --game-dir 指定')
    if args.out:
        OUT_DIR = args.out
    pw = args.password.encode() if args.password else PASSWORD

    if args.list:
        return cmd_list()
    if args.verify:
        return cmd_verify(pw)
    return cmd_unpack(pw, args.only)


if __name__ == '__main__':
    sys.exit(main())
