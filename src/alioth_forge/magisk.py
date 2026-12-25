"""Magisk release discovery, APK unpacking, and automated boot.img patching."""

from __future__ import annotations

import json
import os
import posixpath
import shlex
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from alioth_forge.bootimg import inspect_boot_image, sha256_file
from alioth_forge.config import (
    DEVICE_DOWNLOAD_DIR,
    MAGISK_RELEASES_LATEST_API,
    MAGISK_RELEASES_TAG_API,
    REMOTE_WORK_DIR,
)
from alioth_forge.console import Console
from alioth_forge.device import DeviceManager
from alioth_forge.exceptions import CommandExecutionError, MagiskError


@dataclass(slots=True)
class MagiskRelease:
    """Metadata describing an official topjohnwu/Magisk release APK."""

    tag: str
    version_name: str
    apk_name: str
    download_url: str


@dataclass(slots=True)
class PatchOptions:
    """Environment flags passed to Magisk's boot_patch.sh."""

    keep_verity: bool = True
    keep_forceencrypt: bool = True
    patch_vbmeta_flag: bool = False
    recovery_mode: bool = False
    preinit_device: str = ""

    def to_env_assignments(self) -> list[str]:
        """Build shell environment assignments for boot_patch.sh."""
        envs = [
            "BOOTMODE=true",
            f"KEEPVERITY={'true' if self.keep_verity else 'false'}",
            f"KEEPFORCEENCRYPT={'true' if self.keep_forceencrypt else 'false'}",
            f"PATCHVBMETAFLAG={'true' if self.patch_vbmeta_flag else 'false'}",
            f"RECOVERYMODE={'true' if self.recovery_mode else 'false'}",
        ]
        if self.preinit_device.strip():
            envs.append(f"PREINITDEVICE={shlex.quote(self.preinit_device.strip())}")
        return envs


