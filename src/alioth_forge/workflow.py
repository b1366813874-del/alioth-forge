"""End-to-end workflows orchestrating doctor, extract, patch, root, flash, and restore."""

from __future__ import annotations

import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from alioth_forge.backup import BackupManager, BackupRecord
from alioth_forge.bootimg import BootImageInfo, inspect_boot_image, sha256_file
from alioth_forge.config import (
    CODENAME_LABELS,
    get_backup_dir,
    get_cache_dir,
    get_tools_dir,
)
from alioth_forge.console import Console
from alioth_forge.device import (
    AdbDeviceInfo,
    ConnectedDevice,
    DeviceManager,
    FastbootDeviceInfo,
    verify_alioth_codename,
    verify_bootloader_unlocked,
)
from alioth_forge.exceptions import (
    AliothError,
    BackupError,
    DeviceGuardError,
    DeviceNotFoundError,
    ToolNotFoundError,
)
from alioth_forge.extractor import extract_boot_image
from alioth_forge.magisk import (
    PatchOptions,
    download_magisk_apk,
    fetch_latest_magisk_release,
    install_magisk_apk,
    patch_boot_via_adb,
    patch_boot_via_app,
)
from alioth_forge.runner import CommandRunner
from alioth_forge.tools import download_platform_tools, find_platform_tools, get_tool_version


@dataclass(slots=True)
class AppContext:
    """Shared runtime services passed across workflows and the interactive wizard."""

    console: Console
    runner: CommandRunner
    tools_dir: Path | None = None
    serial: str | None = None
    force_device: bool = False
    check_boot_size: bool = True

    def make_device_manager(self) -> DeviceManager:
        tools = find_platform_tools(self.tools_dir)
        return DeviceManager(
            tools.adb,
            tools.fastboot,
            self.runner,
            serial=self.serial,
        )

    def make_backup_manager(self) -> BackupManager:
        return BackupManager(get_backup_dir())


def _resolve_magisk_apk(
    ctx: AppContext,
    magisk_apk: Path | None,
    magisk_version: str | None,
) -> tuple[Path, str]:
    """Return (local_apk_path, display_label) from explicit path or GitHub Releases."""
    if magisk_apk is not None:
        resolved = magisk_apk.expanduser().resolve()
        if not resolved.is_file():
            raise AliothError(f"指定的 Magisk APK 不存在: {resolved}")
        return resolved, resolved.name

    ctx.console.info("正在查询官方 Magisk 最新版本 (topjohnwu/Magisk)...")
    release = fetch_latest_magisk_release(version=magisk_version)
    ctx.console.info(f"目标版本: {release.version_name} ({release.apk_name})")
    apk_path = download_magisk_apk(release, get_cache_dir())
    ctx.console.ok(f"Magisk APK 已就绪: {apk_path}")
    return apk_path, release.tag


def _resolve_slot_target(slot_choice: str, detected_slot: str) -> str:
    choice = slot_choice.strip().lower()
    if choice == "active":
        return detected_slot or "a"
    if choice in ("a", "b", "both"):
        return choice
    return detected_slot or "a"


def _report_codename(ctx: AppContext, codename: str) -> None:
    is_primary = verify_alioth_codename(codename, force=ctx.force_device)
    if is_primary:
        ctx.console.ok(f"机型校验通过: {codename} ({CODENAME_LABELS['alioth']})")
    elif codename.lower() == "aliothin":
        ctx.console.info(f"检测到同源兼容机型: {codename} ({CODENAME_LABELS['aliothin']})")
    else:
        ctx.console.warn(f"已通过 --force-device 强制忽略机型校验: {codename}")


