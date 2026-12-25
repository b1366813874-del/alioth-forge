"""Unified boot.img extractor for raw images, .tgz Fastboot ROMs, ZIPs, and payload.bin."""

from __future__ import annotations

import shutil
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from alioth_forge.bootimg import BOOT_MAGIC, BootImageInfo, inspect_boot_image
from alioth_forge.config import BOOT_PARTITION_NAME
from alioth_forge.exceptions import BootImageError, PayloadError
from alioth_forge.payload import (
    PAYLOAD_MAGIC,
    extract_partition_from_stream,
    extract_partition_from_zip,
)


@dataclass(slots=True)
class ExtractionResult:
    """Metadata returned after extracting and validating boot.img."""

    source_path: Path
    source_kind: str
    output_path: Path
    boot_info: BootImageInfo


def _is_boot_img_member(name: str) -> int:
    """Return match priority (higher is better; 0 means no match) for a boot.img archive entry."""
    norm = name.replace("\\", "/").lstrip("./")
    lower = norm.lower()
    pure = PurePosixPath(lower)
    # Ignore vendor_boot.img, init_boot.img, etc.
    if pure.name != "boot.img":
        return 0
    if len(pure.parts) >= 2 and pure.parts[-2] == "images":
        return 3
    if len(pure.parts) == 1:
        return 2
    return 1


def _peek_magic(path: Path, size: int = 8) -> bytes:
    with open(path, "rb") as fh:
        return fh.read(size)


def _extract_from_tarball(source: Path, output_path: Path) -> bool:
    """Stream a tarball Fastboot ROM and extract the first matching boot.img immediately."""
    try:
        with tarfile.open(source, mode="r|*") as tf:
            for member in tf:
                if not member.isfile():
                    continue
                if _is_boot_img_member(member.name) == 0:
                    continue
                src_fh = tf.extractfile(member)
                if src_fh is None:
                    continue
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with src_fh, open(output_path, "wb") as dst:
                    shutil.copyfileobj(src_fh, dst, length=1024 * 1024)
                return True
    except (tarfile.TarError, OSError) as exc:
        raise BootImageError(
            f"读取线刷包失败: {source}",
            hint=f"请确认压缩包未损坏（底层错误: {exc}）。",
        ) from exc
    return False


def _extract_from_zip(source: Path, output_path: Path) -> str:
    """Extract boot.img directly from a ZIP or via its embedded payload.bin."""
    try:
        with zipfile.ZipFile(source, "r") as zf:
            best_info: zipfile.ZipInfo | None = None
            best_priority = 0
            has_payload = False

            for info in zf.infolist():
                if info.is_dir():
                    continue
                prio = _is_boot_img_member(info.filename)
                if prio > best_priority:
                    best_priority = prio
                    best_info = info
                if PurePosixPath(info.filename.replace("\\", "/")).name.lower() == "payload.bin":
                    has_payload = True

            if best_info is not None:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(best_info, "r") as src, open(output_path, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                return "zip-boot-img"
    except zipfile.BadZipFile as exc:
        raise BootImageError(
            f"无效或损坏的 ZIP 压缩包: {source}",
            hint="请重新下载官方 ROM 包。",
        ) from exc

    if has_payload:
        try:
            extract_partition_from_zip(source, BOOT_PARTITION_NAME, output_path)
            return "zip-payload"
        except PayloadError as exc:
            raise BootImageError(exc.message, hint=exc.hint) from exc

    raise BootImageError(
        f"ZIP 文件中既未找到 boot.img，也未找到 payload.bin: {source}",
        hint="请确认提供的是 Redmi K40 官方卡刷全量包、线刷包 (.tgz) 或直接的 boot.img。",
    )


def extract_boot_image(
    source: Path,
    output_path: Path,
    *,
    check_size: bool = True,
) -> ExtractionResult:
    """Extract and validate boot.img from any supported ROM/image source."""
    source = source.expanduser().resolve()
    output_path = output_path.expanduser().resolve()

    if not source.is_file():
        raise BootImageError(f"输入文件不存在: {source}")

    magic = _peek_magic(source, 8)
    lower_name = source.name.lower()

    if magic == BOOT_MAGIC or lower_name.endswith(".img"):
        source_kind = "raw-img"
        if source != output_path:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, output_path)
    elif magic[:4] == PAYLOAD_MAGIC or lower_name == "payload.bin":
        source_kind = "payload-bin"
        try:
            with open(source, "rb") as fh:
                extract_partition_from_stream(fh, BOOT_PARTITION_NAME, output_path)
        except PayloadError as exc:
            raise BootImageError(exc.message, hint=exc.hint) from exc
    elif lower_name.endswith((".tgz", ".tar.gz", ".tar", ".tar.xz", ".tar.bz2")):
        source_kind = "fastboot-tgz"
        found = _extract_from_tarball(source, output_path)
        if not found:
            raise BootImageError(
                f"线刷包中未找到 boot.img: {source}",
                hint="请确认这是一个完整的官方 Fastboot 线刷包 (.tgz)。",
            )
    elif lower_name.endswith(".zip") or zipfile.is_zipfile(source):
        source_kind = _extract_from_zip(source, output_path)
    else:
        raise BootImageError(
            f"无法识别的文件格式: {source.name}",
            hint=(
                "支持的格式: boot.img、小米官方线刷包 (.tgz/.tar.gz)、"
                "OTA 全量包 (.zip)、payload.bin。"
            ),
        )

    boot_info = inspect_boot_image(output_path, check_size=check_size)
    return ExtractionResult(
        source_path=source,
        source_kind=source_kind,
        output_path=output_path,
        boot_info=boot_info,
    )
