"""Custom exception hierarchy for alioth-forge."""

from __future__ import annotations


class AliothError(Exception):
    """Base exception carrying an optional actionable hint for the user."""

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class ToolNotFoundError(AliothError):
    """Raised when adb or fastboot cannot be located."""


class CommandExecutionError(AliothError):
    """Raised when an external subprocess exits with a non-zero status or times out."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stdout: str = "",
        stderr: str = "",
        hint: str | None = None,
    ) -> None:
        super().__init__(message, hint=hint)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class DeviceNotFoundError(AliothError):
    """Raised when no Android device is detected in the required mode."""


class MultipleDevicesError(AliothError):
    """Raised when multiple devices are connected without --serial."""


class DeviceUnauthorizedError(AliothError):
    """Raised when a connected ADB device has not authorized USB debugging."""


class DeviceGuardError(AliothError):
    """Raised when the connected device is not Redmi K40 (alioth / aliothin)."""


class BootloaderLockedError(AliothError):
    """Raised when attempting to root or flash a locked bootloader."""


class BootImageError(AliothError):
    """Raised when a boot image is missing, corrupted, or unsupported."""


class PayloadError(AliothError):
    """Raised when Android OTA payload.bin parsing or extraction fails."""


class MagiskError(AliothError):
    """Raised when fetching, unpacking, or patching with Magisk fails."""


class BackupError(AliothError):
    """Raised when creating, locating, or verifying a boot image backup fails."""
