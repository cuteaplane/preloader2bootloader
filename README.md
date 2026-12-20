# preloader2bootloader

[![declauded](https://raw.githubusercontent.com/delip/declauded/main/declauded.svg)](https://github.com/delip/declauded)

本仓库限制 Anthropic 模型、智能体及相关贡献，详见 [AGENTS.md](AGENTS.md)。

简体中文 | [English](README_EN.md)

> **定位说明**：这是一个在主线 Linux 移植过程中顺手写出来的**小玩具 / 个人救援小脚本**，不是面向所有机型的通用一键工具。适合喜欢折腾 MediaTek 底层、有一定救砖和看内核 DTS/LK 经验的开发者参考或二次改造。

通过 MediaTek Preloader（USB CDC）直接读写芯片 TOPRGU 看门狗（WDT）寄存器并触发热复位，让设备重启后直接进入 **Fastboot / Bootloader** 模式的救援与调试工具。

- **零 DA（Download Agent）**：不需要加载签名 DA，不依赖 SLA/DAA 刷机通道；
- **零闪存写入**：不修改任何分区，避免误刷导致变砖；
- **破除组合键失效导致的软砖**：绕过按键检测与 BCB 死循环，直接通过 Preloader 强制拉进 Fastboot；
- **回读安全门控**：写入 `WDT_NONRST_REG` 后会先回读校验，确认目标位生效后才触发 `WDT_SWRST` 热复位；支持 `--dry-run` 只读探测。

---

## 适用场景

在部分情况下，进入 Bootloader/Fastboot 的物理按键组合会失效（例如 `/misc` 分区被写入了 `boot-recovery` 等 BCB 标记，导致引导程序每次重启都强制跳向指定目标而忽略按键）。此时如果该重启目标本身已损坏（如 Recovery / Boot 镜像无法启动、内核早期硬挂或无限重启），设备就会卡死成“软砖”——常规按键进不去 Fastboot，系统又起不来；同时，传统的 Preloader META `FASTBOOT` 握手在很多 OEM（尤其是 OPPO/OPLUS 等新机，例如本工具实测的 OPPO Pad Air5 / OPD2501）上也已被禁用，或无法压过 `/misc` BCB。

本工具正是用来解这类软砖的：只要设备还能进入 Preloader（USB 枚举），就可以直接写 WDT 寄存器触发热复位进入 Fastboot，重新刷回正常镜像或清掉 `/misc` 标记。

---

## 适用条件与局限性（请先阅读）

本工具依赖以下硬件与固件前提，**并非所有 MediaTek 设备都开箱即用**：

1. **Preloader 开放 `READ32` / `WRITE32`**：部分开启严格安全策略（如新版 V6 协议加固的零售 Preloader）可能会禁止直接 MMIO 写操作。
2. **LK 本身保留可用 Fastboot**：若设备零售版 LK 已彻底阉割 Fastboot（未解锁或未打 LK 补丁），热复位后仍无法停留在 Fastboot。
3. **WDT 基址与启动模式位域需与机型匹配**：不同 SoC 的 `toprgu` 基址、以及不同 OEM（MTK 公版 / OPLUS / 小米等）在 `WDT_NONRST_REG` 中的 Fastboot 魔数并不相同。内置默认配置 `mt6878-oplus` 已在 **OPPO Pad Air5（OPD2501 / MT6878）** 上实机验证，其他机型请参见下方“适配其他机型”。

---

## 安装与依赖

- Python 3.10+
- [mtkclient](https://github.com/bkerler/mtkclient)（GPLv3）
- `fastboot`（可选，来自 Android Platform Tools，用于复位后自动轮询设备）

安装 `mtkclient`（或使用已克隆的源码目录）：

```bash
# 方式 1：在虚拟环境中安装 mtkclient
pip install -r requirements.txt

# 方式 2：直接使用本地已有的 mtkclient 源码目录
export MTKCLIENT_PATH=/path/to/mtkclient
```

---

## 使用方法

### 1. 查看内置配置

```bash
python3 preloader2bootloader.py profiles
```

### 2. 两段式救援（推荐）

先捕获并停靠 Preloader，确认能正常读取 WDT 寄存器，再执行热复位：

```bash
# 第 1 步：设备关机或长按电源 10s 强制断电后，按住 音量上 + 音量下 插 USB
python3 preloader2bootloader.py capture

# 第 2 步：写 WDT 寄存器并触发热复位进 Fastboot
python3 preloader2bootloader.py reset
```

### 3. 常用选项

```bash
# 只读探测（不写寄存器、不复位），适合新机型首次验证
python3 preloader2bootloader.py reset --dry-run

# 指定本地 mtkclient 目录与目标设备 Fastboot 序列号
python3 preloader2bootloader.py --mtkclient-path /path/to/mtkclient reset -s <YOUR_SERIAL>

# 触发复位后不轮询 fastboot
python3 preloader2bootloader.py reset --no-fastboot-poll
```

---

## 工作原理

MediaTek 平台的 Preloader / LK 通过 TOPRGU 看门狗的**非复位寄存器（`WDT_NONRST_REG` / `WDT_NONRST_REG2`）**跨热复位传递重启目标（如 normal、recovery、bootloader/fastboot）。

以 `mt6878-oplus` 为例，本工具执行以下序列：

1. 通过 `mtkclient` 握手并停靠在 Preloader（或直连已停靠的 CDC 会话）；
2. 读取 `WDT_MODE (0x1C00A000)` 与 `WDT_NONRST_REG (0x1C00A024)`；
3. 喂狗并设置热复位模式与 Fastboot 标志位：
   - `WDT_RESTART (0x1C00A008) = 0x1971`
   - `WDT_MODE = (orig & ~0x58) | 0x22000004`
   - `WDT_NONRST_REG = (orig & ~0x080007FF) | 0x0000200C`（清除崩溃残留标志，设置低 4 位为 `0xC`）
4. 回读 `WDT_NONRST_REG`，校验 `(val & 0xF) == 0xC`；若不匹配则中止，不触发复位；
5. 向 `WDT_SWRST (0x1C00A014)` 写入 `0x1209` 触发热复位，随后轮询 `fastboot devices`。

---

## 适配其他 MediaTek 机型

你可以直接通过命令行参数覆盖寄存器地址与掩码，无需改源码：

```bash
python3 preloader2bootloader.py \
  --wdt-base 0x10007000 \
  --wdt-nonrst-offset 0x24 \
  --nonrst-clear-mask 0x0000000F \
  --nonrst-set-mask 0x00000002 \
  --verify-mask 0x0000000F \
  --verify-expected 0x00000002 \
  reset --dry-run
```

如何获取你机型的参数：

1. **`--wdt-base`**：在厂商开源内核或设备树（DTS）中搜索 `mediatek,mtXXXX-wdt` 或 `toprgu` 节点的 `reg` 基址（常见值如 `0x10007000`、`0x1C00A000`、`0x10000000`）。
2. **`--wdt-nonrst-offset` 与 bootmode 位域**：
   - 在厂商内核源码中搜索 `reboot-mode`、`syscon-reboot-mode`、`WDT_NONRST_REG` 或 `mediatek,boot-mode.h`；
   - 或在已获取 root/调试权限的设备上执行 `reboot bootloader` 前对比 `WDT_NONRST_REG` / `WDT_NONRST_REG2` 的值，并在 LK 二进制中交叉确认判定逻辑。
3. 首次测试务必加 `--dry-run`，确认 `capture` 与回读均正常后再去掉 `--dry-run`。

---

## 许可证

由于本工具直接导入并依赖 [mtkclient](https://github.com/bkerler/mtkclient)（GPL-3.0），本项目遵循 **GNU General Public License v3.0 or later (GPL-3.0-or-later)**，详见 [LICENSE](LICENSE)。
