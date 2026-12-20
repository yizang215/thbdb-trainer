# -*- coding: utf-8 -*-
"""
组装 THBDB 修改器 Mod 的 data 资源包。

推荐模式（纯增量，无需 unpacked/，耗时 < 0.2s）：
    python build_mod.py --base-data <原版data路径> --out build/data --set inf_life=true --set score_mult=10

兼容模式（从 unpacked/data 整包重建）：
    python build_mod.py --legacy --out build/data
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC_PACK = os.path.join(ROOT, 'unpacked', 'data')
MOD_DIR = os.path.join(ROOT, 'mod')
DEFAULT_OUT = os.path.join(ROOT, 'build', 'data')

REQUIRE_ANCHOR = 'require("basic.event")\n'
FRAME_ANCHOR = 'function FrameFunc()\n'
RENDER_ANCHOR = '\tlstg.EndScene()\n'


def patch_main_lua_text(s: str) -> tuple[str, list[str]]:
    # 统一换行符，防止原版 CRLF (\r\n) 导致锚点匹配失败而插到第 1 行
    s = s.replace('\r\n', '\n').replace('\r', '\n')
    changed = []
    if 'require("cheat.trainer")' not in s:
        if REQUIRE_ANCHOR not in s:
            raise RuntimeError(f'src/main.lua 中未找到 require 锚点: {REQUIRE_ANCHOR!r}')
        s = s.replace(REQUIRE_ANCHOR, REQUIRE_ANCHOR + '\nrequire("cheat.trainer")\n', 1)
        changed.append('require')

    if 'THBDB_CHEAT.update()' not in s:
        if FRAME_ANCHOR not in s:
            raise RuntimeError(f'src/main.lua 中未找到 FrameFunc 锚点: {FRAME_ANCHOR!r}')
        s = s.replace(
            FRAME_ANCHOR,
            FRAME_ANCHOR + '\tif THBDB_CHEAT then pcall(THBDB_CHEAT.update) end\n',
            1,
        )
        changed.append('update')

    if 'THBDB_CHEAT.render()' not in s:
        idx = s.find(RENDER_ANCHOR)
        if idx < 0:
            raise RuntimeError(f'src/main.lua 中未找到 EndScene 锚点: {RENDER_ANCHOR!r}')
        s = s[:idx] + '\tif THBDB_CHEAT then pcall(THBDB_CHEAT.render) end\n' + s[idx:]
        changed.append('render')

    return s, changed


def patch_main_lua(path: str) -> list[str]:
    s = open(path, encoding='utf-8', errors='replace').read()
    s, changed = patch_main_lua_text(s)
    open(path, 'w', encoding='utf-8').write(s)
    return changed


def apply_cfg_overrides_text(s: str, overrides: dict) -> str:
    """Rewrite the M.cfg defaults block in trainer.lua text."""
    for k, v in overrides.items():
        if isinstance(v, bool):
            val = 'true' if v else 'false'
        elif isinstance(v, (int, float)):
            val = str(v)
        else:
            val = '"%s"' % v
        pat = re.compile(r'^(\s*%s\s*=\s*)([^,\n]+)(,)' % re.escape(k), re.M)
        if not pat.search(s):
            print(f'  [warn] cfg key not found: {k}')
            continue
        s = pat.sub(lambda m: m.group(1) + val + m.group(3), s, count=1)
    return s


def write_cfg(lua_path: str, overrides: dict):
    s = open(lua_path, encoding='utf-8').read()
    open(lua_path, 'w', encoding='utf-8').write(apply_cfg_overrides_text(s, overrides))


def parse_set_args(items: list[str]) -> dict:
    overrides = {}
    for item in items:
        if '=' not in item:
            continue
        k, v = item.split('=', 1)
        lv = v.strip().lower()
        if lv in ('true', 'false'):
            overrides[k] = (lv == 'true')
        else:
            try:
                overrides[k] = int(v)
            except ValueError:
                overrides[k] = v
    return overrides


def build_incremental(base_data: str, out_path: str, overrides: dict, trainer_lua_path: str | None = None) -> dict:
    sys.path.insert(0, ROOT)
    from thbdb_repack import patch_pack

    lua_file = trainer_lua_path or os.path.join(MOD_DIR, 'src', 'cheat', 'trainer.lua')
    lua_text = open(lua_file, encoding='utf-8').read()
    if overrides:
        lua_text = apply_cfg_overrides_text(lua_text, overrides)

    def _transform_main(raw_bytes: bytes) -> bytes:
        text = raw_bytes.decode('utf-8', errors='replace')
        patched, _changed = patch_main_lua_text(text)
        return patched.encode('utf-8')

    return patch_pack(
        orig_pack_path=base_data,
        out_pack_path=out_path,
        extra_files={'src/cheat/trainer.lua': lua_text.encode('utf-8')},
        transform_files={'src/main.lua': _transform_main},
    )


def main():
    ap = argparse.ArgumentParser(description='组装 THBDB 修改器 data 包')
    ap.add_argument('--base-data', default=None, help='原版 data 文件路径（推荐增量模式）')
    ap.add_argument('--out', default=DEFAULT_OUT)
    ap.add_argument('--build-dir', default=os.path.join(ROOT, 'build', 'mod_src'))
    ap.add_argument('--legacy', action='store_true', help='强制使用旧版 unpacked/ 整包重建')
    ap.add_argument('--set', action='append', default=[], help='覆盖配置，如 --set score_mult=10 --set inf_life=true')
    args = ap.parse_args()

    overrides = parse_set_args(args.set)

    if not args.legacy and args.base_data:
        print(f'[1/2] 增量补丁：{args.base_data} -> {args.out}')
        res = build_incremental(args.base_data, args.out, overrides)
        print(f"[2/2] 完成：entries={res['entries']} patched={res['patched']} size={res['size']} bytes")
        return 0

    if not os.path.isdir(SRC_PACK):
        sys.exit(f'缺少解包源: {SRC_PACK}（请传入 --base-data 使用增量模式，或先运行 thbdb_unpack.py）')

    build_dir = args.build_dir
    if os.path.exists(build_dir):
        shutil.rmtree(build_dir)
    shutil.copytree(SRC_PACK, build_dir)
    for dirpath, _dirnames, filenames in os.walk(MOD_DIR):
        for fn in filenames:
            ap_f = os.path.join(dirpath, fn)
            rel = os.path.relpath(ap_f, MOD_DIR)
            dst = os.path.join(build_dir, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(ap_f, dst)
    if overrides:
        write_cfg(os.path.join(build_dir, 'src', 'cheat', 'trainer.lua'), overrides)
    patch_main_lua(os.path.join(build_dir, 'src', 'main.lua'))

    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, 'thbdb_repack.py'), '--src', build_dir, '--out', args.out],
        capture_output=True, text=True,
    )
    print(r.stdout.strip())
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr)
        return r.returncode
    r2 = subprocess.run(
        [sys.executable, os.path.join(ROOT, 'thbdb_repack.py'), '--selftest', args.out],
        capture_output=True, text=True,
    )
    print(r2.stdout.strip())
    return 0 if r2.returncode == 0 else r2.returncode


if __name__ == '__main__':
    sys.exit(main())
