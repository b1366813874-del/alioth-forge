"""ADB / Fastboot device detection, inspection, safety guards, and flashing."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from alioth_forge.config import CODENAME_LABELS, COMPATIBLE_CODENAMES, MAGISK_PACKAGE_NAME
from alioth_forge.console import Console
from alioth_forge.exceptions import (
    BootloaderLockedError,
    DeviceGuardError,
    DeviceNotFoundError,
    DeviceUnauthorizedError,
    MultipleDevicesError,
    ToolNotFoundError,
)
from alioth_forge.runner import CommandResult, CommandRunner

DeviceMode = Literal["adb", "fastboot", "unauthorized", "recovery", "sideload", "offline"]


@dataclass(slots=True)
class ConnectedDevice:
    """Represents a single USB-connected Android device in ADB or Fastboot mode."""

    serial: str
    mode: DeviceMode
    raw_info: str = ""


@dataclass(slots=True)
class AdbDeviceInfo:
    """System properties gathered from a running Android device via ADB."""

    serial: str
    model: str
    device: str
    product: str
    android_version: str
    api_level: str
    build_incremental: str
    miui_or_hyperos: str
    kernel: str
    abi: str
    active_slot: str
    bootloader_locked: bool | None
    verified_boot_state: str
    magisk_installed: bool
    has_su: bool
    security_patch: str = ""


@dataclass(slots=True)
class FastbootDeviceInfo:
    """Variables gathered from a device in Fastboot mode."""

    serial: str
    product: str
    unlocked: bool | None
    current_slot: str
    has_slot_boot: bool | None
    is_userspace: bool


def normalize_slot(slot: str) -> str:
    """Normalize slot suffix/name ('_a' -> 'a', 'b' -> 'b', unknown -> '')."""
    cleaned = slot.strip().lower().lstrip("_")
    if cleaned in ("a", "b"):
        return cleaned
    return ""


def parse_adb_devices(output: str) -> list[ConnectedDevice]:
    """Parse stdout from `adb devices -l` into ConnectedDevice entries."""
    devices: list[ConnectedDevice] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1].lower()
        raw_info = parts[2] if len(parts) > 2 else ""
        if state == "device":
            mode: DeviceMode = "adb"
        elif state == "unauthorized":
            mode = "unauthorized"
        elif state == "recovery":
            mode = "recovery"
        elif state == "sideload":
            mode = "sideload"
        else:
            mode = "offline"
        devices.append(ConnectedDevice(serial=serial, mode=mode, raw_info=raw_info))
    return devices


def parse_fastboot_devices(output: str) -> list[ConnectedDevice]:
    """Parse stdout/stderr from `fastboot devices` into ConnectedDevice entries."""
    devices: list[ConnectedDevice] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("<") or "waiting for" in line.lower():
            continue
        parts = line.split(None, 1)
        if len(parts) >= 2 and "fastboot" in parts[1].lower():
            devices.append(ConnectedDevice(serial=parts[0], mode="fastboot", raw_info=parts[1]))
    return devices


def parse_fastboot_var(output: str, var_name: str) -> str:
    """Extract a variable value from `fastboot getvar <name>` combined output.

    Handles optional `(bootloader)` prefixes and stderr formatting.
    """
    pattern = re.compile(
        rf"^(?:\(bootloader\)\s*)?{re.escape(var_name)}:\s*(.*)$",
        re.IGNORECASE | re.MULTILINE,
    )
    match = pattern.search(output)
    if not match:
        return ""
    return match.group(1).strip()


def _parse_bool_flag(raw: str) -> bool | None:
    value = raw.strip().lower()
    if value in ("yes", "true", "1"):
        return True
    if value in ("no", "false", "0"):
        return False
    return None


def verify_alioth_codename(codename: str, *, force: bool = False) -> bool:
    """Verify the connected device matches Redmi K40 (alioth) or Mi 11X (aliothin).

    Returns True if exact primary match (`alioth`), False if compatible variant (`aliothin`)
    or forced override. Raises DeviceGuardError otherwise.
    """
    clean = codename.strip().lower()
    if clean == "alioth":
        return True
    if clean in COMPATIBLE_CODENAMES:
        return False
    if force:
        return False
    display = codename or "unknown"
    raise DeviceGuardError(
        f"检测到非 Redmi K40 机型代号: '{display}'（期望 alioth 或 aliothin）。",
        hint=(
            "为防止刷错 boot 镜像变砖，已中止操作。"
            "若确认设备兼容且需强制继续，请附加 --force-device 参数。"
        ),
    )


def verify_bootloader_unlocked(
    unlocked: bool | None,
    *,
    context: str = "fastboot",
    console: Console | None = None,
) -> None:
    """Guard bootloader unlock state; warn and confirm if unknown in Fastboot."""
    if unlocked is False:
        raise BootloaderLockedError(
            f"Bootloader 当前处于锁定状态（检测源: {context}），无法刷入修改后的 boot 镜像。",
            hint=(
                "请先使用小米官方 Mi Unlock 解锁工具完成 Bootloader 解锁：\n"
                "  1. 手机开启「开发者选项」→「设备解锁状态」→ 绑定小米账号并等待解锁周期；\n"
                "  2. 手机进入 Fastboot 模式连接电脑，使用官方解锁工具解锁（会清空数据）；\n"
                "  3. 解锁完成后再重新运行 alioth-forge。"
            ),
        )
    if unlocked is None and context == "fastboot":
        if console is not None:
            console.warn(
                "无法在 Fastboot 阶段确认 Bootloader 解锁状态 (getvar unlocked 返回未知)。"
            )
            confirmed = console.confirm(
                "Bootloader 状态未知，强行继续存在风险，确认设备已解锁并继续?",
                default=False,
            )
            if not confirmed:
                raise BootloaderLockedError(
                    "Fastboot 未能确认 Bootloader 已解锁，已取消操作。",
                    hint="请先在手机确认解锁状态，或执行 fastboot getvar unlocked 核实。",
                )
        else:
            raise BootloaderLockedError(
                "无法在 Fastboot 阶段确认 Bootloader 解锁状态 (getvar unlocked 返回未知)。",
                hint="请在交互模式下确认或执行 fastboot getvar unlocked 核实。",
            )


class DeviceManager:
    """High-level ADB and Fastboot operations for a single Redmi K40 device."""

    def __init__(
        self,
        adb_path: Path | None,
        fastboot_path: Path | None,
        runner: CommandRunner,
        *,
        serial: str | None = None,
    ) -> None:
        self.adb_path = adb_path
        self.fastboot_path = fastboot_path
        self.runner = runner
        self.serial = serial

    def _require_adb(self) -> Path:
        if self.adb_path is None:
            raise ToolNotFoundError(
                "未找到 adb 工具。",
                hint="请运行 `alioth-forge tools --download` 自动下载官方 platform-tools。",
            )
        return self.adb_path

    def _require_fastboot(self) -> Path:
        if self.fastboot_path is None:
            raise ToolNotFoundError(
                "未找到 fastboot 工具。",
                hint="请运行 `alioth-forge tools --download` 自动下载官方 platform-tools。",
            )
        return self.fastboot_path

    def adb_cmd(
        self,
        serial: str | None,
        *args: str,
        timeout: float | None = 120,
        check: bool = True,
        allow_in_dry_run: bool = False,
    ) -> CommandResult:
        adb = self._require_adb()
        cmd = [str(adb)]
        target = serial or self.serial
        if target:
            cmd.extend(["-s", target])
        cmd.extend(args)
        return self.runner.run(
            cmd,
            timeout=timeout,
            check=check,
            allow_in_dry_run=allow_in_dry_run,
        )

    def fastboot_cmd(
        self,
        serial: str | None,
        *args: str,
        timeout: float | None = 120,
        check: bool = True,
        allow_in_dry_run: bool = False,
    ) -> CommandResult:
        fb = self._require_fastboot()
        cmd = [str(fb)]
        target = serial or self.serial
        if target:
            cmd.extend(["-s", target])
        cmd.extend(args)
        return self.runner.run(
            cmd,
            timeout=timeout,
            check=check,
            allow_in_dry_run=allow_in_dry_run,
        )

    def list_adb_devices(self) -> list[ConnectedDevice]:
        if self.adb_path is None:
            return []
        res = self.runner.run(
            [str(self.adb_path), "devices", "-l"],
            check=False,
            allow_in_dry_run=True,
            timeout=15,
        )
        if res.returncode != 0:
            return []
        return parse_adb_devices(res.stdout)

    def list_fastboot_devices(self) -> list[ConnectedDevice]:
        if self.fastboot_path is None:
            return []
        res = self.runner.run(
            [str(self.fastboot_path), "devices"],
            check=False,
            allow_in_dry_run=True,
            timeout=15,
        )
        if res.returncode != 0:
            return []
        return parse_fastboot_devices(res.combined_output)

    def detect_device(self) -> ConnectedDevice:
        """Detect a single connected device across ADB and Fastboot."""
        devices = self.list_adb_devices() + self.list_fastboot_devices()

        if self.serial:
            matches = [d for d in devices if d.serial == self.serial]
            if not matches:
                raise DeviceNotFoundError(
                    f"未检测到指定序列号的设备: {self.serial}",
                    hint="请检查 USB 连接或去掉 --serial 参数重新检测。",
                )
            device = matches[0]
        else:
            if not devices:
                raise DeviceNotFoundError(
                    "未检测到任何已连接的 Android 设备。",
                    hint=(
                        "请确认：\n"
                        "  1. 使用可传输数据的 USB 线直连电脑主板后置口；\n"
                        "  2. 开机状态下已启用「开发者选项 → USB 调试」；\n"
                        "  3. 或长按「电源键 + 音量减」进入 Fastboot 模式。"
                    ),
                )
            if len(devices) > 1:
                listing = ", ".join(f"{d.serial}({d.mode})" for d in devices)
                raise MultipleDevicesError(
                    f"检测到多个已连接设备: {listing}",
                    hint="请拔出多余设备，或使用 --serial <序列号> 指定目标 Redmi K40。",
                )
            device = devices[0]

        if device.mode == "unauthorized":
            raise DeviceUnauthorizedError(
                f"设备 {device.serial} 尚未授权 USB 调试。",
                hint="请解锁手机屏幕，在弹窗中勾选「一律允许使用这台计算机进行调试」并点击「确定」。",
            )
        return device

    def _getprop(self, serial: str, prop: str) -> str:
        res = self.adb_cmd(
            serial,
            "shell",
            "getprop",
            prop,
            check=False,
            allow_in_dry_run=True,
            timeout=15,
        )
        return res.stdout.strip() if res.returncode == 0 else ""

    def get_adb_info(self, serial: str) -> AdbDeviceInfo:
        """Collect system identity, slot, bootloader state, and root status in one shell call."""
        script = (
            "printf 'model=%s\\n' \"$(getprop ro.product.model)\"; "
            "printf 'device=%s\\n' \"$(getprop ro.product.device)\"; "
            "printf 'product=%s\\n' \"$(getprop ro.product.name)\"; "
            "printf 'android_version=%s\\n' \"$(getprop ro.build.version.release)\"; "
            "printf 'api_level=%s\\n' \"$(getprop ro.build.version.sdk)\"; "
            "printf 'security_patch=%s\\n' \"$(getprop ro.build.version.security_patch)\"; "
            "printf 'build_incremental=%s\\n' \"$(getprop ro.build.version.incremental)\"; "
            "printf 'hyperos_ver=%s\\n' \"$(getprop ro.mi.os.version.name)\"; "
            "printf 'miui_ver=%s\\n' \"$(getprop ro.miui.ui.version.name)\"; "
            "printf 'abi=%s\\n' \"$(getprop ro.product.cpu.abi)\"; "
            "printf 'slot_raw=%s\\n' \"$(getprop ro.boot.slot_suffix)\"; "
            "printf 'flash_locked=%s\\n' \"$(getprop ro.boot.flash.locked)\"; "
            "printf 'vb_state=%s\\n' \"$(getprop ro.boot.verifiedbootstate)\"; "
            "printf 'kernel=%s\\n' \"$(uname -r 2>/dev/null || true)\"; "
            f"printf 'magisk_path=%s\\n' \"$(pm path {MAGISK_PACKAGE_NAME} 2>/dev/null "
            "| head -n 1 || true)\"; "
            "printf 'su_path=%s\\n' \"$(which su 2>/dev/null || true)\""
        )
        res = self.adb_cmd(
            serial,
            "shell",
            script,
            check=False,
            allow_in_dry_run=True,
            timeout=20,
        )
        props: dict[str, str] = {}
        if res.returncode == 0:
            for raw_line in res.stdout.splitlines():
                line = raw_line.strip()
                if "=" in line:
                    key, value = line.split("=", 1)
                    props[key.strip()] = value.strip()

        device = props.get("device", "")
        flash_locked_raw = props.get("flash_locked", "")
        if flash_locked_raw == "1":
            bl_locked: bool | None = True
        elif flash_locked_raw == "0":
            bl_locked = False
        else:
            bl_locked = None

        return AdbDeviceInfo(
            serial=serial,
            model=props.get("model") or CODENAME_LABELS.get(device.lower(), "unknown"),
            device=device,
            product=props.get("product", ""),
            android_version=props.get("android_version", ""),
            api_level=props.get("api_level", ""),
            build_incremental=props.get("build_incremental", ""),
            miui_or_hyperos=props.get("hyperos_ver") or props.get("miui_ver", ""),
            kernel=props.get("kernel", ""),
            abi=props.get("abi") or "arm64-v8a",
            active_slot=normalize_slot(props.get("slot_raw", "")),
            bootloader_locked=bl_locked,
            verified_boot_state=props.get("vb_state", ""),
            magisk_installed="package:" in props.get("magisk_path", ""),
            has_su=bool(props.get("su_path", "")),
            security_patch=props.get("security_patch", ""),
        )

    def _getvar(self, serial: str, var_name: str) -> str:
        res = self.fastboot_cmd(
            serial,
            "getvar",
            var_name,
            check=False,
            allow_in_dry_run=True,
            timeout=15,
        )
        return parse_fastboot_var(res.combined_output, var_name)

    def get_fastboot_info(self, serial: str) -> FastbootDeviceInfo:
        """Query key bootloader variables via Fastboot."""
        product = self._getvar(serial, "product")
        unlocked_raw = self._getvar(serial, "unlocked")
        slot_raw = self._getvar(serial, "current-slot")
        has_slot_raw = self._getvar(serial, "has-slot:boot")
        userspace_raw = self._getvar(serial, "is-userspace")

        return FastbootDeviceInfo(
            serial=serial,
            product=product,
            unlocked=_parse_bool_flag(unlocked_raw),
            current_slot=normalize_slot(slot_raw),
            has_slot_boot=_parse_bool_flag(has_slot_raw),
            is_userspace=_parse_bool_flag(userspace_raw) is True,
        )

    def reboot_to_bootloader(self, serial: str) -> None:
        self.adb_cmd(serial, "reboot", "bootloader", timeout=30)

    def fastboot_reboot_bootloader(self, serial: str) -> None:
        """Switch from userspace fastbootd back into bootloader fastboot."""
        self.fastboot_cmd(serial, "reboot", "bootloader", timeout=30)

    def wait_for_fastboot(
        self,
        serial: str | None = None,
        *,
        timeout: float = 60,
        poll_interval: float = 2.0,
    ) -> ConnectedDevice:
        target = serial or self.serial
        if self.runner.dry_run:
            return ConnectedDevice(serial=target or "DRYRUN-SERIAL", mode="fastboot")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            devices = self.list_fastboot_devices()
            if target:
                devices = [d for d in devices if d.serial == target]
            elif len(devices) > 1:
                listing = ", ".join(f"{d.serial}({d.mode})" for d in devices)
                raise MultipleDevicesError(
                    f"检测到多个 Fastboot 设备: {listing}",
                    hint="请拔出多余设备，或使用 --serial <序列号> 指定目标 Redmi K40。",
                )
            if devices:
                return devices[0]
            time.sleep(poll_interval)
        raise DeviceNotFoundError(
            f"等待设备进入 Fastboot 模式超时 ({int(timeout)}s)。",
            hint="请检查 Windows Fastboot 驱动是否已安装，或手动长按「电源键 + 音量减」进入。",
        )

    def wait_for_adb_boot_complete(
        self,
        serial: str | None = None,
        timeout: float = 180,
        poll_interval: float = 3.0,
    ) -> bool:
        if self.runner.dry_run:
            return True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            devices = self.list_adb_devices()
            target = serial or self.serial
            if target:
                devices = [d for d in devices if d.serial == target]
            ready = [d for d in devices if d.mode == "adb"]
            if ready:
                boot_done = self._getprop(ready[0].serial, "sys.boot_completed")
                if boot_done == "1":
                    return True
            time.sleep(poll_interval)
        return False

    def fastboot_boot(self, serial: str, image_path: Path) -> None:
        """Temporarily boot a boot.img in RAM without flashing (safe test mode)."""
        self.fastboot_cmd(serial, "boot", str(image_path), timeout=90)

    def fastboot_flash_boot(
        self,
        serial: str,
        image_path: Path,
        slot: str,
    ) -> list[str]:
        """Flash boot.img to explicit slot(s): 'a', 'b', 'both', or '' (single boot partition)."""
        normalized = slot.strip().lower()
        if normalized == "both":
            targets = ["boot_a", "boot_b"]
        elif normalized in ("a", "b"):
            targets = [f"boot_{normalized}"]
        else:
            targets = ["boot"]

        for partition in targets:
            self.fastboot_cmd(serial, "flash", partition, str(image_path), timeout=120)
        return targets

    def fastboot_reboot(self, serial: str) -> None:
        self.fastboot_cmd(serial, "reboot", timeout=30)