def _ensure_bootloader_fastboot(
    ctx: AppContext,
    device_mgr: DeviceManager,
    serial: str,
    *,
    timeout: float = 60.0,
    poll_interval: float = 1.5,
) -> tuple[ConnectedDevice, FastbootDeviceInfo]:
    """Intercept userspace fastbootd and poll until bootloader fastboot is ready."""
    fb_info = device_mgr.get_fastboot_info(serial)
    if not ctx.runner.dry_run and fb_info.is_userspace:
        ctx.console.warn(
            "检测到设备当前处于用户态 Fastbootd (is-userspace=yes)，"
            "即将自动切换回底层 Bootloader Fastboot..."
        )
        device_mgr.fastboot_reboot_bootloader(serial)
        deadline = time.monotonic() + timeout
        # Brief initial backoff so USB can tear down the dying fastbootd gadget.
        time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                conn = device_mgr.wait_for_fastboot(
                    serial=serial,
                    timeout=remaining,
                    poll_interval=poll_interval,
                )
            except DeviceNotFoundError:
                break
            fb_info = device_mgr.get_fastboot_info(conn.serial)
            has_response = bool(
                fb_info.product
                or fb_info.current_slot
                or fb_info.unlocked is not None
                or fb_info.has_slot_boot is not None
            )
            if not fb_info.is_userspace and has_response:
                return conn, fb_info
            time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))
        raise DeviceNotFoundError(
            "自动切回 Bootloader Fastboot 失败，设备仍处于 Fastbootd 或未重新连接。",
            hint="请手动长按「电源键 + 音量减」进入底层 Fastboot（兔子/FASTBOOT 界面）后重试。",
        )
    return ConnectedDevice(serial=serial, mode="fastboot"), fb_info


def _check_boot_image_compatibility(
    ctx: AppContext,
    adb_info: AdbDeviceInfo,
    boot_info: BootImageInfo,
) -> bool:
    """Compare boot.img OS version & security patch against running Android system."""
    mismatches: list[str] = []

    img_ver = boot_info.os_version_str.strip()
    dev_ver = adb_info.android_version.strip()
    if img_ver and img_ver != "unknown" and dev_ver and dev_ver != "unknown":
        img_major = img_ver.split(".", 1)[0]
        dev_major = dev_ver.split(".", 1)[0]
        if img_major != dev_major:
            mismatches.append(
                f"Android 主版本不一致: boot.img={img_ver} vs 设备当前={dev_ver}"
            )

    img_patch = boot_info.os_patch_level.strip()[:7]
    dev_patch = adb_info.security_patch.strip()[:7]
    patch_re = re.compile(r"^\d{4}-\d{2}$")
    if patch_re.match(img_patch) and patch_re.match(dev_patch) and img_patch != dev_patch:
        mismatches.append(
            f"安全补丁月份不一致: boot.img={img_patch} vs 设备当前={dev_patch}"
        )

    if not mismatches:
        return True

    ctx.console.warn(
        "警告：检测到 boot.img 与当前设备系统版本存在差异，强行刷入可能导致卡开机/变砖！"
    )
    for item in mismatches:
        ctx.console.warn(f"  - {item}")
    return ctx.console.confirm(
        "boot.img 与设备当前系统版本不一致，仍要强行继续吗?",
        default=False,
    )