def _github_headers(*, accept: str | None = None) -> dict[str, str]:
    headers: dict[str, str] = {"User-Agent": "alioth-forge/1.0"}
    if accept:
        headers["Accept"] = accept
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_latest_magisk_release(version: str | None = None) -> MagiskRelease:
    """Query the official GitHub Releases API for topjohnwu/Magisk."""
    if version:
        tag = version if version.startswith("v") else f"v{version}"
        url = MAGISK_RELEASES_TAG_API.format(tag=tag)
    else:
        url = MAGISK_RELEASES_LATEST_API

    req = urllib.request.Request(
        url,
        headers=_github_headers(accept="application/vnd.github+json"),
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise MagiskError(
                f"请求 GitHub API 受限 (HTTP {exc.code}): {exc.reason}",
                hint=(
                    "可能触发了 GitHub 匿名速率限制。"
                    "请设置环境变量 GITHUB_TOKEN、配置代理/镜像 (HTTPS_PROXY/HTTP_PROXY)，"
                    "或手动下载后使用 --magisk-apk 指定本地 APK。"
                ),
            ) from exc
        raise MagiskError(
            f"无法连接 GitHub 获取 Magisk 版本信息 (HTTP {exc.code}): {exc}",
            hint=(
                "请检查网络连接、代理 (HTTPS_PROXY/HTTP_PROXY) 或 GitHub 镜像，"
                "也可使用 --magisk-apk 指定本地已下载的 Magisk APK。"
            ),
        ) from exc
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        raise MagiskError(
            f"无法连接 GitHub 获取 Magisk 版本信息: {exc}",
            hint=(
                "请检查网络连接、代理 (HTTPS_PROXY/HTTP_PROXY) 或 GitHub 镜像，"
                "也可使用 --magisk-apk 指定本地已下载的 Magisk APK。"
            ),
        ) from exc

    tag = str(payload.get("tag_name") or "")
    name = str(payload.get("name") or tag)
    assets = payload.get("assets") or []

    chosen = None
    for asset in assets:
        asset_name = str(asset.get("name") or "")
        if asset_name.lower().startswith("magisk-") and asset_name.lower().endswith(".apk"):
            chosen = asset
            break
    if chosen is None:
        for asset in assets:
            asset_name = str(asset.get("name") or "")
            if asset_name.lower().endswith(".apk") and "debug" not in asset_name.lower():
                chosen = asset
                break

    if chosen is None:
        raise MagiskError(
            f"Magisk Release '{tag}' 中未找到可用的 APK 资源。",
            hint=(
                "请手动从 https://github.com/topjohnwu/Magisk/releases 下载后"
                "使用 --magisk-apk 指定。"
            ),
        )

    return MagiskRelease(
        tag=tag,
        version_name=name,
        apk_name=str(chosen["name"]),
        download_url=str(chosen["browser_download_url"]),
    )


def download_magisk_apk(release: MagiskRelease, cache_dir: Path) -> Path:
    """Download and cache a Magisk APK if not already present and valid."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / release.apk_name
    if target.is_file():
        if target.stat().st_size > 0 and zipfile.is_zipfile(target):
            return target
        target.unlink(missing_ok=True)

    tmp_path = target.with_suffix(".apk.part")
    req = urllib.request.Request(release.download_url, headers={"User-Agent": "alioth-forge/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, open(tmp_path, "wb") as out:
            shutil.copyfileobj(resp, out, length=256 * 1024)
        if not zipfile.is_zipfile(tmp_path):
            tmp_path.unlink(missing_ok=True)
            raise MagiskError(
                f"下载的 Magisk APK 不是有效的 ZIP/APK 文件: {release.apk_name}",
                hint=(
                    "请检查代理/镜像是否返回了错误页面，"
                    "或手动从官方 Releases 下载后使用 --magisk-apk 指定。"
                ),
            )
        tmp_path.replace(target)
    except MagiskError:
        raise
    except (urllib.error.URLError, OSError) as exc:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise MagiskError(
            f"下载 Magisk APK 失败: {exc}",
            hint=(
                "请检查网络连接、代理 (HTTPS_PROXY/HTTP_PROXY) 或 GitHub 镜像，"
                "也可设置 GITHUB_TOKEN 或使用 --magisk-apk 指定本地 APK。"
            ),
        ) from exc
    return target


def _write_binary(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "wb") as fh:
        fh.write(data)


def unpack_magisk_apk(apk_path: Path, staging_dir: Path, abi: str = "arm64-v8a") -> Path:
    """Extract Magisk patching scripts and native binaries from an APK in binary mode.

    Supports both Magisk v28–v31+ (`libmagisk.so`, `libinit-ld.so`) and
    Magisk v25–v27 (`libmagisk64.so`, `lib/armeabi-v7a/libmagisk.so`).
    """
    if not apk_path.is_file():
        raise MagiskError(f"Magisk APK 文件不存在: {apk_path}")

    staging_dir.mkdir(parents=True, exist_ok=True)
    staging_root = staging_dir.resolve()
    lib_prefix = f"lib/{abi}/"
    has_magisk32 = False

    try:
        with zipfile.ZipFile(apk_path, "r") as zf:
            names = zf.namelist()

            for entry in names:
                norm = posixpath.normpath(entry.replace("\\", "/"))
                if norm.startswith("/") or ".." in norm.split("/"):
                    continue

                if norm.startswith("assets/") and not entry.endswith("/"):
                    rel = norm[len("assets/") :]
                    dest = (staging_root / rel).resolve()
                    if staging_root not in dest.parents:
                        continue
                    _write_binary(dest, zf.read(entry))
                elif norm.startswith(lib_prefix) and norm.endswith(".so"):
                    filename = posixpath.basename(norm)
                    if filename.startswith("lib") and filename.endswith(".so"):
                        stripped = filename[3:-3]
                        if not stripped:
                            continue
                        dest = (staging_root / stripped).resolve()
                        if staging_root not in dest.parents:
                            continue
                        _write_binary(dest, zf.read(entry))
                        if stripped == "magisk32":
                            has_magisk32 = True

            # Fallback for Magisk versions shipping 32-bit binary under armeabi-v7a.
            if not has_magisk32:
                arm32_entry = "lib/armeabi-v7a/libmagisk.so"
                if arm32_entry in names:
                    _write_binary(staging_root / "magisk32", zf.read(arm32_entry))
                else:
                    arm32_legacy = "lib/armeabi-v7a/libmagisk32.so"
                    if arm32_legacy in names:
                        _write_binary(staging_root / "magisk32", zf.read(arm32_legacy))
    except zipfile.BadZipFile as exc:
        raise MagiskError(
            f"无效或损坏的 Magisk APK: {apk_path}",
            hint="请重新下载官方 Magisk APK。",
        ) from exc

    required = ("boot_patch.sh", "util_functions.sh", "magiskboot", "magiskinit")
    missing = [name for name in required if not (staging_root / name).is_file()]
    has_magisk_bin = (staging_root / "magisk").is_file() or (staging_root / "magisk64").is_file()
    if not has_magisk_bin:
        missing.append("magisk (or magisk64)")

    if missing:
        raise MagiskError(
            f"Magisk APK 缺少必要的修补组件: {', '.join(missing)}",
            hint="请确认传入的是官方完整版 Magisk APK（非 stub/伪装版）。",
        )

    return staging_root


def install_magisk_apk(device: DeviceManager, serial: str, apk_path: Path) -> None:
    """Install or update Magisk Manager APK with Xiaomi restriction guidance."""
    try:
        device.adb_cmd(serial, "install", "-r", str(apk_path), timeout=120)
    except CommandExecutionError as exc:
        combined = f"{exc.message}\n{exc.stdout}\n{exc.stderr}"
        if "INSTALL_FAILED_USER_RESTRICTED" in combined:
            raise MagiskError(
                "安装 Magisk Manager APK 被小米系统拦截 (INSTALL_FAILED_USER_RESTRICTED)。",
                hint=(
                    "请在手机「设置 → 更多设置 → 开发者选项」中开启「USB 安装」"
                    "（需插卡并登录小米账号）并在弹窗点击允许；"
                    "或手动在手机安装 Magisk APK 后，附加 --skip-app-install 跳过自动安装重试。"
                ),
            ) from exc
        raise


def patch_boot_via_adb(
    device: DeviceManager,
    serial: str,
    boot_img: Path,
    apk_path: Path,
    output_path: Path,
    options: PatchOptions | None = None,
    *,
    abi: str = "arm64-v8a",
    check_size: bool = True,
) -> Path:
    """Automatically patch boot.img on the device via ADB non-root shell using boot_patch.sh."""
    opts = options or PatchOptions()
    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    stock_sha = sha256_file(boot_img)

    with tempfile.TemporaryDirectory(prefix="alioth_magisk_") as tmp:
        staging = Path(tmp) / "staging"
        unpack_magisk_apk(apk_path, staging, abi=abi)

        try:
            device.adb_cmd(
                serial,
                "shell",
                f"rm -rf {REMOTE_WORK_DIR} && mkdir -p {REMOTE_WORK_DIR}",
            )

            staged_files = sorted(
                (item for item in staging.rglob("*") if item.is_file()),
                key=lambda p: p.relative_to(staging).as_posix(),
            )
            subdirs = sorted(
                {
                    item.relative_to(staging).parent.as_posix()
                    for item in staged_files
                    if item.relative_to(staging).parent != Path(".")
                }
            )
            if subdirs:
                mkdir_targets = " ".join(
                    shlex.quote(f"{REMOTE_WORK_DIR}/{subdir}") for subdir in subdirs
                )
                device.adb_cmd(serial, "shell", f"mkdir -p {mkdir_targets}")

            # Push staged Magisk scripts, binaries, and nested asset directories.
            for item in staged_files:
                rel_posix = item.relative_to(staging).as_posix()
                device.adb_cmd(
                    serial,
                    "push",
                    str(item),
                    f"{REMOTE_WORK_DIR}/{rel_posix}",
                    timeout=60,
                )

            remote_boot = f"{REMOTE_WORK_DIR}/stock_boot.img"
            device.adb_cmd(serial, "push", str(boot_img), remote_boot, timeout=120)

            env_str = " ".join(opts.to_env_assignments())
            shell_cmd = (
                f"cd {REMOTE_WORK_DIR} && "
                f"chmod -R 755 . && "
                f"{env_str} sh ./boot_patch.sh ./stock_boot.img"
            )
            device.adb_cmd(serial, "shell", shell_cmd, timeout=180)

            remote_patched = f"{REMOTE_WORK_DIR}/new-boot.img"
            device.adb_cmd(serial, "pull", remote_patched, str(output_path), timeout=120)
        finally:
            device.adb_cmd(
                serial,
                "shell",
                f"rm -rf {REMOTE_WORK_DIR}",
                check=False,
                timeout=30,
            )

    if device.runner.dry_run:
        return output_path

    inspect_boot_image(output_path, check_size=check_size)
    patched_sha = sha256_file(output_path)
    if patched_sha == stock_sha:
        raise MagiskError(
            "修补后的 boot 镜像与原版 SHA-256 完全相同，修补可能未生效。",
            hint="请尝试改用 --method app 通过手机端 Magisk App 手动修补。",
        )
    return output_path


def _list_remote_patched_files(device: DeviceManager, serial: str) -> set[str]:
    res = device.adb_cmd(
        serial,
        "shell",
        f"ls -1t {DEVICE_DOWNLOAD_DIR}/magisk_patched*.img 2>/dev/null || true",
        check=False,
        timeout=15,
    )
    return {line.strip() for line in res.stdout.splitlines() if line.strip()}


def patch_boot_via_app(
    device: DeviceManager,
    serial: str,
    boot_img: Path,
    apk_path: Path,
    output_path: Path,
    console: Console,
    *,
    skip_app_install: bool = False,
    check_size: bool = True,
) -> Path:
    """Interactive fallback: push boot.img and pull the patched image created by Magisk app."""
    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    remote_stock = f"{DEVICE_DOWNLOAD_DIR}/alioth_stock_boot.img"

    if not skip_app_install:
        console.info("正在安装 Magisk Manager APK...")
        install_magisk_apk(device, serial, apk_path)
    else:
        console.info("已跳过安装 Magisk Manager APK (--skip-app-install)")

    before_files = _list_remote_patched_files(device, serial)

    console.info(f"正在推送原版 boot.img 到 {remote_stock}...")
    device.adb_cmd(serial, "push", str(boot_img), remote_stock, timeout=120)

    if device.runner.dry_run:
        return output_path

    console.info("请在手机上完成以下操作：")
    console.info("  1. 打开 Magisk App，点击「安装」→「选择并修补一个文件」；")
    console.info(f"  2. 选择 {remote_stock} 并等待「All done!」；")
    console.prompt("修补完成后按回车继续检测", default="")

    after_res = device.adb_cmd(
        serial,
        "shell",
        f"ls -1t {DEVICE_DOWNLOAD_DIR}/magisk_patched*.img 2>/dev/null || true",
        check=False,
        timeout=15,
    )
    candidates = [line.strip() for line in after_res.stdout.splitlines() if line.strip()]
    new_files = [path for path in candidates if path not in before_files]

    if not new_files:
        if not candidates:
            raise MagiskError(
                f"在 {DEVICE_DOWNLOAD_DIR} 中未检测到 magisk_patched*.img。",
                hint="请确认 Magisk App 已显示「All done!」后再重试。",
            )
        chosen = candidates[0]
        console.warn(f"未检测到全新文件名，将拉取最新的修补镜像: {chosen}")
    else:
        chosen = new_files[0]

    console.info(f"正在拉取修补镜像: {chosen}")
    device.adb_cmd(serial, "pull", chosen, str(output_path), timeout=120)

    inspect_boot_image(output_path, check_size=check_size)
    return output_path
