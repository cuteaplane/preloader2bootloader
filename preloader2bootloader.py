#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""
preloader2bootloader: 通过 MediaTek Preloader (USB CDC) 写 TOPRGU 看门狗寄存器
触发热复位直接进入 Fastboot / Bootloader 模式的小工具。

无需加载 DA（Download Agent）、不触碰闪存分区、不依赖漏洞利用，
适用于组合键失效、BCB/misc 循环或内核早期硬挂时的救砖与调试场景。
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class WdtProfile:
    """描述特定 MediaTek SoC / OEM 平台的 TOPRGU WDT 寄存器与启动模式配置。"""

    name: str
    description: str
    wdt_base: int
    wdt_mode_offset: int = 0x00
    wdt_restart_offset: int = 0x08
    wdt_swrst_offset: int = 0x14
    wdt_nonrst_offset: int = 0x24
    mode_clear_mask: int = 0x00000058
    mode_set_mask: int = 0x22000004
    nonrst_clear_mask: int = 0x080007FF
    nonrst_set_mask: int = 0x0000200C
    verify_mask: int = 0x0000000F
    verify_expected: int = 0x0000000C
    restart_key: int = 0x00001971
    swrst_key: int = 0x00001209

    @property
    def wdt_mode(self) -> int:
        return self.wdt_base + self.wdt_mode_offset

    @property
    def wdt_restart(self) -> int:
        return self.wdt_base + self.wdt_restart_offset

    @property
    def wdt_swrst(self) -> int:
        return self.wdt_base + self.wdt_swrst_offset

    @property
    def wdt_nonrst(self) -> int:
        return self.wdt_base + self.wdt_nonrst_offset


# 内置已实机验证或参考的平台配置表
PROFILES: dict[str, WdtProfile] = {
    "mt6878-oplus": WdtProfile(
        name="mt6878-oplus",
        description="MediaTek MT6878 (OPPO/OPLUS, e.g. OPD2501 / OPPO Pad Air5, 实机验证)",
        wdt_base=0x1C00A000,
        wdt_mode_offset=0x00,
        wdt_restart_offset=0x08,
        wdt_swrst_offset=0x14,
        wdt_nonrst_offset=0x24,
        mode_clear_mask=0x00000058,
        mode_set_mask=0x22000004,
        nonrst_clear_mask=0x080007FF,
        nonrst_set_mask=0x0000200C,  # low4 = 0xC (fastboot/bootloader) | 0x2000
        verify_mask=0x0000000F,
        verify_expected=0x0000000C,
        restart_key=0x1971,
        swrst_key=0x1209,
    ),
}


def parse_int(value: str) -> int:
    """支持十进制或 0x 十六进制整数解析。"""
    return int(value, 0)


