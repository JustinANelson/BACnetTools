"""Stop site data from being committed to this public repository.

    python scripts/check_site_data.py            check everything git tracks or is about to commit
    git config core.hooksPath .githooks          run it before every commit in this clone

Job files, shared job files, captures, points lists and reports can hold a site's network
addresses and equipment. Files are refused by name and by what is in them, so renaming one
does not help. To also refuse words such as a building's name, list them one per line in
`.site-words` beside this repository's README. Git ignores that file, so the words stay private.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BLOCKED = {
    ".bacjob": "a job file", ".bacsync": "a shared job file", ".bak": "a backup", ".db": "a database", ".sqlite": "a database",
    ".pcap": "a network capture", ".pcapng": "a network capture", ".cap": "a network capture",
    ".csv": "a points list or results", ".tsv": "a points list or results", ".ede": "a points list",
    ".xls": "a spreadsheet", ".xlsx": "a spreadsheet", ".xlsm": "a spreadsheet",
    ".pdf": "a document", ".docx": "a document", ".zip": "an archive", ".gz": "an archive", ".7z": "an archive",
    ".pem": "a key", ".key": "a key", ".pfx": "a key", ".env": "settings that may hold passwords",
}
CONTENTS = {
    b"SQLite format 3\x00": "a job file or other database", b"\x1f\x8b": "a shared job file or other compressed file",
    b"\xd4\xc3\xb2\xa1": "a network capture", b"\xa1\xb2\xc3\xd4": "a network capture",
    b"\x4d\x3c\xb2\xa1": "a network capture", b"\xa1\xb2\x3c\x4d": "a network capture",
    b"\x0a\x0d\x0d\x0a": "a network capture", b"PK\x03\x04": "a spreadsheet or archive", b"%PDF": "a document",
}


REPORT_TITLES = (b"<title>Commissioning report - ", b"<title>BACnetTools Report - ")


def problem(name: str, data: bytes, words: list[str]) -> str | None:
    """Why a file must not be committed, or None."""
    lower = name.lower()
    what = next((what for suffix, what in BLOCKED.items() if lower.endswith(suffix)), None)
    what = what or next((what for start, what in CONTENTS.items() if data.startswith(start)), None)
    if what is None and data.lstrip().startswith(b"<!") and any(t in data for t in REPORT_TITLES):
        what = "a report from a site"
    if what:
        return f"looks like {what}"
    text = f"{lower}\n{data.decode('utf-8', 'replace').lower()}"
    if any(w.lower() in text for w in words):
        return "contains something listed in .site-words"  # not which one, because CI logs are public
    return None


def tracked_files(root: Path = ROOT) -> list[tuple[str, bytes]] | None:
    """Every file as git would commit it. None outside a git checkout."""
    try:
        listed = subprocess.run(["git", "ls-files", "-s", "-z"], cwd=root, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    entries = [line.partition("\t") for line in listed.decode("utf-8", "surrogateescape").split("\0") if line]
    entries = [(meta.split()[1], name) for meta, _tab, name in entries if not meta.startswith("160000")]
    out = subprocess.run(["git", "cat-file", "--batch"], cwd=root, input="".join(f"{blob}\n" for blob, _ in entries).encode(),
                         capture_output=True, check=True).stdout
    files, at = [], 0
    for _blob, name in entries:
        end = out.index(b"\n", at)
        size = int(out[at:end].split()[2])
        files.append((name, out[end + 1:end + 1 + size]))
        at = end + size + 2
    return files


def main() -> int:
    files = tracked_files()
    if files is None:
        print("not a git checkout, so there is nothing to check")
        return 0
    try:
        words = [w.strip() for w in (ROOT / ".site-words").read_text(encoding="utf-8").splitlines() if w.strip()]
    except FileNotFoundError:
        words = []
    found = [(name, why) for name, data in files if (why := problem(name, data, words))]
    for name, why in found:
        print(f"{name}: {why}")
    if found:
        print("\nThis repository is public. Take these out with: git rm --cached <file>")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
