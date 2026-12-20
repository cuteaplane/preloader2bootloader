# preloader2bootloader

[![declauded](https://raw.githubusercontent.com/delip/declauded/main/declauded.svg)](https://github.com/delip/declauded)

This repository prohibits Anthropic-operated agents and Anthropic-assisted contributions under its [AI agent policy](AGENTS.md).

[简体中文](README.md) | English

> **Disclaimer**: This is a **small toy / personal rescue script** written along the way during mainline Linux bring-up, **not** a universal one-click tool for every MediaTek device. It is intended as a reference or starting point for developers familiar with MediaTek internals, unbricking, and reading kernel DTS/LK code.

A lightweight rescue and debugging utility that talks to the MediaTek Preloader (USB CDC), writes the SoC's TOPRGU Watchdog (WDT) registers directly, and triggers a warm reset straight into **Fastboot / Bootloader** mode.

- **No DA (Download Agent) required**: Does not load a signed DA or rely on SLA/DAA flashing channels.
- **Zero flash writes**: Never touches any storage partition, eliminating partition-corruption risks.
- **Escapes soft-bricks when key combos stop working**: Bypasses broken hardware key detection and BCB loops by forcing a Fastboot warm reset from Preloader.
- **Readback safety gate**: Reads back `WDT_NONRST_REG` to verify the expected boot-mode bits before triggering `WDT_SWRST`; includes a `--dry-run` probe mode.

---

## Use Case

In some situations, hardware key combinations to enter Bootloader/Fastboot stop working — for example, when the `/misc` partition holds a BCB flag (such as `boot-recovery`) that makes the bootloader jump straight to a target mode and ignore volume keys. If that target is broken (e.g., damaged recovery/boot image, early kernel hang, or bootloop), the device becomes a **soft-brick**: key combos cannot reach Fastboot, and the system cannot boot. Meanwhile, the traditional Preloader META `FASTBOOT` handshake is disabled on many OEM devices (especially newer OPPO/OPLUS models such as the OPPO Pad Air5 / OPD2501 tested here) or fails to override `/misc` BCB.

This script rescues that exact state: as long as the device can still enumerate in Preloader over USB, it writes the WDT non-reset register and triggers a warm reset into Fastboot so you can re-flash a known-good image or wipe `/misc`.

---

## Prerequisites & Limitations

This tool depends on specific hardware and firmware conditions and **does not work out of the box on all MediaTek devices**:

1. **Preloader allows `READ32` / `WRITE32`**: Newer platforms with hardened retail Preloaders (e.g., strict V6 / SLA / DAA policies) may block direct MMIO register writes.
2. **LK still exposes a working Fastboot mode**: If the retail LK has stripped or disabled Fastboot (locked / unpatched devices), a warm reset will not stay in Fastboot.
3. **SoC- and OEM-specific WDT parameters**: The `toprgu` base address varies by SoC, and the `WDT_NONRST_REG` fastboot magic bits vary by OEM/LK. The built-in default profile `mt6878-oplus` is hardware-verified on **OPPO Pad Air5 (OPD2501 / MT6878)**. For other devices, see [Porting to Other MediaTek Devices](#porting-to-other-mediatek-devices).

---

## Installation

- Python 3.10+
- [mtkclient](https://github.com/bkerler/mtkclient) (GPLv3)
- `fastboot` (optional, from Android Platform Tools, for post-reset device polling)

```bash
# Option 1: Install mtkclient in your Python environment
pip install -r requirements.txt

# Option 2: Point to an existing local mtkclient checkout
export MTKCLIENT_PATH=/path/to/mtkclient
```

---

## Usage

### 1. List built-in profiles

```bash
python3 preloader2bootloader.py profiles
```

### 2. Two-step rescue (recommended)

Capture and park the Preloader first to confirm WDT registers are readable, then trigger the warm reset:

```bash
# Step 1: Power off (or hold Power ~10s), hold Vol+ and Vol-, then plug in USB
python3 preloader2bootloader.py capture

# Step 2: Write WDT registers and warm-reset into Fastboot
python3 preloader2bootloader.py reset
```

### 3. Common options

```bash
# Read-only probe (no register writes, no reset) — safe for initial testing on new devices
python3 preloader2bootloader.py reset --dry-run

# Specify a local mtkclient directory and a target Fastboot serial
python3 preloader2bootloader.py --mtkclient-path /path/to/mtkclient reset -s <YOUR_SERIAL>

# Exit immediately after triggering warm reset without polling fastboot
python3 preloader2bootloader.py reset --no-fastboot-poll
```

---

## How It Works

MediaTek Preloader and LK pass reboot targets (normal, recovery, bootloader/fastboot) across warm resets using the TOPRGU watchdog's **non-reset registers (`WDT_NONRST_REG` / `WDT_NONRST_REG2`)**.

Using `mt6878-oplus` as an example:

1. Handshake and park in Preloader via `mtkclient` (or reconnect to an already-parked CDC session).
2. Read `WDT_MODE (0x1C00A000)` and `WDT_NONRST_REG (0x1C00A024)`.
3. Kick the watchdog and program warm-reset + Fastboot flags:
   - `WDT_RESTART (0x1C00A008) = 0x1971`
   - `WDT_MODE = (orig & ~0x58) | 0x22000004`
   - `WDT_NONRST_REG = (orig & ~0x080007FF) | 0x0000200C` (clears stale crash flags and sets low 4 bits to `0xC`)
4. Read back `WDT_NONRST_REG` and verify `(val & 0xF) == 0xC`; abort without resetting if verification fails.
5. Write `0x1209` to `WDT_SWRST (0x1C00A014)` to trigger a warm reset, then poll `fastboot devices`.

---

## Porting to Other MediaTek Devices

You can override register addresses and bitmasks directly from the CLI without modifying the source:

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

How to find your device's values:

1. **`--wdt-base`**: Search the vendor kernel DTS for `mediatek,mtXXXX-wdt` or `toprgu` and read its `reg` base address (common addresses include `0x10007000`, `0x1C00A000`, `0x10000000`).
2. **`--wdt-nonrst-offset` and boot-mode bits**:
   - Search vendor kernel sources for `reboot-mode`, `syscon-reboot-mode`, `WDT_NONRST_REG`, or `mediatek,boot-mode.h`;
   - Or inspect `WDT_NONRST_REG` / `WDT_NONRST_REG2` right before `reboot bootloader` on a rooted device and cross-check against LK.
3. Always run with `--dry-run` first to verify `capture` and register reads before attempting a real reset.

PRs adding hardware-verified profiles are welcome.

---

## License

Because this script imports and depends on [mtkclient](https://github.com/bkerler/mtkclient) (GPL-3.0), this project is licensed under the **GNU General Public License v3.0 or later (GPL-3.0-or-later)**. See [LICENSE](LICENSE).