def run_tools(ctx: AppContext, *, download: bool = False) -> int:
    """Display platform-tools status, optionally download them, and list caches/backups."""
    ctx.console.banner()
    if download:
        ctx.console.info("正在下载官方 Google Platform-Tools...")
        if ctx.runner.dry_run:
            ctx.console.info(f"[DRY-RUN] 将下载解压到 {get_tools_dir().parent}")
        else:
            last_pct = -1

            def _progress(done: int, total: int) -> None:
                nonlocal last_pct
                if total <= 0:
                    return
                pct = int(done * 100 / total)
                if pct >= last_pct + 20 or pct == 100:
                    last_pct = pct
                    ctx.console.info(f"下载进度: {pct}% ({done // 1024} / {total // 1024} KiB)")

            tools = download_platform_tools(progress_cb=_progress)
            ctx.console.ok(f"adb: {tools.adb}")
            ctx.console.ok(f"fastboot: {tools.fastboot}")

    tools = find_platform_tools(ctx.tools_dir)
    rows: list[tuple[str, str]] = []
    if tools.adb:
        rows.append(("adb", f"{tools.adb} ({get_tool_version(tools.adb, ctx.runner)})"))
    else:
        rows.append(("adb", "未找到（可执行 `alioth-forge tools --download`）"))
    if tools.fastboot:
        rows.append(
            ("fastboot", f"{tools.fastboot} ({get_tool_version(tools.fastboot, ctx.runner)})")
        )
    else:
        rows.append(("fastboot", "未找到（可执行 `alioth-forge tools --download`）"))
    rows.append(("托管工具目录", str(get_tools_dir())))
    rows.append(("APK 缓存目录", str(get_cache_dir())))
    rows.append(("备份目录", str(get_backup_dir())))
    ctx.console.kv_table("工具与缓存状态", rows)

    cache_dir = get_cache_dir()
    apks = sorted(cache_dir.glob("*.apk")) if cache_dir.is_dir() else []
    if apks:
        ctx.console.kv_table(
            "已缓存的 Magisk APK",
            [(p.name, f"{p.stat().st_size // 1024} KiB") for p in apks],
        )

    backups = ctx.make_backup_manager().list_backups()
    if backups:
        ctx.console.kv_table(
            "历史备份",
            [
                (
                    b.timestamp,
                    f"{b.device_codename} | {b.build_version} | slot={b.active_slot or '?'} | "
                    f"sha256={b.stock_sha256[:12]}...",
                )
                for b in backups[:10]
            ],
        )
    return 0


def run_doctor(ctx: AppContext) -> int:
    """Inspect host tools, USB connection, Redmi K40 identity, and bootloader status."""
    ctx.console.banner()
    tools = find_platform_tools(ctx.tools_dir)
    checklist: list[tuple[str, str]] = []

    checklist.append(("adb 工具", f"PASS ({tools.adb})" if tools.adb else "FAIL (未找到 adb)"))
    checklist.append(
        (
            "fastboot 工具",
            f"PASS ({tools.fastboot})" if tools.fastboot else "FAIL (未找到 fastboot)",
        )
    )

    if not tools.adb and not tools.fastboot:
        ctx.console.kv_table("环境预检", checklist)
        ctx.console.warn("请运行 `alioth-forge tools --download` 自动安装官方 platform-tools。")
        return 1

    device_mgr = ctx.make_device_manager()
    try:
        conn = device_mgr.detect_device()
    except AliothError as exc:
        checklist.append(("设备连接", f"WARN ({exc.message})"))
        ctx.console.kv_table("环境预检", checklist)
        if exc.hint:
            ctx.console.info(exc.hint)
        return 0 if ctx.runner.dry_run else 1

    if conn.mode == "adb":
        info = device_mgr.get_adb_info(conn.serial)
        sys_label = info.miui_or_hyperos or "AOSP"
        rows = [
            ("连接模式", "ADB (Android 系统)"),
            ("序列号", info.serial),
            ("机型 / 代号", f"{info.model} / {info.device or 'unknown'}"),
            (
                "系统版本",
                f"{sys_label} | Android {info.android_version} (API {info.api_level})",
            ),
            ("安全补丁", info.security_patch or "unknown"),
            ("内部版本号", info.build_incremental or "unknown"),
            ("内核版本", info.kernel or "unknown"),
            ("CPU 架构", info.abi),
            ("当前活动槽位", info.active_slot or "unknown"),
            (
                "Bootloader",
                "已解锁"
                if info.bootloader_locked is False
                else ("已锁定" if info.bootloader_locked is True else "未知"),
            ),
            ("Verified Boot", info.verified_boot_state or "unknown"),
            ("Magisk App", "已安装" if info.magisk_installed else "未安装"),
            ("su 权限", "已获取 Root" if info.has_su else "未 Root"),
        ]
        ctx.console.kv_table("设备信息", rows)
        try:
            _report_codename(ctx, info.device)
            checklist.append(("机型匹配", "PASS"))
        except DeviceGuardError as exc:
            checklist.append(("机型匹配", f"FAIL ({exc.message})"))

        if info.bootloader_locked is False:
            checklist.append(("Bootloader 状态", "PASS (已解锁)"))
        elif info.bootloader_locked is True:
            checklist.append(("Bootloader 状态", "FAIL (未解锁)"))
        else:
            checklist.append(("Bootloader 状态", "WARN (未能读取，将在 Fastboot 复核)"))
    elif conn.mode == "fastboot":
        fb = device_mgr.get_fastboot_info(conn.serial)
        ab_status = (
            "是" if fb.has_slot_boot else ("否" if fb.has_slot_boot is False else "未知")
        )
        rows = [
            ("连接模式", "Fastbootd (用户态)" if fb.is_userspace else "Fastboot (Bootloader)"),
            ("序列号", fb.serial),
            ("产品代号", fb.product or "unknown"),
            (
                "Bootloader",
                "已解锁" if fb.unlocked is True else ("已锁定" if fb.unlocked is False else "未知"),
            ),
            ("当前活动槽位", fb.current_slot or "unknown"),
            ("boot 分区 A/B", ab_status),
        ]
        ctx.console.kv_table("Fastboot 设备信息", rows)
        if fb.is_userspace:
            checklist.append(
                ("Fastboot 模式", "WARN (当前处于用户态 Fastbootd，刷入前需切回 Bootloader)")
            )
        try:
            _report_codename(ctx, fb.product)
            checklist.append(("机型匹配", "PASS"))
        except DeviceGuardError as exc:
            checklist.append(("机型匹配", f"FAIL ({exc.message})"))
        checklist.append(
            (
                "Bootloader 状态",
                "PASS (已解锁)"
                if fb.unlocked is True
                else ("FAIL (未解锁)" if fb.unlocked is False else "WARN (未知)"),
            )
        )
    else:
        checklist.append(("设备模式", f"WARN (当前处于 {conn.mode})"))

    ctx.console.kv_table("环境预检汇总", checklist)
    return 0


