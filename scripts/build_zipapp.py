"""Build a portable single-file .pyz zipapp (stdlib only).

    python scripts/build_zipapp.py
"""

from __future__ import annotations

import shutil
import tempfile
import zipapp
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_PKG = ROOT / "src" / "bacnet_tools"
OUT_PYZ = ROOT / "dist" / "bacnet-tools.pyz"


def build(out_path: Path = OUT_PYZ) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "app"
        shutil.copytree(
            SRC_PKG,
            stage / "bacnet_tools",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        zipapp.create_archive(
            stage,
            target=out_path,
            interpreter="/usr/bin/env python3",
            main="bacnet_tools.cli:main",
        )
    return out_path


if __name__ == "__main__":
    out = build()
    size_kb = out.stat().st_size / 1024.0
    print(f"built {out} ({size_kb:.1f} KB)")
