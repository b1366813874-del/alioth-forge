"""PyInstaller entry point for standalone alioth-forge executables."""

from __future__ import annotations

from alioth_forge.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