def run_extract(ctx: AppContext, source: Path, output: Path) -> int:
    """Extract and inspect boot.img from a ROM archive or image."""
    ctx.console.banner()
    ctx.console.info(f"正在解析并提取 boot.img: {source}")
    result = extract_boot_image(source, output, check_size=ctx.check_boot_size)
    info = result.boot_info
    ctx.console.ok(f"提取成功 ({result.source_kind}) -> {result.output_path}")
    ctx.console.kv_table(
        "boot.img 信息",
        [
            ("文件路径", str(info.path)),
            ("文件大小", f"{info.size:,} bytes ({info.size / (1024 * 1024):.2f} MiB)"),
            ("Header 版本", f"v{info.header_version}"),
            ("Kernel 大小", f"{info.kernel_size:,} bytes"),
            ("Ramdisk 大小", f"{info.ramdisk_size:,} bytes"),
            ("Page 大小", f"{info.page_size} bytes"),
            ("Android / 安全补丁", f"{info.os_version_str} / {info.os_patch_level}"),
            ("SHA-256", info.sha256),
        ],
    )
    return 0


def run_patch(
    ctx: AppContext,
    source: Path,
    output: Path,
    *,
    magisk_apk: Path | None = None,
    magisk_version: str | None = None,
    method: str = "adb",
    options: PatchOptions | None = None,
) -> int:
    """Extract boot.img (if needed) and patch it with Magisk via ADB or Magisk App."""
    ctx.console.banner()
    device_mgr = ctx.make_device_manager()
    conn = device_mgr.detect_device()
    if conn.mode != "adb":
        raise DeviceNotFoundError(
            f"自动修补需要设备处于 ADB 开机模式（当前为 {conn.mode}）。",
            hint="请先重启手机进入 Android 系统并开启 USB 调试。",
        )

    adb_info = device_mgr.get_adb_info(conn.serial)
    _report_codename(ctx, adb_info.device)

    with tempfile.TemporaryDirectory(prefix="alioth_extract_") as tmp:
        stock_boot = Path(tmp) / "stock_boot.img"
        extraction = extract_boot_image(source, stock_boot, check_size=ctx.check_boot_size)
        sha_short = extraction.boot_info.sha256[:16]
        ctx.console.ok(f"已准备原版 boot.img ({extraction.source_kind}, SHA-256: {sha_short}...)")

        if not _check_boot_image_compatibility(ctx, adb_info, extraction.boot_info):
            ctx.console.warn("已取消修补。")
            return 0

        apk_path, label = _resolve_magisk_apk(ctx, magisk_apk, magisk_version)
        ctx.console.info(f"开始使用 Magisk ({label}, method={method}) 修补 boot.img...")
        if method == "app":
            patched = patch_boot_via_app(
                device_mgr,
                conn.serial,
                extraction.output_path,
                apk_path,
                output,
                ctx.console,
                check_size=ctx.check_boot_size,
            )
        else:
            patched = patch_boot_via_adb(
                device_mgr,
                conn.serial,
                extraction.output_path,
                apk_path,
                output,
                options=options,
                abi=adb_info.abi or "arm64-v8a",
                check_size=ctx.check_boot_size,
            )

    ctx.console.ok(f"修补完成: {patched}")
    if not ctx.runner.dry_run and patched.is_file():
        ctx.console.info(f"修补镜像 SHA-256: {sha256_file(patched)}")
    return 0


