"""Tests for BackupManager and end-to-end doctor/patch/root/flash/restore workflows."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from helpers import (
    build_synthetic_magisk_apk,
    make_adb_info_stdout,
    make_boot_image,
    pack_os_version,
)

from alioth_forge.backup import BackupManager
from alioth_forge.console import Console
from alioth_forge.exceptions import DeviceNotFoundError
from alioth_forge.magisk import PatchOptions
from alioth_forge.runner import CommandResult, CommandRunner
from alioth_forge.workflow import (
    AppContext,
    _ensure_bootloader_fastboot,
    run_doctor,
    run_flash,
    run_patch,
    run_restore,
    run_root,
)


def test_backup_manager_create_attach_and_verify(tmp_path: Path) -> None:
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, kernel_size=11))
    patched = tmp_path / "patched.img"
    patched.write_bytes(make_boot_image(header_version=3, kernel_size=22))

    mgr = BackupManager(tmp_path / "backups")
    rec = mgr.create_backup(
        stock,
        device_codename="alioth",
        build_version="OS1.0.2.0.TKHCNXM",
        active_slot="a",
    )
    assert mgr.verify_backup(rec) is True
    assert mgr.get_latest() is not None

    rec = mgr.attach_patched(rec, patched, "v31.1")
    assert rec.patched_boot_path is not None and rec.patched_boot_path.is_file()
    assert rec.magisk_source == "v31.1"

    rec.stock_boot_path.write_bytes(b"corrupted")
    assert mgr.verify_backup(rec) is False


def _make_fake_tools(base: Path) -> Path:
    tools = base / "platform-tools"
    tools.mkdir(parents=True, exist_ok=True)
    suffix = ".exe" if os.name == "nt" else ""
    for name in ("adb", "fastboot"):
        exe = tools / f"{name}{suffix}"
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        if os.name != "nt":
            exe.chmod(0o755)
    return tools


def _is_adb(arg0: str) -> bool:
    return Path(arg0).stem.lower() == "adb"


def test_run_root_mocked_full_pipeline_fastbootd_and_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("alioth_forge.workflow.time.sleep", lambda _: None)
    tools_dir = _make_fake_tools(tmp_path)
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, kernel_size=100))
    patched_bytes = make_boot_image(header_version=3, kernel_size=200)
    apk = build_synthetic_magisk_apk(tmp_path / "Magisk-v31.1.apk", modern_v31=True)

    commands: list[list[str]] = []
    state = {"phase": "adb", "userspace_once": True}

    class FakeRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            commands.append(list(args))
            cmd = " ".join(args)
            if _is_adb(args[0]):
                if args[1:3] == ["devices", "-l"]:
                    adb_out = (
                        "List of devices attached\nK40SER\tdevice\n"
                        if state["phase"] in ("adb", "post")
                        else "List of devices attached\n"
                    )
                    return CommandResult(list(args), 0, adb_out, "")
                if "printf 'model=%s" in cmd:
                    su_val = "/system/bin/su" if state["phase"] == "post" else ""
                    return CommandResult(
                        list(args),
                        0,
                        make_adb_info_stdout(su_path=su_val),
                        "",
                    )
                if "getprop sys.boot_completed" in cmd:
                    return CommandResult(list(args), 0, "1\n", "")
                if "pull" in args:
                    Path(args[-1]).write_bytes(patched_bytes)
                if "reboot bootloader" in cmd:
                    state["phase"] = "fastboot"
            else:
                if args[1:] == ["devices"]:
                    fb_out = (
                        "OTHER\tfastboot\nK40SER\tfastboot\n"
                        if state["phase"] == "fastboot"
                        else ""
                    )
                    return CommandResult(list(args), 0, fb_out, "")
                if "getvar is-userspace" in cmd:
                    val = "yes" if state["userspace_once"] else "no"
                    return CommandResult(list(args), 0, "", f"is-userspace: {val}\n")
                if args[-2:] == ["reboot", "bootloader"]:
                    state["userspace_once"] = False
                    return CommandResult(list(args), 0, "", "")
                if "getvar product" in cmd:
                    return CommandResult(list(args), 0, "", "product: alioth\n")
                if "getvar unlocked" in cmd:
                    return CommandResult(list(args), 0, "", "unlocked: yes\n")
                if "getvar current-slot" in cmd:
                    return CommandResult(list(args), 0, "", "current-slot: a\n")
                if "getvar has-slot:boot" in cmd:
                    return CommandResult(list(args), 0, "", "has-slot:boot: yes\n")
                if args[-1] == "reboot":
                    state["phase"] = "post"
            return CommandResult(list(args), 0, "", "")

    stream = io.StringIO()
    ctx = AppContext(
        console=Console(stream=stream, auto_yes=True, no_color=True),
        runner=FakeRunner(),
        tools_dir=tools_dir,
        check_boot_size=False,
    )

    rc = run_root(
        ctx,
        stock,
        magisk_apk=apk,
        slot_choice="both",
        patch_options=PatchOptions(),
    )
    assert rc == 0
    out_text = stream.getvalue()
    assert "Fastbootd" in out_text
    assert "Root 已生效" in out_text
    assert any("reboot bootloader" in " ".join(c) and not _is_adb(c[0]) for c in commands)
    assert any("-s K40SER flash boot_a" in " ".join(c) for c in commands)
    assert any("-s K40SER flash boot_b" in " ".join(c) for c in commands)

    # Restore latest backup with fastbootd interception exercised again.
    commands.clear()
    state["userspace_once"] = True
    rc_restore = run_restore(ctx, backup_target="latest", slot_choice="active")
    assert rc_restore == 0
    assert any("reboot bootloader" in " ".join(c) and not _is_adb(c[0]) for c in commands)
    assert any("-s K40SER flash boot_a" in " ".join(c) for c in commands)


def test_run_root_test_boot_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    tools_dir = _make_fake_tools(tmp_path)
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3))
    apk = build_synthetic_magisk_apk(tmp_path / "Magisk-v31.1.apk", modern_v31=True)

    stream = io.StringIO()
    console = Console(stream=stream, auto_yes=True, no_color=True)

    class DryStubRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            if allow_in_dry_run:
                if _is_adb(args[0]) and args[1:3] == ["devices", "-l"]:
                    return CommandResult(
                        list(args), 0, "List of devices attached\nK40\tdevice\n", ""
                    )
                if "printf 'model=%s" in " ".join(args):
                    return CommandResult(list(args), 0, make_adb_info_stdout(), "")
                return CommandResult(list(args), 0, "", "")
            return super().run(args, timeout=timeout, check=check, allow_in_dry_run=False)

    ctx = AppContext(
        console=console,
        runner=DryStubRunner(dry_run=True, logger=console.info),
        tools_dir=tools_dir,
        check_boot_size=False,
    )
    rc = run_root(ctx, stock, magisk_apk=apk, test_boot=True)
    assert rc == 0
    text = stream.getvalue()
    assert "[DRY-RUN]" in text
    assert "fastboot" in text and "boot" in text


def test_run_doctor_adb_and_fastbootd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    tools_dir = _make_fake_tools(tmp_path)

    # Missing tools case
    monkeypatch.setattr("shutil.which", lambda _: None)
    stream_missing = io.StringIO()
    ctx_missing = AppContext(
        console=Console(stream=stream_missing, no_color=True),
        runner=CommandRunner(),
        tools_dir=tmp_path / "empty_tools",
    )
    assert run_doctor(ctx_missing) == 1
    assert "未找到" in stream_missing.getvalue()

    # ADB mode showing security_patch
    class AdbDoctorRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            if _is_adb(args[0]) and args[1:3] == ["devices", "-l"]:
                return CommandResult(list(args), 0, "List of devices attached\nK40\tdevice\n", "")
            if _is_adb(args[0]) and "printf 'model=%s" in " ".join(args):
                return CommandResult(
                    list(args), 0, make_adb_info_stdout(security_patch="2025-11-05"), ""
                )
            return CommandResult(list(args), 0, "", "")

    stream_adb = io.StringIO()
    ctx_adb = AppContext(
        console=Console(stream=stream_adb, no_color=True),
        runner=AdbDoctorRunner(),
        tools_dir=tools_dir,
    )
    assert run_doctor(ctx_adb) == 0
    assert "2025-11-05" in stream_adb.getvalue()
    assert "安全补丁" in stream_adb.getvalue()

    # Fastbootd warning case
    class FastbootdRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            cmd = " ".join(args)
            if _is_adb(args[0]):
                return CommandResult(list(args), 0, "List of devices attached\n", "")
            if args[1:] == ["devices"]:
                return CommandResult(list(args), 0, "K40\tfastboot\n", "")
            if "getvar product" in cmd:
                return CommandResult(list(args), 0, "", "product: alioth\n")
            if "getvar unlocked" in cmd:
                return CommandResult(list(args), 0, "", "unlocked: yes\n")
            if "getvar is-userspace" in cmd:
                return CommandResult(list(args), 0, "", "is-userspace: yes\n")
            return CommandResult(list(args), 0, "", "")

    stream_fb = io.StringIO()
    ctx_fb = AppContext(
        console=Console(stream=stream_fb, no_color=True),
        runner=FastbootdRunner(),
        tools_dir=tools_dir,
    )
    assert run_doctor(ctx_fb) == 0
    assert "Fastbootd" in stream_fb.getvalue()


def test_run_flash_fastbootd_and_unlocked_none_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("alioth_forge.workflow.time.sleep", lambda _: None)
    tools_dir = _make_fake_tools(tmp_path)
    img = tmp_path / "patched.img"
    img.write_bytes(make_boot_image(header_version=3))

    state = {"userspace": True}
    calls: list[list[str]] = []

    class FlashRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            calls.append(list(args))
            cmd = " ".join(args)
            if _is_adb(args[0]):
                return CommandResult(list(args), 0, "List of devices attached\n", "")
            if args[1:] == ["devices"]:
                return CommandResult(list(args), 0, "K40\tfastboot\n", "")
            if "getvar is-userspace" in cmd:
                val = "yes" if state["userspace"] else "no"
                return CommandResult(list(args), 0, "", f"is-userspace: {val}\n")
            if args[-2:] == ["reboot", "bootloader"]:
                state["userspace"] = False
                return CommandResult(list(args), 0, "", "")
            if "getvar product" in cmd:
                return CommandResult(list(args), 0, "", "product: alioth\n")
            if "getvar unlocked" in cmd:
                return CommandResult(list(args), 0, "", "")  # unknown!
            if "getvar current-slot" in cmd:
                return CommandResult(list(args), 0, "", "current-slot: b\n")
            if "getvar has-slot:boot" in cmd:
                return CommandResult(list(args), 0, "", "has-slot:boot: yes\n")
            return CommandResult(list(args), 0, "", "")

    answers = iter(["y", "y", "n"])  # confirm unknown BL, confirm flash, skip reboot
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    stream = io.StringIO()
    ctx = AppContext(
        console=Console(stream=stream, no_color=True),
        runner=FlashRunner(),
        tools_dir=tools_dir,
        check_boot_size=False,
    )
    assert run_flash(ctx, img, slot_choice="active") == 0
    out_text = stream.getvalue()
    assert "Bootloader 状态未知" in out_text or "无法在 Fastboot 阶段确认" in out_text
    assert any("reboot bootloader" in " ".join(c) for c in calls)
    assert any("flash boot_b" in " ".join(c) for c in calls)


def test_run_patch_and_root_warn_on_os_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    tools_dir = _make_fake_tools(tmp_path)
    # boot.img says Android 12 / 2023-01 while device runs Android 13 / 2025-11.
    stock = tmp_path / "mismatch.img"
    stock.write_bytes(
        make_boot_image(
            header_version=3,
            os_version_raw=pack_os_version(12, 0, 0, 2023, 1),
        )
    )
    apk = build_synthetic_magisk_apk(tmp_path / "Magisk-v31.1.apk", modern_v31=True)

    class MismatchRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            if _is_adb(args[0]) and args[1:3] == ["devices", "-l"]:
                return CommandResult(list(args), 0, "List of devices attached\nK40\tdevice\n", "")
            if _is_adb(args[0]) and "printf 'model=%s" in " ".join(args):
                return CommandResult(
                    list(args),
                    0,
                    make_adb_info_stdout(android_version="13", security_patch="2025-11-01"),
                    "",
                )
            return CommandResult(list(args), 0, "", "")

    monkeypatch.setattr("builtins.input", lambda _: "n")

    # run_patch aborts safely on user decline
    stream_patch = io.StringIO()
    ctx_patch = AppContext(
        console=Console(stream=stream_patch, no_color=True),
        runner=MismatchRunner(),
        tools_dir=tools_dir,
        check_boot_size=False,
    )
    out_img = tmp_path / "out.img"
    assert run_patch(ctx_patch, stock, out_img, magisk_apk=apk) == 0
    assert not out_img.exists()
    out_text = stream_patch.getvalue()
    assert "Android 主版本不一致" in out_text
    assert "安全补丁月份不一致" in out_text
    assert "已取消修补" in out_text

    # run_root aborts safely on user decline
    stream_root = io.StringIO()
    ctx_root = AppContext(
        console=Console(stream=stream_root, no_color=True),
        runner=MismatchRunner(),
        tools_dir=tools_dir,
        check_boot_size=False,
    )
    assert run_root(ctx_root, stock, magisk_apk=apk) == 0
    assert "Android 主版本不一致" in stream_root.getvalue()
    assert "已取消操作" in stream_root.getvalue()


def test_run_root_method_app_skip_app_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALIOTH_FORGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("builtins.input", lambda _: "")
    tools_dir = _make_fake_tools(tmp_path)
    stock = tmp_path / "stock.img"
    stock.write_bytes(make_boot_image(header_version=3, kernel_size=100))
    patched_bytes = make_boot_image(header_version=3, kernel_size=250)
    apk = tmp_path / "Magisk.apk"
    apk.write_bytes(b"apk")

    commands: list[list[str]] = []
    state = {"phase": "adb", "ls_count": 0}

    class AppRootRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            commands.append(list(args))
            cmd = " ".join(args)
            if _is_adb(args[0]):
                if args[1:3] == ["devices", "-l"]:
                    out = (
                        "List of devices attached\nK40SER\tdevice\n"
                        if state["phase"] in ("adb", "post")
                        else "List of devices attached\n"
                    )
                    return CommandResult(list(args), 0, out, "")
                if "printf 'model=%s" in cmd:
                    su_val = "/system/bin/su" if state["phase"] == "post" else ""
                    return CommandResult(list(args), 0, make_adb_info_stdout(su_path=su_val), "")
                if "ls -1t" in cmd:
                    state["ls_count"] += 1
                    if state["ls_count"] == 1:
                        return CommandResult(list(args), 0, "", "")
                    return CommandResult(
                        list(args), 0, "/sdcard/Download/magisk_patched_app.img\n", ""
                    )
                if "pull" in args:
                    Path(args[-1]).write_bytes(patched_bytes)
                if "reboot bootloader" in cmd:
                    state["phase"] = "fastboot"
                if "getprop sys.boot_completed" in cmd:
                    return CommandResult(list(args), 0, "1\n", "")
            else:
                if args[1:] == ["devices"]:
                    fb_out = "K40SER\tfastboot\n" if state["phase"] == "fastboot" else ""
                    return CommandResult(list(args), 0, fb_out, "")
                if "getvar is-userspace" in cmd:
                    return CommandResult(list(args), 0, "", "is-userspace: no\n")
                if "getvar product" in cmd:
                    return CommandResult(list(args), 0, "", "product: alioth\n")
                if "getvar unlocked" in cmd:
                    return CommandResult(list(args), 0, "", "unlocked: yes\n")
                if "getvar current-slot" in cmd:
                    return CommandResult(list(args), 0, "", "current-slot: a\n")
                if "getvar has-slot:boot" in cmd:
                    return CommandResult(list(args), 0, "", "has-slot:boot: yes\n")
                if args[-1] == "reboot":
                    state["phase"] = "post"
            return CommandResult(list(args), 0, "", "")

    stream = io.StringIO()
    ctx = AppContext(
        console=Console(stream=stream, auto_yes=True, no_color=True),
        runner=AppRootRunner(),
        tools_dir=tools_dir,
        check_boot_size=False,
    )
    rc = run_root(ctx, stock, magisk_apk=apk, method="app", skip_app_install=True)
    assert rc == 0
    assert not any("install" in c for c in commands)
    assert "Root 已生效" in stream.getvalue()


def test_ensure_bootloader_fastboot_retries_stale_fastbootd_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools_dir = _make_fake_tools(tmp_path)
    monkeypatch.setattr("alioth_forge.workflow.time.sleep", lambda _: None)

    # Sequence of getvar responses after initial is-userspace: yes:
    # 1) stale fastbootd (yes)
    # 2) stale fastbootd (yes)
    # 3) transient empty response mid-USB-disconnect
    # 4) real bootloader fastboot (no + product: alioth)
    seq = iter(
        [
            {"is-userspace": "yes", "product": "alioth"},
            {"is-userspace": "yes", "product": "alioth"},
            {"is-userspace": "yes", "product": "alioth"},
            {"is-userspace": "", "product": ""},
            {"is-userspace": "no", "product": "alioth", "unlocked": "yes"},
        ]
    )
    current: dict[str, str] = {}

    class FlakyFastbootRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            nonlocal current
            cmd = " ".join(args)
            if args[1:] == ["devices"]:
                return CommandResult(list(args), 0, "K40\tfastboot\n", "")
            if "getvar product" in cmd:
                current = next(seq)
                val = current.get("product", "")
                return CommandResult(list(args), 0, "", f"product: {val}\n" if val else "")
            if "getvar is-userspace" in cmd:
                val = current.get("is-userspace", "")
                return CommandResult(list(args), 0, "", f"is-userspace: {val}\n" if val else "")
            if "getvar unlocked" in cmd:
                val = current.get("unlocked", "")
                return CommandResult(list(args), 0, "", f"unlocked: {val}\n" if val else "")
            return CommandResult(list(args), 0, "", "")

    ctx = AppContext(
        console=Console(stream=io.StringIO(), no_color=True),
        runner=FlakyFastbootRunner(),
        tools_dir=tools_dir,
    )
    conn, fb_info = _ensure_bootloader_fastboot(
        ctx, ctx.make_device_manager(), "K40", timeout=5.0, poll_interval=0.01
    )
    assert conn.serial == "K40"
    assert fb_info.is_userspace is False
    assert fb_info.product == "alioth"

    class StuckFastbootdRunner(CommandRunner):
        def run(self, args, *, timeout=120, check=True, allow_in_dry_run=False):
            cmd = " ".join(args)
            if args[1:] == ["devices"]:
                return CommandResult(list(args), 0, "K40\tfastboot\n", "")
            if "getvar is-userspace" in cmd:
                return CommandResult(list(args), 0, "", "is-userspace: yes\n")
            if "getvar product" in cmd:
                return CommandResult(list(args), 0, "", "product: alioth\n")
            return CommandResult(list(args), 0, "", "")

    ctx_stuck = AppContext(
        console=Console(stream=io.StringIO(), no_color=True),
        runner=StuckFastbootdRunner(),
        tools_dir=tools_dir,
    )
    with pytest.raises(DeviceNotFoundError, match="自动切回 Bootloader Fastboot 失败"):
        _ensure_bootloader_fastboot(
            ctx_stuck, ctx_stuck.make_device_manager(), "K40", timeout=0.05, poll_interval=0.01
        )
