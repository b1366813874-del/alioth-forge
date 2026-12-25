"""Interactive Chinese guided wizard for non-CLI users."""

from __future__ import annotations

from pathlib import Path

from alioth_forge.exceptions import AliothError
from alioth_forge.magisk import PatchOptions
from alioth_forge.tools import find_platform_tools
from alioth_forge.workflow import (
    AppContext,
    run_doctor,
    run_extract,
    run_flash,
    run_patch,
    run_restore,
    run_root,
    run_tools,
)


def _strip_quotes(raw: str) -> str:
    return raw.strip().strip('"').strip("'")


def _prompt_path(ctx: AppContext, label: str, *, default: str = "") -> Path:
    while True:
        raw = _strip_quotes(ctx.console.prompt(label, default=default))
        if raw:
            return Path(raw)
        ctx.console.warn("路径不能为空，请重新输入。")


def _prompt_choice(
    ctx: AppContext,
    label: str,
    choices: tuple[str, ...],
    *,
    default: str,
) -> str:
    valid = {c.lower() for c in choices}
    options_text = "/".join(choices)
    while True:
        raw = ctx.console.prompt(f"{label} ({options_text})", default=default).strip().lower()
        if raw in valid:
            return raw
        ctx.console.warn(f"无效选项: {raw}，请输入 {options_text}。")


def _prompt_patch_method(ctx: AppContext) -> str:
    return _prompt_choice(
        ctx,
        "修补方式 (adb=自动修补 / app=Magisk App 手动)",
        ("adb", "app"),
        default="adb",
    )


def _prompt_slot(ctx: AppContext) -> str:
    return _prompt_choice(
        ctx,
        "目标槽位",
        ("active", "a", "b", "both"),
        default="active",
    )


def _check_tools_on_startup(ctx: AppContext) -> None:
    tools = find_platform_tools(ctx.tools_dir)
    if tools.complete:
        return
    ctx.console.warn("未检测到完整的 adb / fastboot 工具 (platform-tools)。")
    if ctx.console.confirm("是否现在一键自动下载官方 Google Platform-Tools?", default=True):
        try:
            run_tools(ctx, download=True)
        except AliothError as exc:
            ctx.console.error(exc.message, hint=exc.hint)


def run_wizard(ctx: AppContext) -> int:
    """Display an interactive menu invoking alioth-forge workflows."""
    _check_tools_on_startup(ctx)
    while True:
        ctx.console.banner()
        ctx.console.kv_table(
            "请选择操作",
            [
                ("1", "环境与设备预检 (doctor)"),
                ("2", "一键自动 Root Redmi K40 (root)"),
                ("3", "仅从 ROM 提取 boot.img (extract)"),
                ("4", "仅修补 boot.img，不刷入 (patch)"),
                ("5", "刷入或临时测试 boot.img (flash)"),
                ("6", "还原原版 boot.img 备份 (restore)"),
                ("7", "查看 / 下载 platform-tools 工具 (tools)"),
                ("0", "退出"),
            ],
        )
        choice = ctx.console.prompt("输入序号", default="1")
        try:
            if choice == "0":
                return 0
            if choice == "1":
                run_doctor(ctx)
            elif choice == "2":
                source = _prompt_path(ctx, "输入 ROM (.tgz/.zip/payload.bin) 或 boot.img 路径")
                apk_raw = _strip_quotes(
                    ctx.console.prompt("本地 Magisk APK 路径（留空则自动下载最新版）", default="")
                )
                method = _prompt_patch_method(ctx)
                test_boot = ctx.console.confirm(
                    "是否仅执行临时启动测试（不永久写入分区）?", default=False
                )
                slot_choice = "active" if test_boot else _prompt_slot(ctx)
                run_root(
                    ctx,
                    source,
                    magisk_apk=Path(apk_raw) if apk_raw else None,
                    method=method,
                    slot_choice=slot_choice,
                    test_boot=test_boot,
                    patch_options=PatchOptions(),
                )
            elif choice == "3":
                source = _prompt_path(ctx, "输入 ROM 或 payload.bin 路径")
                out = _prompt_path(ctx, "输出 boot.img 路径", default="boot.img")
                run_extract(ctx, source, out)
            elif choice == "4":
                source = _prompt_path(ctx, "输入 ROM 或 boot.img 路径")
                out = _prompt_path(ctx, "输出修补镜像路径", default="magisk_patched.img")
                apk_raw = _strip_quotes(
                    ctx.console.prompt("本地 Magisk APK 路径（留空则自动下载最新版）", default="")
                )
                method = _prompt_patch_method(ctx)
                run_patch(
                    ctx,
                    source,
                    out,
                    magisk_apk=Path(apk_raw) if apk_raw else None,
                    method=method,
                )
            elif choice == "5":
                image = _prompt_path(ctx, "输入待刷入的 boot.img 路径")
                test_boot = ctx.console.confirm(
                    "是否仅执行临时启动测试 (fastboot boot)?", default=True
                )
                slot_choice = "active" if test_boot else _prompt_slot(ctx)
                run_flash(ctx, image, slot_choice=slot_choice, test_boot=test_boot)
            elif choice == "6":
                restore_mode = _prompt_choice(
                    ctx,
                    "还原来源 (backup=历史备份 / image=本地原版镜像)",
                    ("backup", "image"),
                    default="backup",
                )
                backup_target: str | None = None
                image_path: Path | None = None
                if restore_mode == "image":
                    image_path = _prompt_path(ctx, "输入原版 boot.img 路径")
                else:
                    backup_target = ctx.console.prompt(
                        "输入备份目录路径（或 latest 还原最新备份）", default="latest"
                    )
                slot_choice = _prompt_slot(ctx)
                run_restore(
                    ctx,
                    backup_target=backup_target,
                    image_path=image_path,
                    slot_choice=slot_choice,
                )
            elif choice == "7":
                do_dl = ctx.console.confirm(
                    "是否自动下载/更新官方 Google Platform-Tools?", default=False
                )
                run_tools(ctx, download=do_dl)
            else:
                ctx.console.warn(f"无效选项: {choice}")
        except AliothError as exc:
            ctx.console.error(exc.message, hint=exc.hint)

        try:
            input("\n  按回车键返回主菜单...")
        except EOFError:
            return 0
