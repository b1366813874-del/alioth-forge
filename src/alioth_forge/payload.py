"""Zero-dependency Android OTA payload.bin (CrAU v2) parser and extractor."""

from __future__ import annotations

import bz2
import hashlib
import io
import lzma
import struct
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from alioth_forge.exceptions import PayloadError

PAYLOAD_MAGIC = b"CrAU"
PAYLOAD_VERSION_V2 = 2
HEADER_STRUCT = struct.Struct(">4sQQI")  # magic, file_format_version, manifest_size, meta_sig_size

# InstallOperation.Type values from update_metadata.proto
OP_REPLACE = 0
OP_REPLACE_BZ = 1
OP_ZERO = 6
OP_REPLACE_XZ = 8
OP_ZSTD = 14


@dataclass(slots=True)
class _Extent:
    start_block: int = 0
    num_blocks: int = 0


@dataclass(slots=True)
class _InstallOperation:
    op_type: int = 0
    data_offset: int = 0
    data_length: int = 0
    dst_extents: list[_Extent] = field(default_factory=list)
    data_sha256_hash: bytes | None = None


@dataclass(slots=True)
class _PartitionInfo:
    size: int | None = None
    sha256: bytes | None = None


@dataclass(slots=True)
class _PartitionUpdate:
    name: str = ""
    new_info: _PartitionInfo = field(default_factory=_PartitionInfo)
    operations: list[_InstallOperation] = field(default_factory=list)


@dataclass(slots=True)
class _Manifest:
    block_size: int = 4096
    partitions: list[_PartitionUpdate] = field(default_factory=list)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    """Decode an unsigned base-128 protobuf varint from buf at pos."""
    result = 0
    shift = 0
    length = len(buf)
    while pos < length:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift >= 70:
            raise PayloadError("payload manifest 中存在损坏的 protobuf varint。")
    raise PayloadError("payload manifest 中 protobuf varint 被截断。")


def _iter_fields(buf: bytes) -> list[tuple[int, int, int | bytes]]:
    """Decode a protobuf message buffer into (field_number, wire_type, value) tuples."""
    fields: list[tuple[int, int, int | bytes]] = []
    pos = 0
    length = len(buf)
    while pos < length:
        tag, pos = _read_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:  # varint
            val, pos = _read_varint(buf, pos)
            fields.append((field_num, wire_type, val))
        elif wire_type == 1:  # 64-bit
            if pos + 8 > length:
                raise PayloadError("payload manifest 64-bit 字段被截断。")
            fields.append((field_num, wire_type, buf[pos : pos + 8]))
            pos += 8
        elif wire_type == 2:  # length-delimited
            size, pos = _read_varint(buf, pos)
            if pos + size > length:
                raise PayloadError("payload manifest 变长字段被截断。")
            fields.append((field_num, wire_type, buf[pos : pos + size]))
            pos += size
        elif wire_type == 5:  # 32-bit
            if pos + 4 > length:
                raise PayloadError("payload manifest 32-bit 字段被截断。")
            fields.append((field_num, wire_type, buf[pos : pos + 4]))
            pos += 4
        else:
            raise PayloadError(f"不支持的 protobuf wire type: {wire_type}")
    return fields


def _parse_extent(buf: bytes) -> _Extent:
    ext = _Extent()
    for field_num, wire_type, value in _iter_fields(buf):
        if field_num == 1 and wire_type == 0 and isinstance(value, int):
            ext.start_block = value
        elif field_num == 2 and wire_type == 0 and isinstance(value, int):
            ext.num_blocks = value
    return ext


def _parse_operation(buf: bytes) -> _InstallOperation:
    op = _InstallOperation()
    for field_num, wire_type, value in _iter_fields(buf):
        if field_num == 1 and wire_type == 0 and isinstance(value, int):
            op.op_type = value
        elif field_num == 2 and wire_type == 0 and isinstance(value, int):
            op.data_offset = value
        elif field_num == 3 and wire_type == 0 and isinstance(value, int):
            op.data_length = value
        elif field_num == 6 and wire_type == 2 and isinstance(value, bytes):
            op.dst_extents.append(_parse_extent(value))
        elif field_num == 7 and wire_type == 2 and isinstance(value, bytes):
            op.data_sha256_hash = value
    return op


def _parse_partition_info(buf: bytes) -> _PartitionInfo:
    info = _PartitionInfo()
    for field_num, wire_type, value in _iter_fields(buf):
        if field_num == 1 and wire_type == 0 and isinstance(value, int):
            info.size = value
        elif field_num == 2 and wire_type == 2 and isinstance(value, bytes):
            info.sha256 = value
    return info


