# 东方栖霞园（THBDB）修改器 v2.1.0

面向 Steam 单机游戏《东方栖霞园 ~ Blue Devil in the Belvedere.》（AppID `1365750`，LuaSTG Sub / LuaJIT 2.1）的 **Lua 注入修改器 + WinZip AES-256 纯增量补丁安装器**。

## 核心特点

- **纯增量秒级补丁**：直接基于玩家本地原版 `data` 资源包操作，除 `src/main.lua`（注入 3 行 `pcall` 钩子）和自研 `src/cheat/trainer.lua` 外，其余条目原样拷贝原始加密载荷与元数据，**无需提前解包 437 MB 资源**，安装耗时不到 0.2 秒。
- **精确稳定，不受 ASLR 影响**：全部作弊逻辑运行在游戏自身 Lua 运行时内，无需反复扫描内存地址。
- **安全可逆**：首次安装自动备份原版 `data.thbdb_trainer_backup`，每次安装均基于原版备份重新打补丁；点击「还原原版」后执行 SHA-256 逐字节校验。
- **自动探测 Steam 目录**：通过 Windows 注册表与 Steam `libraryfolders.vdf` 自动定位游戏目录，无个人路径硬编码。
- **v2.1 修复与升级**：
  - 修复 `F3` 无敌关闭后 `global.cheat` 未还原的问题；
  - 为 `max_hyper` 补齐 `F10` 热键与 HUD 状态显示；
  - 修复 Tkinter 后台线程直接操作 UI 的线程安全隐患，并增加防重入按钮锁定；
  - 统一浅纸色 + 青绿视觉风格与仿宋 / Times New Roman 字体，支持 PyInstaller 单文件打包。

## 热键说明（F1–F10）

| 热键 | 功能 | 说明 |
|---|---|---|
| `F1` | 无限残机 | 保持 `lstg.var.lifeleft` 为最大值（8） |
| `F2` | 无限符卡 | 保持 `lstg.var.bomb` 为最大值（8） |
| `F3` | 无敌 | 置位 `global.cheat = true`，关闭时自动还原为 `false` |
| `F4` | 最大火力 | 将火力等级与数值拉满 |
| `F5` | 满 Bonus | 将 Bonus 保持在上限 `5,000,000` |
| `F6` | 子弹减速 | 开启/关闭 `lstg.var.timeslow` 减速 |
| `F7` | 分数倍率 | 循环切换 `1x / 2x / 5x / 10x / 100x` |
| `F8` | 屏上状态显示 | 开关游戏左下角 LoopMgr HUD |
| `F9` | 解锁全关卡 | 解锁全部难度/关卡 |
| `F10` | 满 Hyper | Hyper 槽与持续时间拉满 |

## 使用方法

### 方式一：运行单文件可执行程序（推荐）

1. 前往本仓库 [Releases](https://github.com/yizang215/thbdb-trainer/releases) 下载 `THBDB-Trainer-v2.1.0.exe`。
2. 双击运行，程序会自动探测 Steam 游戏目录。
3. 勾选默认开启项，点击「安装并启动」。
4. 需要恢复原版时点击「还原原版」。

### 方式二：从源码运行

```bash
pip install pycryptodome
python thbdb_trainer_gui.py
```

命令行模式：

```bash
python thbdb_trainer_gui.py --install --set inf_life=true --set score_mult=10
python thbdb_trainer_gui.py --restore
python thbdb_trainer_gui.py --launch
```

### 自行打包 EXE

```bash
pip install pycryptodome pyinstaller
pyinstaller --noconfirm --onefile --windowed --name "东方栖霞园修改器" --add-data "mod/src/cheat/trainer.lua;mod/src/cheat" thbdb_trainer_gui.py
```

## 目录结构

```text
thbdb-trainer/
├── mod/
│   └── src/cheat/trainer.lua   # 自研游戏内 Lua 作弊模块
├── thbdb_trainer_gui.py        # Tkinter 安装器 GUI 与 CLI
├── build_mod.py                # 补丁构建脚本（支持增量与兼容模式）
├── thbdb_repack.py             # WinZip AES-256 (AE-2) 重打包与增量补丁器
├── thbdb_unpack.py             # 资源包解密/校验工具
├── 资源包解密说明.md            # WinZip AES-256 格式分析笔记
├── 启动修改器.bat               # Windows 便捷启动脚本
├── LICENSE                     # MIT 许可证
└── README.md
```

## Steam 云存档兼容性说明

- 本游戏 Steam Cloud 同步目录为 `%APPDATA%\team.luastg.xiliusha\THBDB\game\playerdata\`（仅同步 `achievement.dat`、`global.dat` 等存档数据）。
- 修改器只操作游戏安装目录下的 `data` 资源包，**不会**往云存档目录写入任何脚本、配置或备份文件。
- 点击「安装并启动」/「启动游戏」默认通过 `steam://rungameid/1365750` 启动游戏，确保 Steam 云存档正常拉取与上传以及 Steam 覆盖层正常工作（如需直启可使用 CLI 参数 `--direct`）。

## 注意事项与免责声明

- 本工具仅适用于单机本地游玩与技术学习研究。
- 本仓库仅包含自研源码、补丁工具与文档，不包含任何游戏原始资源（`data`、`*.res`、解包 Lua/PNG 等）。
- Steam 更新游戏会覆盖 `data`，更新后重新点击安装即可（原版备份不受影响）。
- 开启分数倍率或全关卡解锁可能影响存档记录，冲击成就时建议关闭。
