"""Site profile persistence adapter (~/.bacnet_tools/profiles/*.json)."""

from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import Path

_SAFE_NAME = re.compile(r"[^a-zA-Z0-9._-]+")


def data_root() -> Path:
    """Per-user data folder (`BACNET_TOOLS_HOME`, else `~/.bacnet_tools`)."""
    env_home = os.environ.get("BACNET_TOOLS_HOME")
    return Path(env_home) if env_home else (Path.home() / ".bacnet_tools")


def install_id() -> str:
    """A random name for this data folder, so a job file copied to another computer is noticed."""
    path = data_root() / "install-id"
    try:
        found = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        found = ""
    if not found:
        found = secrets.token_hex(8)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(found, encoding="ascii")
    return found


def _profile_dir(base_dir: str | Path | None = None) -> Path:
    if base_dir is not None:
        return Path(base_dir)
    return data_root() / "profiles"


def _slug(name: str) -> str:
    clean = _SAFE_NAME.sub("-", name.strip()).strip("-.")
    if not clean:
        raise ValueError(f"invalid profile name: {name!r}")
    return clean


def save_profile(name: str, data: dict, *, base_dir: str | Path | None = None) -> Path:
    d = _profile_dir(base_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{_slug(name)}.json"
    payload = dict(data)
    payload["name"] = name.strip()
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return path


def load_profile(name: str, *, base_dir: str | Path | None = None) -> dict:
    path = _profile_dir(base_dir) / f"{_slug(name)}.json"
    if not path.is_file():
        raise FileNotFoundError(f"profile not found: {name}")
    return json.loads(path.read_text(encoding="utf-8"))


def list_profiles(*, base_dir: str | Path | None = None) -> list[dict]:
    d = _profile_dir(base_dir)
    if not d.is_dir():
        return []
    out: list[dict] = []
    for p in sorted(d.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            out.append({
                "name": data.get("name", p.stem),
                "slug": p.stem,
                "path": str(p),
                "data": data,
            })
        except (OSError, json.JSONDecodeError):
            continue
    return out


def delete_profile(name: str, *, base_dir: str | Path | None = None) -> bool:
    path = _profile_dir(base_dir) / f"{_slug(name)}.json"
    if path.is_file():
        path.unlink()
        return True
    return False