def run_root(
    ctx: AppContext,
    source: Path,
    *,
    magisk_apk: Path | None = None,
    magisk_version: str | None = None,
    method: str = "adb",
    slot_choice: str = "active",
    test_boot: bool = False,
    skip_app_install: bool = False,
    patch_options: PatchOptions | None = None,
) -> int:
    """Execute the full 7-step automated safe root pipeline for Redmi K40."""
    ctx.console.banner()
    total_steps = 7

    # Step 1: Preflight
    ctx.console.step(1, total_steps, "环境与设备预检")
    tools = find_platform_tools(ctx.tools_dir)
    if not tools.complete:
        raise ToolNotFoundError(
            "未检测到完整的 adb / fastboot 工具。",
            hint="请先运行 `alioth-forge tools --download` 自动下载官方 platform-tools。",
        )

    device_mgr = ctx.make_device_manager()
    conn = device_mgr.detect_device()
    if conn.mode != "adb":
        raise DeviceNotFoundError(
            f"一键自动 Root 需在 Android 系统开机 (ADB) 模式下启动（当前为 {conn.mode}）。",
            hint="若你已提前修补好镜像，可直接使用 `alioth-forge flash <patched.img>`。",
        )

    adb_info = device_mgr.get_adb_info(conn.serial)
    ctx.console.kv_table(
        "目标设备",
        [
            ("序列号", adb_info.serial),
            ("机型 / 代号", f"{adb_info.model} / {adb_info.device}"),
            ("系统", f"{adb_info.miui_or_hyperos or 'AOSP'} (Android {adb_info.android_version})"),
            ("安全补丁", adb_info.security_patch or "unknown"),
            ("内部版本", adb_info.build_incremental or "unknown"),
            ("当前槽位", adb_info.active_slot or "unknown"),
        ],
    )
    _report_codename(ctx, adb_info.device)
    adb_unlocked = None if adb_info.bootloader_locked is None else not adb_info.bootloader_locked
    verify_bootloader_unlocked(adb_unlocked, context="adb")
    if adb_info.bootloader_locked is False:
        ctx.console.ok("Bootloader 状态: 已解锁")
    else:
        ctx.console.warn("ADB 未返回解锁状态，将在 Fastboot 阶段二次严格校验。")

    if adb_info.has_su:
        ctx.console.warn("检测到设备当前已具有 su/Root 权限，继续操作将更新 boot 镜像。")

    with tempfile.TemporaryDirectory(prefix="alioth_root_") as tmp:
        work_dir = Path(tmp)
        stock_boot = work_dir / "stock_boot.img"
        patched_boot = work_dir / "magisk_patched.img"

        # Step 2: Extract & Backup
        ctx.console.step(2, total_steps, "提取并备份原版 boot.img")
        extraction = extract_boot_image(source, stock_boot, check_size=ctx.check_boot_size)
        ctx.console.ok(
            f"提取完成 ({extraction.source_kind}) | header v{extraction.boot_info.header_version} "
            f"| SHA-256: {extraction.boot_info.sha256[:16]}..."
        )
        if not _check_boot_image_compatibility(ctx, adb_info, extraction.boot_info):
            ctx.console.warn("已取消操作。")
            return 0

        backup_record: BackupRecord | None = None
        if ctx.runner.dry_run:
            ctx.console.info("[DRY-RUN] 将把原版 boot.img 备份至 ~/.alioth-forge/backups/")
        else:
            backup_record = ctx.make_backup_manager().create_backup(
                stock_boot,
                device_codename=adb_info.device or "alioth",
                build_version=adb_info.build_incremental or adb_info.miui_or_hyperos or "unknown",
                active_slot=adb_info.active_slot,
            )
            ctx.console.ok(f"原版镜像已安全备份至: {backup_record.stock_boot_path}")

        # Step 3: Magisk APK & Manager installation
        ctx.console.step(3, total_steps, "准备 Magisk 并安装管理器")
        apk_path, magisk_label = _resolve_magisk_apk(ctx, magisk_apk, magisk_version)
        if not skip_app_install and method == "adb":
            ctx.console.info("正在安装/更新 Magisk Manager APK...")
            install_magisk_apk(device_mgr, conn.serial, apk_path)
            ctx.console.ok("Magisk Manager 已就绪")
        elif skip_app_install:
            ctx.console.info("已跳过安装 Magisk Manager APK (--skip-app-install)")

        # Step 4: Auto-Patch boot.img
        ctx.console.step(4, total_steps, f"修补 boot.img (方式: {method})")
        if method == "app":
            patch_boot_via_app(
                device_mgr,
                conn.serial,
                stock_boot,
                apk_path,
                patched_boot,
                ctx.console,
                skip_app_install=skip_app_install,
                check_size=ctx.check_boot_size,
            )
        else:
            patch_boot_via_adb(
                device_mgr,
                conn.serial,
                stock_boot,
                apk_path,
                patched_boot,
                options=patch_options,
                abi=adb_info.abi or "arm64-v8a",
                check_size=ctx.check_boot_size,
            )
        if backup_record is not None and not ctx.runner.dry_run:
            backup_record = ctx.make_backup_manager().attach_patched(
                backup_record, patched_boot, magisk_label
            )
            flash_image_path = backup_record.patched_boot_path or patched_boot
        else:
            flash_image_path = patched_boot
        ctx.console.ok(f"boot.img 修补完成: {flash_image_path}")

        # Step 5: Reboot to Fastboot & Re-verify
        ctx.console.step(5, total_steps, "重启至 Fastboot 并二次安全校验")
        action_desc = (
            "临时启动测试 (不写入分区)"
            if test_boot
            else f"刷入 boot 镜像 (槽位策略: {slot_choice})"
        )
        confirm_msg = f"即将重启手机进入 Fastboot 并执行: {action_desc}，是否继续?"
        if not ctx.console.confirm(confirm_msg, default=True):
            ctx.console.warn("用户取消操作。修补镜像已保存在备份目录中。")
            return 0

        device_mgr.reboot_to_bootloader(conn.serial)
        fb_conn = device_mgr.wait_for_fastboot(serial=conn.serial, timeout=60)
        fb_conn, fb_info = _ensure_bootloader_fastboot(ctx, device_mgr, fb_conn.serial)
        if not ctx.runner.dry_run:
            _report_codename(ctx, fb_info.product)
            verify_bootloader_unlocked(
                fb_info.unlocked, context="fastboot", console=ctx.console
            )
        ctx.console.ok(
            f"Fastboot 就绪: product={fb_info.product or 'alioth'}, "
            f"slot={fb_info.current_slot or adb_info.active_slot or 'a'}"
        )

        # Step 6: Test Boot or Flash
        ctx.console.step(
            6,
            total_steps,
            "临时引导测试 (fastboot boot)" if test_boot else "刷入修补后的 boot 镜像",
        )
        if test_boot:
            device_mgr.fastboot_boot(fb_conn.serial, flash_image_path)
            ctx.console.ok("已发送临时引导指令，重启后将自动恢复原版系统。")
        else:
            target_slot = _resolve_slot_target(
                slot_choice,
                fb_info.current_slot or adb_info.active_slot,
            )
            if fb_info.has_slot_boot is False:
                target_slot = ""
            partitions = device_mgr.fastboot_flash_boot(
                fb_conn.serial, flash_image_path, target_slot
            )
            ctx.console.ok(f"已成功刷入分区: {', '.join(partitions)}")
            device_mgr.fastboot_reboot(fb_conn.serial)

        # Step 7: Post-Root Verification
        ctx.console.step(7, total_steps, "等待系统启动并验证结果")
        booted = device_mgr.wait_for_adb_boot_complete(conn.serial, timeout=180)
        if booted:
            post = device_mgr.get_adb_info(conn.serial)
            if post.has_su:
                ctx.console.ok("检测到 su 可用！Redmi K40 Root 已生效。")
            else:
                ctx.console.ok("系统已重启完成。")
                ctx.console.info("请打开手机上的 Magisk App，按提示完成环境修复并授权重启。")
        else:
            ctx.console.warn("等待开机超时，请观察手机是否正常进入桌面。")
            if backup_record is not None:
                ctx.console.info(
                    f"如遇异常卡开机，可进入 Fastboot 后运行: "
                    f"alioth-forge restore --backup \"{backup_record.backup_dir}\""
                )

    ctx.console.kv_table(
        "后续建议",
        [
            ("打开 Magisk", "首次打开可能提示「需要修复环境」，点击确认自动重启即可"),
            ("开启 Zygisk", "Magisk 设置 → 开启 Zygisk（如需使用模块框架）"),
            ("安全提醒", "切勿在已 Root 状态下回锁 Bootloader，避免变砖"),
            ("一键救砖还原", "alioth-forge restore --backup latest"),
        ],
    )
    return 0