def load_mtkclient(mtkclient_path: str | None) -> tuple[Any, Any]:
    """
    动态加载 mtkclient 依赖。

    优先使用命令行 --mtkclient-path 或环境变量 MTKCLIENT_PATH，
    否则直接从当前 Python 环境导入已安装的 mtkclient。
    """
    candidate = mtkclient_path or os.environ.get("MTKCLIENT_PATH")
    if candidate:
        resolved = str(Path(candidate).expanduser().resolve())
        if resolved not in sys.path:
            sys.path.insert(0, resolved)

    try:
        from mtkclient.Library.mtk_class import Mtk
        from mtkclient.config.mtk_config import MtkConfig
    except ImportError as exc:
        print(
            "ERROR: 无法导入 mtkclient。\n"
            "请先安装 mtkclient，或通过 --mtkclient-path / 环境变量 MTKCLIENT_PATH 指定源码目录。\n"
            f"原始错误: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(2) from exc

    return Mtk, MtkConfig


def make_mtk(mtk_cls: Any, cfg_cls: Any, verbose: bool) -> Any:
    """初始化 Mtk 实例。"""
    level = logging.DEBUG if verbose else logging.INFO
    cfg = cfg_cls(loglevel=level, gui=None, guiprogress=None)
    return mtk_cls(config=cfg, loglevel=level)


def to_u32(val: Any, name: str) -> int:
    """将 mtkclient.preloader.read32 返回值规整为 32 位无符号整数。"""
    if isinstance(val, list):
        if not val:
            raise RuntimeError(f"read32({name}) returned empty list")
        return int(val[0]) & 0xFFFFFFFF
    if val is None:
        raise RuntimeError(f"read32({name}) returned None")
    return int(val) & 0xFFFFFFFF


def safe_close(mtk: Any) -> None:
    """安全关闭 USB/CDC 端口，忽略关闭时的异常。"""
    try:
        mtk.port.close()
    except Exception:
        pass


def build_profile(args: argparse.Namespace) -> WdtProfile:
    """根据所选基础 profile 与命令行覆盖参数生成最终 WdtProfile。"""
    base = PROFILES[args.profile]
    return WdtProfile(
        name=base.name,
        description=base.description,
        wdt_base=args.wdt_base if args.wdt_base is not None else base.wdt_base,
        wdt_mode_offset=(
            args.wdt_mode_offset if args.wdt_mode_offset is not None else base.wdt_mode_offset
        ),
        wdt_restart_offset=(
            args.wdt_restart_offset
            if args.wdt_restart_offset is not None
            else base.wdt_restart_offset
        ),
        wdt_swrst_offset=(
            args.wdt_swrst_offset if args.wdt_swrst_offset is not None else base.wdt_swrst_offset
        ),
        wdt_nonrst_offset=(
            args.wdt_nonrst_offset
            if args.wdt_nonrst_offset is not None
            else base.wdt_nonrst_offset
        ),
        mode_clear_mask=(
            args.mode_clear_mask if args.mode_clear_mask is not None else base.mode_clear_mask
        ),
        mode_set_mask=(
            args.mode_set_mask if args.mode_set_mask is not None else base.mode_set_mask
        ),
        nonrst_clear_mask=(
            args.nonrst_clear_mask
            if args.nonrst_clear_mask is not None
            else base.nonrst_clear_mask
        ),
        nonrst_set_mask=(
            args.nonrst_set_mask if args.nonrst_set_mask is not None else base.nonrst_set_mask
        ),
        verify_mask=args.verify_mask if args.verify_mask is not None else base.verify_mask,
        verify_expected=(
            args.verify_expected if args.verify_expected is not None else base.verify_expected
        ),
        restart_key=base.restart_key,
        swrst_key=base.swrst_key,
    )


def connect_parked_or_init(mtk: Any, profile: WdtProfile) -> tuple[int, int]:
    """
    优先直连已经停靠（parked）的 Preloader 会话；
    若直连失败，则回退到完整的 mtk.preloader.init() 握手流程。
    """
    try:
        connected = bool(mtk.port.cdc.connect())
        if connected:
            mtk.port.cdc.connected = True
            mtk.port.cdc.set_line_coding(921600, 0, 8, 1)
            mtk.port.cdc.setcontrollinestate(rts=True)
            mode = to_u32(mtk.preloader.read32(profile.wdt_mode), "WDT_MODE")
            nonrst = to_u32(mtk.preloader.read32(profile.wdt_nonrst), "WDT_NONRST_REG")
            print("Connected directly to already-parked Preloader.", flush=True)
            return mode, nonrst
    except Exception as exc:
        print(
            f"Direct parked Preloader probe failed ({exc}); falling back to init()...",
            flush=True,
        )
        safe_close(mtk)

    if not mtk.preloader.init(display=True):
        raise RuntimeError("Fallback mtk.preloader.init() failed")
    mode = to_u32(mtk.preloader.read32(profile.wdt_mode), "WDT_MODE")
    nonrst = to_u32(mtk.preloader.read32(profile.wdt_nonrst), "WDT_NONRST_REG")
    return mode, nonrst


def cmd_profiles() -> int:
    """打印所有内置的 WDT Profile。"""
    for p in PROFILES.values():
        print(f"Profile: {p.name}")
        print(f"  Description      : {p.description}")
        print(f"  WDT_BASE         : 0x{p.wdt_base:08x}")
        print(
            f"  Offsets          : MODE=+0x{p.wdt_mode_offset:02x}, "
            f"RESTART=+0x{p.wdt_restart_offset:02x}, "
            f"SWRST=+0x{p.wdt_swrst_offset:02x}, "
            f"NONRST=+0x{p.wdt_nonrst_offset:02x}"
        )
        print(
            f"  WDT_MODE         : (orig & ~0x{p.mode_clear_mask:08x}) | 0x{p.mode_set_mask:08x}"
        )
        print(
            f"  WDT_NONRST_REG   : (orig & ~0x{p.nonrst_clear_mask:08x}) | 0x{p.nonrst_set_mask:08x}"
        )
        print(
            f"  Readback verify  : (val & 0x{p.verify_mask:08x}) == 0x{p.verify_expected:08x}"
        )
    return 0


def cmd_capture(args: argparse.Namespace, profile: WdtProfile) -> int:
    """捕获并停靠 Preloader，读取当前 WDT 寄存器状态。"""
    mtk_cls, cfg_cls = load_mtkclient(args.mtkclient_path)
    mtk = make_mtk(mtk_cls, cfg_cls, args.verbose)

    print("WAITING_FOR_PRELOADER (hold Vol+ and Vol- and plug USB)...", flush=True)
    if not mtk.preloader.init(display=True):
        print("ERROR: mtk.preloader.init() returned False", flush=True)
        return 1

    try:
        mode = to_u32(mtk.preloader.read32(profile.wdt_mode), "WDT_MODE")
        nonrst = to_u32(mtk.preloader.read32(profile.wdt_nonrst), "WDT_NONRST_REG")
    except Exception as exc:
        print(f"ERROR reading WDT registers: {exc}", flush=True)
        safe_close(mtk)
        return 1

    print(f"WDT_MODE       (0x{profile.wdt_mode:08x}) = 0x{mode:08x}", flush=True)
    print(
        f"WDT_NONRST_REG (0x{profile.wdt_nonrst:08x}) = 0x{nonrst:08x} "
        f"(low4=0x{nonrst & 0xF:x})",
        flush=True,
    )
    safe_close(mtk)
    print("PRELOADER_CAPTURED_AND_PARKED", flush=True)
    return 0


def parse_fastboot_devices(output: str) -> list[str]:
    """解析 `fastboot devices` 输出中的设备序列号列表。"""
    serials: list[str] = []
    for line in output.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1].lower() == "fastboot":
            serials.append(parts[0])
    return serials