def _parse_partition_update(buf: bytes) -> _PartitionUpdate:
    part = _PartitionUpdate()
    for field_num, wire_type, value in _iter_fields(buf):
        if field_num == 1 and wire_type == 2 and isinstance(value, bytes):
            part.name = value.decode("utf-8", errors="replace")
        elif field_num == 7 and wire_type == 2 and isinstance(value, bytes):
            part.new_info = _parse_partition_info(value)
        elif field_num == 8 and wire_type == 2 and isinstance(value, bytes):
            part.operations.append(_parse_operation(value))
    return part


def _parse_manifest(buf: bytes) -> _Manifest:
    manifest = _Manifest()
    for field_num, wire_type, value in _iter_fields(buf):
        if field_num == 3 and wire_type == 0 and isinstance(value, int):
            manifest.block_size = value
        elif field_num == 13 and wire_type == 2 and isinstance(value, bytes):
            manifest.partitions.append(_parse_partition_update(value))
    return manifest


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise PayloadError(f"payload.bin 数据被截断: 期望 {size} 字节，实际读取 {len(data)} 字节。")
    return data


def _read_header_and_manifest(
    stream: BinaryIO,
    *,
    base_offset: int = 0,
) -> tuple[_Manifest, int]:
    """Read the CrAU v2 header and manifest, returning (manifest, data_section_offset)."""
    stream.seek(base_offset)
    header_bytes = _read_exact(stream, HEADER_STRUCT.size)
    magic, version, manifest_size, metadata_sig_size = HEADER_STRUCT.unpack(header_bytes)

    if magic != PAYLOAD_MAGIC:
        raise PayloadError(f"无效的 payload.bin 魔数: {magic!r}（期望 b'CrAU'）。")
    if version != PAYLOAD_VERSION_V2:
        raise PayloadError(
            f"不支持的 payload.bin 格式版本: v{version}",
            hint="目前仅支持 Android OTA CrAU v2 格式。",
        )

    manifest_bytes = _read_exact(stream, manifest_size)
    manifest = _parse_manifest(manifest_bytes)
    data_offset = base_offset + HEADER_STRUCT.size + manifest_size + metadata_sig_size
    return manifest, data_offset


def list_partitions(stream: BinaryIO, *, base_offset: int = 0) -> list[str]:
    """Return the list of partition names stored in a payload.bin stream."""
    manifest, _ = _read_header_and_manifest(stream, base_offset=base_offset)
    return [part.name for part in manifest.partitions]


def _decompress_op_data(op_type: int, raw_data: bytes) -> bytes:
    if op_type == OP_REPLACE:
        return raw_data
    if op_type == OP_REPLACE_BZ:
        return bz2.decompress(raw_data)
    if op_type == OP_REPLACE_XZ:
        return lzma.decompress(raw_data)
    if op_type == OP_ZSTD:
        try:
            import zstandard  # type: ignore[import-not-found]
        except ImportError as exc:
            raise PayloadError(
                "此 payload.bin 使用了 ZSTD 压缩，但当前 Python 环境未安装 zstandard 模块。",
                hint="请运行 `pip install zstandard` 或改用官方 .tgz 线刷包提取 boot.img。",
            ) from exc
        dctx = zstandard.ZstdDecompressor()
        with dctx.stream_reader(io.BytesIO(raw_data)) as reader:
            return reader.read()
    raise PayloadError(
        f"不支持的 payload 操作类型 (type={op_type})，可能是增量 OTA 包。",
        hint=(
            "提取 boot.img 必须使用完整的官方 ROM 全量包"
            "（Full OTA / Fastboot ROM），不支持增量更新包。"
        ),
    )