def run_flash(
    ctx: AppContext,
    image: Path,
    *,
    slot_choice: str = "active",
    test_boot: bool = False,
) -> int:
    """Flash or temporarily boot a pre-patched boot image in Fastboot mode."""
    ctx.console.banner()
    image = image.expanduser().resolve()
    info = inspect_boot_image(image, check_size=ctx.check_boot_size)
    ctx.console.kv_table(
        "待刷入镜像",
        [
            ("路径", str(info.path)),
            ("大小", f"{info.size / (1024 * 1024):.2f} MiB"),
            ("Header", f"v{info.header_version}"),
            ("SHA-256", info.sha256),
        ],
    )

    device_mgr = ctx.make_device_manager()
    conn = device_mgr.detect_device()
    if conn.mode == "adb":
        adb_info = device_mgr.get_adb_info(conn.serial)
        _report_codename(ctx, adb_info.device)
        adb_unlocked = (
            None if adb_info.bootloader_locked is None else not adb_info.bootloader_locked
        )
        verify_bootloader_unlocked(adb_unlocked, context="adb")
        if not ctx.console.confirm("设备当前在 ADB 模式，是否自动重启到 Fastboot?", default=True):
            return 0
        device_mgr.reboot_to_bootloader(conn.serial)
        conn = device_mgr.wait_for_fastboot(serial=conn.serial, timeout=60)
    elif conn.mode != "fastboot":
        raise DeviceNotFoundError(f"当前设备模式不支持刷入: {conn.mode}")

    conn, fb_info = _ensure_bootloader_fastboot(ctx, device_mgr, conn.serial)
    if not ctx.runner.dry_run:
        _report_codename(ctx, fb_info.product)
        verify_bootloader_unlocked(fb_info.unlocked, context="fastboot", console=ctx.console)

    if test_boot:
        if not ctx.console.confirm("确认执行临时启动 (fastboot boot)?", default=True):
            return 0
        device_mgr.fastboot_boot(conn.serial, image)
        ctx.console.ok("临时启动命令已执行。")
        return 0

    target_slot = _resolve_slot_target(slot_choice, fb_info.current_slot)
    if fb_info.has_slot_boot is False:
        target_slot = ""
    slot_display = f"boot_{target_slot}" if target_slot in ("a", "b") else (
        "boot_a + boot_b" if target_slot == "both" else "boot"
    )
    if not ctx.console.confirm(f"确认将镜像永久刷入分区 [{slot_display}]?", default=False):
        ctx.console.warn("已取消刷入。")
        return 0

    partitions = device_mgr.fastboot_flash_boot(conn.serial, image, target_slot)
    ctx.console.ok(f"已刷入分区: {', '.join(partitions)}")
    if ctx.console.confirm("是否立即重启手机?", default=True):
        device_mgr.fastboot_reboot(conn.serial)
    return 0


