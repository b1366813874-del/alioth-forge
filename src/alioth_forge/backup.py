"""Versioned stock & patched boot.img backup manager with SHA-256 verification."""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from alioth_forge.bootimg import sha256_file
from alioth_forge.exceptions import BackupError


@dataclass(slots=True)
class BackupRecord:
    """Persistent manifest describing a single backup snapshot."""

    backup_dir: Path
    timestamp: str
    device_codename: str
    build_version: str
    active_slot: str
    stock_boot_path: Path
    stock_sha256: str
    patched_boot_path: Path | None = None
    patched_sha256: str | None = None
    magisk_source: str | None = None

    def to_manifest(self) -> dict[str, str | None]:
        data = asdict(self)
        data["backup_dir"] = str(self.backup_dir)
        data["stock_boot_path"] = str(self.stock_boot_path)
        data["patched_boot_path"] = (
            str(self.patched_boot_path) if self.patched_boot_path is not None else None
        )
        return data

    @classmethod
    def from_manifest(cls, manifest_path: Path) -> BackupRecord:
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BackupError(f"无法读取备份清单 {manifest_path}: {exc}") from exc

        backup_dir = manifest_path.parent
        stock_path = Path(raw["stock_boot_path"])
        if not stock_path.is_absolute():
            stock_path = backup_dir / stock_path
        patched_raw = raw.get("patched_boot_path")
        patched_path: Path | None = None
        if patched_raw:
            patched_path = Path(patched_raw)
            if not patched_path.is_absolute():
                patched_path = backup_dir / patched_path

        return cls(
            backup_dir=backup_dir,
            timestamp=str(raw.get("timestamp") or ""),
            device_codename=str(raw.get("device_codename") or "unknown"),
            build_version=str(raw.get("build_version") or "unknown"),
            active_slot=str(raw.get("active_slot") or ""),
            stock_boot_path=stock_path,
            stock_sha256=str(raw.get("stock_sha256") or ""),
            patched_boot_path=patched_path,
            patched_sha256=raw.get("patched_sha256"),
            magisk_source=raw.get("magisk_source"),
        )


class BackupManager:
    """Stores and verifies stock boot image backups under a root directory."""

    def __init__(self, backup_root: Path) -> None:
        self.backup_root = backup_root.expanduser().resolve()

    def _write_manifest(self, record: BackupRecord) -> None:
        manifest_path = record.backup_dir / "manifest.json"
        data = record.to_manifest()
        # Store relative filenames inside manifest for portability.
        data["stock_boot_path"] = record.stock_boot_path.name
        if record.patched_boot_path is not None:
            data["patched_boot_path"] = record.patched_boot_path.name
        manifest_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def create_backup(
        self,
        stock_boot: Path,
        *,
        device_codename: str,
        build_version: str,
        active_slot: str,
    ) -> BackupRecord:
        if not stock_boot.is_file():
            raise BackupError(f"无法备份，原版 boot 镜像不存在: {stock_boot}")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_codename = "".join(c for c in device_codename if c.isalnum() or c in "-_") or "alioth"
        backup_dir = self.backup_root / f"{timestamp}_{safe_codename}"
        suffix = 1
        while backup_dir.exists():
            backup_dir = self.backup_root / f"{timestamp}_{safe_codename}_{suffix}"
            suffix += 1
        backup_dir.mkdir(parents=True, exist_ok=True)

        stock_copy = backup_dir / "stock_boot.img"
        shutil.copy2(stock_boot, stock_copy)
        digest = sha256_file(stock_copy)

        record = BackupRecord(
            backup_dir=backup_dir,
            timestamp=timestamp,
            device_codename=device_codename or "unknown",
            build_version=build_version or "unknown",
            active_slot=active_slot or "",
            stock_boot_path=stock_copy,
            stock_sha256=digest,
        )
        self._write_manifest(record)
        return record

    def attach_patched(
        self,
        record: BackupRecord,
        patched_boot: Path,
        magisk_source: str,
    ) -> BackupRecord:
        if not patched_boot.is_file():
            raise BackupError(f"修补镜像不存在，无法写入备份目录: {patched_boot}")
        patched_copy = record.backup_dir / "patched_boot.img"
        shutil.copy2(patched_boot, patched_copy)
        record.patched_boot_path = patched_copy
        record.patched_sha256 = sha256_file(patched_copy)
        record.magisk_source = magisk_source
        self._write_manifest(record)
        return record

    def list_backups(self) -> list[BackupRecord]:
        if not self.backup_root.is_dir():
            return []
        records: list[BackupRecord] = []
        for entry in sorted(self.backup_root.iterdir(), reverse=True):
            manifest = entry / "manifest.json"
            if entry.is_dir() and manifest.is_file():
                try:
                    records.append(BackupRecord.from_manifest(manifest))
                except BackupError:
                    continue
        return records

    def get_latest(self) -> BackupRecord | None:
        backups = self.list_backups()
        return backups[0] if backups else None

    def load_backup(self, target: str | Path) -> BackupRecord:
        if str(target).lower() == "latest":
            latest = self.get_latest()
            if latest is None:
                raise BackupError(
                    "尚未找到任何原版 boot.img 备份。",
                    hint=f"备份目录为空: {self.backup_root}。也可使用 --image 指定官方 boot.img。",
                )
            return latest
        path = Path(target).expanduser().resolve()
        if path.is_dir():
            manifest = path / "manifest.json"
        else:
            manifest = path
        if not manifest.is_file():
            raise BackupError(f"找不到指定的备份清单: {manifest}")
        return BackupRecord.from_manifest(manifest)

    def verify_backup(self, record: BackupRecord) -> bool:
        if not record.stock_boot_path.is_file():
            return False
        actual = sha256_file(record.stock_boot_path)
        return actual == record.stock_sha256