def poll_fastboot(serial: str | None, timeout: float) -> int:
    """轮询 fastboot devices，检测到设备后查询基本变量。"""
    if shutil.which("fastboot") is None:
        print(
            "WARNING: 未在 PATH 中找到 fastboot 命令，已跳过 Fastboot 轮询。",
            flush=True,
        )
        return 0

    target_desc = serial if serial else "any device"
    print(f"Polling fastboot devices for {target_desc} (up to {timeout:.0f}s)...", flush=True)
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        res = subprocess.run(["fastboot", "devices"], capture_output=True, text=True)
        out = res.stdout.strip()
        devices = parse_fastboot_devices(out)

        matched: str | None = None
        if serial:
            if serial in devices:
                matched = serial
        elif devices:
            matched = devices[0]

        if matched:
            print(f"FASTBOOT_DETECTED:\n{out}", flush=True)
            for var in ("is-userspace", "current-slot"):
                gv = subprocess.run(
                    ["fastboot", "-s", matched, "getvar", var],
                    capture_output=True,
                    text=True,
                )
                print(f"$ fastboot -s {matched} getvar {var}", flush=True)
                if gv.stdout.strip():
                    print(gv.stdout.strip(), flush=True)
                if gv.stderr.strip():
                    print(gv.stderr.strip(), flush=True)
            return 0
        time.sleep(0.5)

    print(f"ERROR: Fastboot device not detected within {timeout:.0f}s.", flush=True)
    if shutil.which("lsusb"):
        lsusb = subprocess.run(["lsusb"], capture_output=True, text=True)
        print("$ lsusb\n" + lsusb.stdout.strip(), flush=True)
    return 2