def extract_partition_from_stream(
    stream: BinaryIO,
    partition_name: str,
    output_path: Path,
    *,
    base_offset: int = 0,
) -> Path:
    """Extract a named partition image from a CrAU v2 payload.bin stream."""
    manifest, data_base = _read_header_and_manifest(stream, base_offset=base_offset)

    target: _PartitionUpdate | None = None
    for part in manifest.partitions:
        if part.name == partition_name:
            target = part
            break

    if target is None:
        available = ", ".join(p.name for p in manifest.partitions) or "(无)"
        raise PayloadError(
            f"payload.bin 中未找到分区 '{partition_name}'。",
            hint=f"可用分区: {available}",
        )

    block_size = manifest.block_size or 4096
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = tempfile.NamedTemporaryFile(
        dir=output_path.parent,
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        delete=False,
    )
    tmp_path = Path(tmp_file.name)

    try:
        with tmp_file as out:
            for op in target.operations:
                if op.op_type == OP_ZERO:
                    zero_chunk = b"\x00" * block_size
                    for ext in op.dst_extents:
                        out.seek(ext.start_block * block_size)
                        for _ in range(ext.num_blocks):
                            out.write(zero_chunk)
                    continue

                if op.op_type not in (OP_REPLACE, OP_REPLACE_BZ, OP_REPLACE_XZ, OP_ZSTD):
                    raise PayloadError(
                        f"分区 '{partition_name}' 包含不支持的 payload 操作 (type={op.op_type})。",
                        hint=(
                            "这通常是增量 OTA 更新包。"
                            "请改用完整全量 ROM 包（Full OTA 或 .tgz 线刷包）。"
                        ),
                    )

                stream.seek(data_base + op.data_offset)
                raw_data = _read_exact(stream, op.data_length)

                if op.data_sha256_hash is not None:
                    actual_op_hash = hashlib.sha256(raw_data).digest()
                    if actual_op_hash != op.data_sha256_hash:
                        raise PayloadError(
                            f"分区 '{partition_name}' 数据块 SHA-256 校验失败。",
                            hint="ROM 压缩包可能下载不完整或已损坏，请重新下载。",
                        )

                decoded = _decompress_op_data(op.op_type, raw_data)
                pos = 0
                for ext in op.dst_extents:
                    length = ext.num_blocks * block_size
                    segment = decoded[pos : pos + length]
                    pos += length
                    out.seek(ext.start_block * block_size)
                    out.write(segment)

            if target.new_info.size is not None:
                out.truncate(target.new_info.size)

            if target.new_info.sha256 is not None:
                out.flush()
                out.seek(0)
                digest = hashlib.sha256()
                while True:
                    chunk = out.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                if digest.digest() != target.new_info.sha256:
                    raise PayloadError(
                        f"提取的分区 '{partition_name}' 整体 SHA-256 校验失败。",
                        hint="请确认 ROM 包完整未损坏。",
                    )

        # File handle is now closed (required on Windows before atomic replace).
        tmp_path.replace(output_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    return output_path


def _zip_stored_data_offset(zip_fh: BinaryIO, info: zipfile.ZipInfo) -> int:
    """Calculate the exact raw byte offset of a ZIP_STORED member's payload data."""
    zip_fh.seek(info.header_offset)
    local_header = _read_exact(zip_fh, 30)
    sig, _, _, _, _, _, _, _, _, fname_len, extra_len = struct.unpack("<4sHHHHHIIIHH", local_header)
    if sig != b"PK\x03\x04":
        raise PayloadError("ZIP 本地文件头签名无效。")
    return info.header_offset + 30 + fname_len + extra_len


def extract_partition_from_zip(
    zip_path: Path,
    partition_name: str,
    output_path: Path,
) -> Path:
    """Extract a partition from payload.bin inside an OTA ZIP archive.

    Uses zero-copy direct offset reads when payload.bin is stored uncompressed
    (standard for Android A/B OTA ZIPs), falling back to a temporary file otherwise.
    """
    with zipfile.ZipFile(zip_path, "r") as zf:
        payload_info: zipfile.ZipInfo | None = None
        for info in zf.infolist():
            basename = PurePosixPath(info.filename.replace("\\", "/")).name.lower()
            if basename == "payload.bin":
                payload_info = info
                break

        if payload_info is None:
            raise PayloadError(f"ZIP 文件中未找到 payload.bin: {zip_path}")

        if payload_info.compress_type == zipfile.ZIP_STORED:
            with open(zip_path, "rb") as raw_fh:
                data_offset = _zip_stored_data_offset(raw_fh, payload_info)
                return extract_partition_from_stream(
                    raw_fh,
                    partition_name,
                    output_path,
                    base_offset=data_offset,
                )

        # Fallback for compressed payload.bin entries.
        with tempfile.TemporaryDirectory(prefix="alioth_payload_") as tmp:
            temp_payload = Path(tmp) / "payload.bin"
            with zf.open(payload_info, "r") as src, open(temp_payload, "wb") as dst:
                while True:
                    chunk = src.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
            with open(temp_payload, "rb") as pf:
                return extract_partition_from_stream(pf, partition_name, output_path)