def run_restore(
    ctx: AppContext,
    *,
    backup_target: str | None = None,
    image_path: Path | None = None,
    slot_choice: str = "active",
) -> int:
    """Restore a verified stock boot.img from backup or an explicit file."""
    ctx.console.banner()
    if image_path is not None:
        stock_img = image_path.expanduser().resolve()
        info = inspect_boot_image(stock_img, check_size=ctx.check_boot_size)
        ctx.console.ok(f"已校验指定原版镜像 (SHA-256: {info.sha256[:16]}...)")
        suggested_slot = ""
    else:
        backup_mgr = ctx.make_backup_manager()
        record = backup_mgr.load_backup(backup_target or "latest")
        if not backup_mgr.verify_backup(record):
            raise BackupError(
                f"备份文件校验失败（SHA-256 不匹配或文件缺失）: {record.stock_boot_path}",
                hint="请勿刷入已损坏的备份，可改用 --image 指定官方原版 boot.img。",
            )
        stock_img = record.stock_boot_path
        suggested_slot = record.active_slot
        ctx.console.ok(
            f"备份校验通过: {record.timestamp} ({record.device_codename} | "
            f"SHA-256: {record.stock_sha256[:16]}...)"
        )

    device_mgr = ctx.make_device_manager()
    conn = device_mgr.detect_device()
    if conn.mode == "adb":
        adb_info = device_mgr.get_adb_info(conn.serial)
        _report_codename(ctx, adb_info.device)
        restore_prompt = "设备当前在 ADB 模式，是否重启至 Fastboot 以还原原版 boot?"
        if not ctx.console.confirm(restore_prompt, default=True):
            return 0
        device_mgr.reboot_to_bootloader(conn.serial)
        conn = device_mgr.wait_for_fastboot(serial=conn.serial, timeout=60)
    elif conn.mode != "fastboot":
        raise DeviceNotFoundError(f"当前设备模式不支持还原: {conn.mode}")

    conn, fb_info = _ensure_bootloader_fastboot(ctx, device_mgr, conn.serial)
    if not ctx.runner.dry_run:
        _report_codename(ctx, fb_info.product)
        verify_bootloader_unlocked(fb_info.unlocked, context="fastboot", console=ctx.console)

    target_slot = _resolve_slot_target(slot_choice, fb_info.current_slot or suggested_slot)
    if fb_info.has_slot_boot is False:
        target_slot = ""

    if not ctx.console.confirm(
        f"确认还原原版 boot 镜像到槽位 [{target_slot or 'boot'}]?", default=True
    ):
        ctx.console.warn("已取消还原。")
        return 0

    partitions = device_mgr.fastboot_flash_boot(conn.serial, stock_img, target_slot)
    ctx.console.ok(f"已还原原版镜像至分区: {', '.join(partitions)}")
    if ctx.console.confirm("是否立即重启手机?", default=True):
        device_mgr.fastboot_reboot(conn.serial)
    return 0