def cmd_reset(args: argparse.Namespace, profile: WdtProfile) -> int:
    """写入 WDT 启动模式寄存器、回读校验并触发热复位进入 Fastboot。"""
    mtk_cls, cfg_cls = load_mtkclient(args.mtkclient_path)
    mtk = make_mtk(mtk_cls, cfg_cls, args.verbose)

    try:
        mode_val, nonrst_val = connect_parked_or_init(mtk, profile)
    except Exception as exc:
        print(f"ERROR connecting to Preloader: {exc}", flush=True)
        return 1

    print(f"Profile                 = {profile.name}", flush=True)
    print(f"Initial WDT_MODE        = 0x{mode_val:08x}", flush=True)
    print(
        f"Initial WDT_NONRST_REG  = 0x{nonrst_val:08x} (low4=0x{nonrst_val & 0xF:x})",
        flush=True,
    )

    new_mode = (mode_val & ~profile.mode_clear_mask) | profile.mode_set_mask
    new_nonrst = (nonrst_val & ~profile.nonrst_clear_mask) | profile.nonrst_set_mask

    if args.dry_run:
        print("[DRY-RUN] Planned register writes (no hardware write performed):", flush=True)
        print(f"  WDT_RESTART    (0x{profile.wdt_restart:08x}) <- 0x{profile.restart_key:08x}", flush=True)
        print(f"  WDT_MODE       (0x{profile.wdt_mode:08x}) <- 0x{new_mode:08x}", flush=True)
        print(f"  WDT_NONRST_REG (0x{profile.wdt_nonrst:08x}) <- 0x{new_nonrst:08x}", flush=True)
        print(f"  WDT_SWRST      (0x{profile.wdt_swrst:08x}) <- 0x{profile.swrst_key:08x}", flush=True)
        safe_close(mtk)
        return 0

    print(f"Writing WDT_RESTART    = 0x{profile.restart_key:08x}", flush=True)
    if not mtk.preloader.write32(profile.wdt_restart, profile.restart_key):
        print("ERROR: write32(WDT_RESTART) failed", flush=True)
        safe_close(mtk)
        return 1

    print(f"Writing WDT_MODE       = 0x{new_mode:08x}", flush=True)
    if not mtk.preloader.write32(profile.wdt_mode, new_mode):
        print("ERROR: write32(WDT_MODE) failed", flush=True)
        safe_close(mtk)
        return 1

    print(f"Writing WDT_NONRST_REG = 0x{new_nonrst:08x}", flush=True)
    if not mtk.preloader.write32(profile.wdt_nonrst, new_nonrst):
        print("ERROR: write32(WDT_NONRST_REG) failed", flush=True)
        safe_close(mtk)
        return 1

    rb_mode = to_u32(mtk.preloader.read32(profile.wdt_mode), "WDT_MODE_readback")
    rb_nonrst = to_u32(mtk.preloader.read32(profile.wdt_nonrst), "WDT_NONRST_REG_readback")
    print(f"Readback WDT_MODE       = 0x{rb_mode:08x}", flush=True)
    print(
        f"Readback WDT_NONRST_REG = 0x{rb_nonrst:08x} (low4=0x{rb_nonrst & 0xF:x})",
        flush=True,
    )

    if (rb_nonrst & profile.verify_mask) != profile.verify_expected:
        print(
            f"ERROR: Readback verify failed: (0x{rb_nonrst:08x} & 0x{profile.verify_mask:08x}) "
            f"!= 0x{profile.verify_expected:08x}; aborting before reset.",
            flush=True,
        )
        safe_close(mtk)
        return 1

    print(
        f"Triggering WDT warm reset (0x{profile.wdt_swrst:08x} = 0x{profile.swrst_key:x})...",
        flush=True,
    )
    try:
        mtk.preloader.write32(profile.wdt_swrst, profile.swrst_key)
    except Exception as exc:
        print(f"USB dropped during WDT_SWRST (expected on reboot): {exc}", flush=True)
    safe_close(mtk)

    if args.no_fastboot_poll:
        return 0
    return poll_fastboot(args.serial, args.timeout)


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="preloader2bootloader",
        description=(
            "通过 MediaTek Preloader 直接写 TOPRGU WDT 寄存器触发热复位进入 Fastboot "
            "(零 DA / 不写闪存)。"
        ),
    )
    parser.add_argument(
        "--mtkclient-path",
        default=None,
        help="本地 mtkclient 源码目录（也可通过环境变量 MTKCLIENT_PATH 指定）",
    )
    parser.add_argument(
        "--profile",
        choices=sorted(PROFILES.keys()),
        default="mt6878-oplus",
        help="内置 SoC/OEM WDT 配置（默认: mt6878-oplus）",
    )
    parser.add_argument("--wdt-base", type=parse_int, default=None, help="覆盖 TOPRGU WDT 基址")
    parser.add_argument("--wdt-mode-offset", type=parse_int, default=None, help="覆盖 WDT_MODE 偏移")
    parser.add_argument("--wdt-restart-offset", type=parse_int, default=None, help="覆盖 WDT_RESTART 偏移")
    parser.add_argument("--wdt-swrst-offset", type=parse_int, default=None, help="覆盖 WDT_SWRST 偏移")
    parser.add_argument("--wdt-nonrst-offset", type=parse_int, default=None, help="覆盖 WDT_NONRST_REG 偏移")
    parser.add_argument("--mode-clear-mask", type=parse_int, default=None, help="覆盖 WDT_MODE 清除掩码")
    parser.add_argument("--mode-set-mask", type=parse_int, default=None, help="覆盖 WDT_MODE 置位掩码")
    parser.add_argument("--nonrst-clear-mask", type=parse_int, default=None, help="覆盖 WDT_NONRST_REG 清除掩码")
    parser.add_argument("--nonrst-set-mask", type=parse_int, default=None, help="覆盖 WDT_NONRST_REG 置位掩码")
    parser.add_argument("--verify-mask", type=parse_int, default=None, help="覆盖回读校验掩码")
    parser.add_argument("--verify-expected", type=parse_int, default=None, help="覆盖回读校验期望值")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出 mtkclient DEBUG 日志")

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("profiles", help="列出所有内置平台配置与寄存器参数")
    subparsers.add_parser("capture", help="捕获并停靠 Preloader，读取当前 WDT 寄存器")

    reset_parser = subparsers.add_parser("reset", help="写入 WDT 启动标志并热复位到 Fastboot")
    reset_parser.add_argument(
        "-s",
        "--serial",
        default=None,
        help="只等待指定序列号的 Fastboot 设备（不指定则匹配任意接入的 Fastboot 设备）",
    )
    reset_parser.add_argument(
        "--timeout",
        type=float,
        default=25.0,
        help="等待 Fastboot 出现的超时秒数（默认: 25）",
    )
    reset_parser.add_argument(
        "--no-fastboot-poll",
        action="store_true",
        help="触发热复位后立即退出，不轮询 fastboot devices",
    )
    reset_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅连接 Preloader 并读取当前寄存器、打印计划写入值，不真正写寄存器或复位",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "profiles":
        return cmd_profiles()

    profile = build_profile(args)
    if args.command == "capture":
        return cmd_capture(args, profile)
    if args.command == "reset":
        return cmd_reset(args, profile)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
