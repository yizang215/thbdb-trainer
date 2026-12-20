# -*- coding: utf-8 -*-
"""
东方栖霞园 修改器 —— 一键安装 / 配置 / 启动（GUI + CLI）
==========================================================

原理：在玩家本地原版 `data` 资源包上做 WinZip AES-256 (AE-2) 纯增量补丁，
向 `src/main.lua` 注入 3 行 pcall 保护钩子并加入自研 `src/cheat/trainer.lua`。
无需解压全部资源，不改动除这两个文件外的任何条目；首次安装自动备份原版，
一键还原后与原版逐字节一致。

命令行模式：
    python thbdb_trainer_gui.py --install --set score_mult=10
    python thbdb_trainer_gui.py --restore
    python thbdb_trainer_gui.py --launch
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading

try:
    import winreg
except ImportError:
    winreg = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_mod import apply_cfg_overrides_text, parse_set_args, patch_main_lua_text
from thbdb_repack import patch_pack

APP_VERSION = '2.1.0'
BACKUP_SUFFIX = '.thbdb_trainer_backup'
MARKER_FILE = '.thbdb_trainer_installed'
GAME_FOLDER_NAME = 'Keiwaamung-THBDB'
GAME_EXE_NAME = 'game.exe'

# 作弊项：(配置键, 显示名, 热键, 说明, 默认值)
CHEAT_ITEMS = [
    ('inf_life',    '无限残机',     'F1',  '残机永远保持最大值（8）', True),
    ('inf_bomb',    '无限符卡',     'F2',  '符卡永远保持最大值（8）', True),
    ('invincible',  '无敌',         'F3',  '自机不会被弹幕击中（关闭时自动还原）', True),
    ('max_power',   '最大火力',     'F4',  '火力等级与数值直接拉满', False),
    ('max_bonus',   '满 Bonus',     'F5',  '得点上限拉到 5,000,000', False),
    ('slow_bullet', '子弹减速',     'F6',  '弹幕速度大幅降低', False),
    ('osd',         '屏上状态显示', 'F8',  '在游戏左下角显示当前开启的功能与热键', True),
    ('unlock_all',  '解锁全关卡',   'F9',  '进入游戏后自动解锁全部难度与关卡', False),
    ('max_hyper',   '满 Hyper',     'F10', 'Hyper 槽与持续时间拉满', False),
]
SCORE_MULTS = [1, 2, 5, 10, 100]

# 统一视觉风格（浅纸色 + 青绿主色 + 仿宋/Times New Roman）
COLOR_BG = '#F6F5F0'
COLOR_CARD = '#FFFFFF'
COLOR_BORDER = '#DDD8CE'
COLOR_PRIMARY = '#2F645E'
COLOR_PRIMARY_DARK = '#244E49'
COLOR_DANGER = '#A63D3D'
COLOR_TEXT = '#1E1E1E'
COLOR_MUTED = '#5A5A5A'

FONT_CN = 'FangSong'
FONT_EN = 'Times New Roman'


def resource_path(rel_path: str) -> str:
    base = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel_path)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- #
# 游戏目录自动探测（注册表 + Steam libraryfolders.vdf）
# --------------------------------------------------------------------------- #
def _steam_libraries() -> list[str]:
    roots: list[str] = []
    if winreg is not None:
        for hive, subkey in (
            (winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam'),
            (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Valve\Steam'),
            (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Valve\Steam'),
        ):
            try:
                with winreg.OpenKey(hive, subkey) as k:
                    for val_name in ('SteamPath', 'InstallPath'):
                        try:
                            val, _ = winreg.QueryValueEx(k, val_name)
                            if val and os.path.isdir(val):
                                norm = os.path.normpath(val)
                                if norm not in roots:
                                    roots.append(norm)
                        except OSError:
                            pass
            except OSError:
                pass

    for drive in ('C:', 'D:', 'E:', 'F:', 'G:'):
        for sub in ('Steam', 'steam', r'Program Files (x86)\Steam', r'Program Files\Steam'):
            cand = os.path.join(drive + os.sep, sub)
            if os.path.isdir(cand) and cand not in roots:
                roots.append(cand)

    libs: list[str] = []
    for r in roots:
        if r not in libs:
            libs.append(r)
        vdf = os.path.join(r, 'steamapps', 'libraryfolders.vdf')
        if os.path.isfile(vdf):
            try:
                txt = open(vdf, encoding='utf-8', errors='replace').read()
            except OSError:
                continue
            for m in re.finditer(r'"path"\s*"([^"]+)"', txt):
                lib = os.path.normpath(m.group(1).replace('\\\\', '\\'))
                if os.path.isdir(lib) and lib not in libs:
                    libs.append(lib)
    return libs


def find_game_dir() -> str | None:
    for lib in _steam_libraries():
        cand = os.path.join(lib, 'steamapps', 'common', GAME_FOLDER_NAME)
        if os.path.isfile(os.path.join(cand, GAME_EXE_NAME)):
            return cand
    return None


def backup_path(game_dir: str) -> str:
    return os.path.join(game_dir, 'data' + BACKUP_SUFFIX)


def is_installed(game_dir: str) -> bool:
    return os.path.isfile(os.path.join(game_dir, MARKER_FILE))


# --------------------------------------------------------------------------- #
# 安装 / 还原（进程内纯增量打补丁，兼容 PyInstaller 单文件 exe）
# --------------------------------------------------------------------------- #
def do_install(game_dir: str, cfg: dict, score_mult: int, log=print) -> bool:
    exe = os.path.join(game_dir, GAME_EXE_NAME)
    data = os.path.join(game_dir, 'data')
    bak = backup_path(game_dir)
    if not os.path.isfile(exe) or not os.path.isfile(data):
        log(f'[x] 找不到 {GAME_EXE_NAME} 或 data 资源包')
        return False

    lua_src = resource_path(os.path.join('mod', 'src', 'cheat', 'trainer.lua'))
    if not os.path.isfile(lua_src):
        log(f'[x] 找不到内嵌模块：{lua_src}')
        return False

    # 1) 首次安装前备份原版
    if not os.path.isfile(bak):
        log(f'[1/4] 备份原版 data -> {os.path.basename(bak)}')
        shutil.copy2(data, bak)
    else:
        log('[1/4] 使用原版备份作为补丁基底')

    # 2) 生成配置后的 trainer.lua
    log('[2/4] 准备作弊模块配置 ...')
    overrides = dict(cfg)
    overrides['score_mult'] = int(score_mult)
    lua_text = apply_cfg_overrides_text(open(lua_src, encoding='utf-8').read(), overrides)

    # 3) 增量补丁直接写入游戏 data（原子替换 + 自检）
    log('[3/4] 执行 AES-256 纯增量补丁并自检 ...')
    def _transform_main(raw_bytes: bytes) -> bytes:
        text = raw_bytes.decode('utf-8', errors='replace')
        patched, _changed = patch_main_lua_text(text)
        return patched.encode('utf-8')

    res = patch_pack(
        orig_pack_path=bak,
        out_pack_path=data,
        extra_files={'src/cheat/trainer.lua': lua_text.encode('utf-8')},
        transform_files={'src/main.lua': _transform_main},
    )
    log(f"    补丁完成：共 {res['entries']} 条目，修改 {len(res['patched'])} 项（{res['size']:,} 字节）")

    # 4) 写安装标记
    with open(os.path.join(game_dir, MARKER_FILE), 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(f'THBDB Trainer v{APP_VERSION}\n')
    log('[4/4] 安装完成，可启动游戏生效。')
    return True


def do_restore(game_dir: str, log=print) -> bool:
    data = os.path.join(game_dir, 'data')
    bak = backup_path(game_dir)
    if not os.path.isfile(bak):
        log('[x] 没有找到原版备份，无法还原')
        return False
    log('还原原版 data ...')
    tmp = data + '.restore_tmp'
    shutil.copy2(bak, tmp)
    os.replace(tmp, data)
    mk = os.path.join(game_dir, MARKER_FILE)
    if os.path.isfile(mk):
        os.remove(mk)
    same = sha256_file(data) == sha256_file(bak)
    log(f"已还原（SHA-256 逐字节校验：{'一致' if same else '不一致!'}）")
    return same


def launch_game(game_dir: str, log=print, direct: bool = False) -> bool:
    if not direct:
        try:
            log('通过 Steam 启动游戏（保留云存档同步与覆盖层）...')
            os.startfile('steam://rungameid/1365750')
            return True
        except Exception as exc:  # noqa: BLE001
            log(f'[warn] Steam 启动协议失败，改为直接启动：{exc}')
    exe = os.path.join(game_dir, GAME_EXE_NAME)
    if not os.path.isfile(exe):
        log(f'[x] 找不到 {exe}')
        return False
    log('直接启动 game.exe ...')
    subprocess.Popen([exe], cwd=game_dir)
    return True


# --------------------------------------------------------------------------- #
# GUI
# --------------------------------------------------------------------------- #
def run_gui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title(f'东方栖霞园 修改器  v{APP_VERSION}')
    root.geometry('760x820')
    root.minsize(720, 780)
    root.configure(bg=COLOR_BG)

    style = ttk.Style(root)
    style.theme_use('clam')
    style.configure('.', background=COLOR_BG, foreground=COLOR_TEXT, font=(FONT_CN, 11))
    style.configure('TFrame', background=COLOR_BG)
    style.configure('Card.TFrame', background=COLOR_CARD)
    style.configure('TLabelframe', background=COLOR_CARD, bordercolor=COLOR_BORDER, relief='solid')
    style.configure('TLabelframe.Label', background=COLOR_CARD, foreground=COLOR_PRIMARY, font=(FONT_CN, 11))
    style.configure('TLabel', background=COLOR_CARD, foreground=COLOR_TEXT, font=(FONT_CN, 11))
    style.configure('Muted.TLabel', background=COLOR_CARD, foreground=COLOR_MUTED, font=(FONT_CN, 10))
    style.configure('TCheckbutton', background=COLOR_CARD, foreground=COLOR_TEXT, font=(FONT_CN, 11))
    style.map('TCheckbutton', background=[('active', COLOR_CARD)])
    style.configure('TButton', background='#ECE8DF', foreground=COLOR_TEXT, padding=(12, 6), font=(FONT_CN, 11), bordercolor=COLOR_BORDER)
    style.map('TButton', background=[('active', '#E0DBD0'), ('disabled', '#F0EDE6')])
    style.configure('Primary.TButton', background=COLOR_PRIMARY, foreground='#FFFFFF', padding=(14, 6), font=(FONT_CN, 11), bordercolor=COLOR_PRIMARY_DARK)
    style.map('Primary.TButton', background=[('active', COLOR_PRIMARY_DARK), ('disabled', '#94ACA8')])
    style.configure('Danger.TButton', background='#F7ECEC', foreground=COLOR_DANGER, padding=(12, 6), font=(FONT_CN, 11), bordercolor='#DFBDBD')
    style.map('Danger.TButton', background=[('active', '#EEDADA'), ('disabled', '#F3ECEC')])

    banner = tk.Frame(root, bg=COLOR_PRIMARY, height=64)
    banner.pack(fill=tk.X)
    banner.pack_propagate(False)
    tk.Label(banner, text='东方栖霞园  修改器', bg=COLOR_PRIMARY, fg='#FFFFFF', font=(FONT_CN, 16)).pack(
        side=tk.LEFT, padx=18, pady=(10, 8)
    )
    tk.Label(
        banner,
        text=f'THBDB Trainer  v{APP_VERSION}  (LuaSTG AES-256 Incremental Patch)',
        bg=COLOR_PRIMARY,
        fg='#DCEAE7',
        font=(FONT_EN, 10),
    ).pack(side=tk.LEFT, padx=(4, 0), pady=(16, 8))

    body = ttk.Frame(root, style='TFrame', padding=12)
    body.pack(fill=tk.BOTH, expand=True)

    game_dir_var = tk.StringVar(value=find_game_dir() or '')
    status_var = tk.StringVar()
    mult_var = tk.IntVar(value=1)
    vars_: dict[str, tk.BooleanVar] = {}
    action_buttons: list[ttk.Button] = []
    busy = {'flag': False}

    # 游戏目录
    top = ttk.LabelFrame(body, text='游戏目录（自动探测 Steam 库）', padding=10)
    top.pack(fill=tk.X, pady=(0, 8))
    erow = ttk.Frame(top, style='Card.TFrame')
    erow.pack(fill=tk.X)
    ttk.Entry(erow, textvariable=game_dir_var, font=(FONT_EN, 10)).pack(side=tk.LEFT, fill=tk.X, expand=True)

    def refresh_status():
        d = game_dir_var.get().strip()
        if not d or not os.path.isfile(os.path.join(d, GAME_EXE_NAME)):
            status_var.set('状态：未找到 game.exe，请手动浏览选择目录')
            status_lbl.configure(fg=COLOR_DANGER)
        elif is_installed(d):
            status_var.set('状态：已安装（原版备份已就绪，可随时还原）')
            status_lbl.configure(fg=COLOR_PRIMARY)
        else:
            status_var.set('状态：原版（未安装修改器）')
            status_lbl.configure(fg=COLOR_MUTED)

    def browse():
        d = filedialog.askdirectory(title=f'选择 {GAME_FOLDER_NAME} 目录')
        if d:
            game_dir_var.set(os.path.normpath(d))
            refresh_status()

    ttk.Button(erow, text='浏览...', command=browse).pack(side=tk.LEFT, padx=(8, 0))
    status_lbl = tk.Label(top, textvariable=status_var, bg=COLOR_CARD, fg=COLOR_MUTED, font=(FONT_CN, 10), anchor='w')
    status_lbl.pack(fill=tk.X, pady=(6, 0))

    # 作弊项
    mid = ttk.LabelFrame(body, text='默认开启项（游戏中按 F1–F10 随时切换）', padding=10)
    mid.pack(fill=tk.X, pady=(0, 8))
    for key, name, hotkey, desc, default in CHEAT_ITEMS:
        v = tk.BooleanVar(value=default)
        vars_[key] = v
        row = ttk.Frame(mid, style='Card.TFrame')
        row.pack(fill=tk.X, pady=2)
        ttk.Checkbutton(row, text=f'{hotkey:<4s} {name}', variable=v, width=18).pack(side=tk.LEFT)
        ttk.Label(row, text=desc, style='Muted.TLabel').pack(side=tk.LEFT)

    mrow = ttk.Frame(mid, style='Card.TFrame')
    mrow.pack(fill=tk.X, pady=(8, 2))
    ttk.Label(mrow, text='F7   分数倍率：', width=18).pack(side=tk.LEFT)
    ttk.Combobox(mrow, textvariable=mult_var, values=SCORE_MULTS, width=6, state='readonly', font=(FONT_EN, 10)).pack(side=tk.LEFT)
    ttk.Label(mrow, text='倍（游戏中按 F7 循环切换 1 / 2 / 5 / 10 / 100）', style='Muted.TLabel').pack(side=tk.LEFT, padx=(8, 0))

    # 日志
    logf = ttk.LabelFrame(body, text='运行日志', padding=8)
    logf.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
    logtxt = tk.Text(logf, height=9, wrap=tk.WORD, bg='#FAF9F5', fg=COLOR_TEXT, relief='solid', bd=1, font=(FONT_CN, 10))
    logtxt.pack(fill=tk.BOTH, expand=True)

    def log_safe(msg):
        def _append():
            logtxt.insert(tk.END, str(msg) + '\n')
            logtxt.see(tk.END)
        root.after(0, _append)

    def set_busy(flag: bool):
        busy['flag'] = flag
        st = 'disabled' if flag else 'normal'
        for b in action_buttons:
            b.configure(state=st)

    def worker(fn):
        if busy['flag']:
            return
        set_busy(True)

        def run():
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                log_safe(f'[x] {exc}')
            finally:
                root.after(0, lambda: (set_busy(False), refresh_status()))

        threading.Thread(target=run, daemon=True).start()

    def check_dir() -> str | None:
        d = game_dir_var.get().strip()
        if not d or not os.path.isfile(os.path.join(d, GAME_EXE_NAME)):
            messagebox.showerror('错误', '未找到 game.exe，请检查游戏目录。')
            return None
        return d

    def cur_cfg() -> dict:
        return {k: vars_[k].get() for k, _n, _h, _d, _df in CHEAT_ITEMS}

    def install_and_launch():
        d = check_dir()
        if not d:
            return
        cfg = cur_cfg()
        m = int(mult_var.get())
        worker(lambda: do_install(d, cfg, m, log_safe) and launch_game(d, log_safe))

    def install_only():
        d = check_dir()
        if not d:
            return
        cfg = cur_cfg()
        m = int(mult_var.get())
        worker(lambda: do_install(d, cfg, m, log_safe))

    def restore():
        d = check_dir()
        if not d:
            return
        if not messagebox.askyesno('确认还原', '确定要还原成原版 data 吗？'):
            return
        worker(lambda: do_restore(d, log_safe))

    def launch_only():
        d = check_dir()
        if not d:
            return
        worker(lambda: launch_game(d, log_safe))

    btns = ttk.Frame(body, style='TFrame')
    btns.pack(fill=tk.X)
    b1 = ttk.Button(btns, text='安装并启动', style='Primary.TButton', command=install_and_launch)
    b2 = ttk.Button(btns, text='仅安装', command=install_only)
    b3 = ttk.Button(btns, text='启动游戏', command=launch_only)
    b4 = ttk.Button(btns, text='还原原版', style='Danger.TButton', command=restore)
    b5 = ttk.Button(btns, text='退出', command=root.destroy)
    b1.pack(side=tk.LEFT)
    b2.pack(side=tk.LEFT, padx=(8, 0))
    b3.pack(side=tk.LEFT, padx=(8, 0))
    b4.pack(side=tk.LEFT, padx=(8, 0))
    b5.pack(side=tk.RIGHT)
    action_buttons.extend([b1, b2, b3, b4])

    refresh_status()
    log_safe('就绪。本版使用纯增量 AES-256 补丁，无需提前解包即可秒速安装。')
    log_safe('首次安装会自动备份原版 data，随时可点击「还原原版」恢复。')
    root.mainloop()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def run_cli(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(description='THBDB 修改器 安装器')
    ap.add_argument('--game-dir', default=None)
    ap.add_argument('--install', action='store_true')
    ap.add_argument('--restore', action='store_true')
    ap.add_argument('--launch', action='store_true')
    ap.add_argument('--direct', action='store_true', help='直接启动 game.exe（跳过 Steam 协议）')
    ap.add_argument('--set', action='append', default=[])
    ap.add_argument('--score-mult', type=int, default=1)
    a = ap.parse_args(argv)

    d = a.game_dir or find_game_dir()
    if not d:
        print('[x] 未能自动定位游戏目录，请通过 --game-dir 指定')
        return 1
    if a.restore:
        return 0 if do_restore(d) else 1
    if a.install:
        cfg = {k: dv for k, _n, _h, _d, dv in CHEAT_ITEMS}
        parsed = parse_set_args(a.set)
        score_mult = a.score_mult
        if 'score_mult' in parsed:
            score_mult = int(parsed.pop('score_mult'))
        for k, v in parsed.items():
            cfg[k] = bool(v)
        if not do_install(d, cfg, score_mult):
            return 1
    if a.launch:
        return 0 if launch_game(d, direct=a.direct) else 1
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass
    args = sys.argv[1:]
    if args:
        return run_cli(args)
    run_gui()
    return 0


if __name__ == '__main__':
    sys.exit(main())
