"""Build a zero-install, single-file portable archive (`dist/bacnet-tools.pyz`).

Requires only Python 3.11+ on the target machine and no administrator privileges.
Optionally bundle a Windows embeddable Python ZIP (`--embed-python`) into a
ready-to-run folder for machines that do not even have Python installed.
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
import zipapp
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build_zipapp(out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "pkg"
        shutil.copytree(
            ROOT / "src" / "bacnet_tools",
            stage / "bacnet_tools",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        zipapp.create_archive(
            stage,
            target=out_path,
            main="bacnet_tools.cli:main",
            compressed=True,
        )
    return out_path


def build_embedded_bundle(pyz_path: Path, embed_zip: Path, out_dir: Path) -> Path:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(embed_zip) as zf:
        zf.extractall(out_dir)
    shutil.copy2(pyz_path, out_dir / "bacnet-tools.pyz")
    (out_dir / "BACnetTools.bat").write_text(
        "@echo off\r\n"
        "cd /d \"%~dp0\"\r\n"
        "\"%~dp0python.exe\" \"%~dp0bacnet-tools.pyz\" ui --open\r\n"
        "if errorlevel 1 pause\r\n",
        encoding="utf-8",
    )
    return out_dir


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", default=str(ROOT / "dist" / "bacnet-tools.pyz"))
    p.add_argument("--embed-python", metavar="ZIP", help="optional Windows embeddable Python ZIP to bundle")
    p.add_argument("--bundle-dir", default=str(ROOT / "dist" / "BACnetTools-Portable"))
    args = p.parse_args(argv)

    pyz = build_zipapp(Path(args.out))
    print(f"Built portable archive: {pyz} ({pyz.stat().st_size // 1024} KB)")
    if args.embed_python:
        bundle = build_embedded_bundle(pyz, Path(args.embed_python), Path(args.bundle_dir))
        print(f"Built zero-install bundle: {bundle}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
